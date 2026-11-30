"""The Snapshot and Sync jobs."""

import fcntl
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum, auto

from . import mirrored, store
from .app import App
from .candidates import OfferedCandidate, expected_track_length, release_candidates, track_candidates
from .config import YouTubePlaylist
from .discogs import DiscogsError
from .identify import Identification, Scope, guessed_release_title, identify, identify_from_folders, proposal_scope
from .music import MusicError
from .owned import Library, wanted_tracks
from .releases import is_various
from .soulseek import FoundFolder, SoulseekError, SoulseekNotConfigured
from .store import Status
from .titles import TitleReaderError, TitleReaderNotConfigured, TitleReaderUsedUp
from .youtube import PlaylistEntry, PlaylistUnreadable

MAX_CANDIDATES = 5


class AlreadyRunning(Exception):
    pass


@dataclass
class SnapshotReport:
    playlists: int = 0
    unreadable_playlists: int = 0
    new_source_items: int = 0
    unreadable_source_items: int = 0
    taken_down: int = 0
    lost: int = 0


@dataclass
class SyncReport:
    snapshot: SnapshotReport
    proposed: int = 0
    not_found: int = 0
    owned: int = 0
    possibly_owned: int = 0
    failed: int = 0
    unread: int = 0  # left for the next Sync: the title reader's requests for the day ran out
    back_from_snooze: int = 0

    def count(self, outcome: "Outcome | None") -> None:
        if outcome is Outcome.PROPOSED:
            self.proposed += 1
        elif outcome is Outcome.NOT_FOUND:
            self.not_found += 1
        elif outcome is Outcome.OWNED:
            self.owned += 1
        elif outcome is Outcome.POSSIBLY_OWNED:
            self.possibly_owned += 1
        elif outcome is Outcome.FAILED:
            self.failed += 1


@contextmanager
def _exclusive(app: App) -> Iterator[None]:
    """One Snapshot or Sync at a time: two Syncs at once could breach Soulseek's search limit."""
    app.settings.data_dir.mkdir(parents=True, exist_ok=True)
    with open(app.settings.data_dir / "jobs.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise AlreadyRunning("Another Snapshot or Sync is already running") from e
        yield


# --- Snapshot -----------------------------------------------------------------


def take_snapshot(app: App) -> SnapshotReport:
    with _exclusive(app):
        return _snapshot(app)


@dataclass(frozen=True)
class _NewEntry:
    newness: int  # -1 for a playlist's last entry (its newest addition), -2 for the one before, ...
    playlist: YouTubePlaylist
    playlist_id: str
    position: int
    entry: PlaylistEntry


def _snapshot(app: App) -> SnapshotReport:
    report = SnapshotReport()
    conn = app.connect()
    try:
        new_entries: list[_NewEntry] = []
        available: set[str] = set()
        gone: set[str] = set()  # Takedowns: gone from a listing, or listed as deleted or private
        for playlist in app.settings.playlists:
            try:
                listing = app.youtube.list_playlist(playlist.url, use_cookies=playlist.private)
            except PlaylistUnreadable as e:
                report.unreadable_playlists += 1
                print(f"  couldn't read {playlist.url}: {e}")
                continue
            report.playlists += 1
            listed = [store.youtube_source_item_id(entry.video_id) for entry in listing.entries]
            recorded = store.playlist_order(conn, listing.playlist_id)
            gone.update(set(recorded) - set(listed))
            # Positions follow YouTube's order, but a Takedown keeps its place in the Mirrored Playlist.
            position = {sid: i for i, sid in enumerate(mirrored.youtube_order(recorded, listed))}
            with conn:
                store.save_playlist(conn, playlist.url, listing)
                for source_item_id, at in position.items():
                    if store.is_recorded(conn, source_item_id):
                        store.save_playlist_entry(conn, listing.playlist_id, source_item_id, at)
            for index, (entry, source_item_id) in enumerate(zip(listing.entries, listed, strict=True)):
                (available if entry.available else gone).add(source_item_id)
                if not store.is_recorded(conn, source_item_id):
                    newness = index - len(listing.entries)
                    new_entries.append(
                        _NewEntry(newness, playlist, listing.playlist_id, position[source_item_id], entry)
                    )

        # Record oldest first, interleaving playlists, so each playlist's newest additions get the
        # highest recording order and Review shows the newest additions first across all Sources.
        for new in sorted(new_entries, key=lambda n: n.newness):
            source_item_id = store.youtube_source_item_id(new.entry.video_id)
            if store.is_recorded(conn, source_item_id):
                pass  # new in two playlists at once
            elif not new.entry.available:  # taken down before the tool ever saw its title
                with conn:
                    store.record_lost(conn, new.entry.video_id, new.entry.title, app.clock.now())
                report.lost += 1
                print(f"  lost: {new.entry.video_id} was taken down before it was recorded")
            else:
                details = app.youtube.video_details(new.entry.video_id, use_cookies=new.playlist.private)
                if details is None:
                    report.unreadable_source_items += 1  # tried again at the next Snapshot
                    continue
                with conn:
                    store.record_youtube_video(conn, details, app.clock.now())
                report.new_source_items += 1
                print(f"  recorded: {details.title}")
            with conn:
                store.save_playlist_entry(conn, new.playlist_id, source_item_id, new.position)
        report.taken_down = store.flag_takedowns(conn, gone, available, app.clock.now())
    finally:
        conn.close()
    return report


# --- Sync ---------------------------------------------------------------------


def run_sync(app: App) -> SyncReport:
    with _exclusive(app):
        report = SyncReport(snapshot=_snapshot(app))
        conn = app.connect()
        try:
            report.back_from_snooze = store.bring_back_snoozed(conn, app.clock.now())
            targets = store.source_items_needing_search(conn)
            proposals = store.proposals_to_check(conn)
            library = read_library(app) if targets or proposals else Library([])
            # A Proposal's Track may have come into the Library since: then it isn't proposed any more.
            for proposal in proposals:
                report.count(check_library(app, conn, proposal, proposal.identification, library))
            print(f"Identifying and searching Soulseek for {len(targets)} Source Item(s)…")
            used_up = False  # then only what's identified already is searched for
            for target in targets:
                if used_up and target.needs_reading:
                    report.unread += 1
                    continue
                try:
                    report.count(propose(app, conn, target, library))
                except TitleReaderUsedUp as e:
                    print(f"  {e}. The Source Items it hasn't read wait for a Sync after then.")
                    used_up = True
                    report.unread += 1
            # Every Sync rewrites the Mirrored Playlists from the tool's record.
            urls = [p.url for p in app.settings.playlists]
            for problem in mirrored.rewrite(app, store.mirrored_playlists(conn, urls)):
                print(f"  {problem}")
        finally:
            conn.close()
        return report


def read_library(app: App) -> Library:
    """The Library, read in bulk. Nothing is proposed without it, so as not to propose what's Owned."""
    try:
        return Library(app.music.library_tracks())
    except MusicError as e:
        raise MusicError(f"Couldn't read the Library, so nothing was searched for: {e}") from e


class Outcome(Enum):
    PROPOSED = auto()
    NOT_FOUND = auto()
    OWNED = auto()
    POSSIBLY_OWNED = auto()
    FAILED = auto()  # left as it was, and tried again at the next Sync
    DECIDED_MEANWHILE = auto()  # decided on in Review while it was being searched for


def propose(app: App, conn: sqlite3.Connection, target: store.SearchTarget, library: Library) -> Outcome:
    """Identify the Source Item if that's not done yet; if the Library doesn't have it, search Soulseek
    for its Track or, after Expansion, its whole Release. Used by Sync, and by the Review page when the user
    asks for a new search. Raises TitleReaderUsedUp, leaving the Source Item as it was, when the title
    reader can't read any more today."""
    try:
        identified = _identification(app, conn, target)
    except (TitleReaderNotConfigured, TitleReaderUsedUp, SoulseekNotConfigured):
        raise
    except (TitleReaderError, DiscogsError, SoulseekError) as e:
        print(f"  couldn't identify {target.video.title}: {e}")
        return Outcome.FAILED
    if identified is None:
        return Outcome.DECIDED_MEANWHILE  # corrected in Review while Gemini, Discogs and Soulseek were asked
    identification, scope = identified.identification, identified.scope
    if outcome := check_library(app, conn, target, identification, library):
        return outcome
    label = f"{identification.artist} – {identification.title}"
    release = identification.release
    if scope is Scope.RELEASE and release is not None:
        label += f" (whole Release: {release.title})"
    try:
        candidates = _search(app, conn, identified, target.video_duration)
    except SoulseekNotConfigured:
        raise
    except SoulseekError as e:
        print(f"  search failed for {label}: {e}")
        return Outcome.FAILED
    if not store.save_search_result(conn, target.id, candidates[:MAX_CANDIDATES], app.clock.now()):
        return Outcome.DECIDED_MEANWHILE
    if candidates:
        print(f"  proposed: {label} ({min(len(candidates), MAX_CANDIDATES)} Candidate(s))")
        return Outcome.PROPOSED
    print(f"  not found: {label}")
    return Outcome.NOT_FOUND


def check_library(
    app: App, conn: sqlite3.Connection, target: store.SearchTarget, identification: Identification | None,
    library: Library,
) -> Outcome | None:
    """Whether the Library already has the Source Item's Track: then it's Owned (or Possibly Owned), not
    proposed. None when the Library doesn't have it."""
    if identification is None:
        return None
    matches = library.ownership(wanted_tracks(identification, target.video_duration), target.different_from)
    if not matches:
        return None
    status, outcome = (
        (Status.OWNED, Outcome.OWNED) if all(m.sure for m in matches) else (Status.POSSIBLY_OWNED, Outcome.POSSIBLY_OWNED)
    )
    if not store.save_ownership(conn, target.id, status, matches, app.clock.now()):
        return Outcome.DECIDED_MEANWHILE
    print(f"  {store.STATUS_LABELS[status].lower()}: {identification.artist} – {identification.title}")
    return outcome


@dataclass(frozen=True)
class _Identified:
    identification: Identification
    scope: Scope
    # Uploaders' folders of the Release found while identifying it: offered as Candidates, not searched for again.
    folders: list[FoundFolder] | None = None


def _identification(app: App, conn: sqlite3.Connection, target: store.SearchTarget) -> _Identified | None:
    """The Source Item's Identification and Proposal scope. The title reader is read once per Source
    Item, since every call costs, and Discogs is asked once. When Discogs doesn't list the Release the
    guess names, an uploader's folder of it gives the tracklist (ADR 0004); while the Source Item has
    none, that's looked for each time it's searched for, since uploaders come and go. None if the user
    corrected the Identification in Review meanwhile."""
    identification, scope, guess = target.identification, target.scope, target.guess
    if identification is None:
        if guess is None:
            guess = app.title_reader.read(target.video)
            store.save_guess(conn, target.id, guess)
        identification = identify(guess, app.release_lookup, target.video_duration)
        scope = proposal_scope(identification, app.settings.max_release_tracks)
        # Saved before Soulseek is asked, so a failed search doesn't mean asking Discogs again.
        if not store.save_identification(conn, target.id, identification, scope, app.clock.now()):
            return None
    if guess is None or identification.release is not None or not (release_title := guessed_release_title(guess)):
        return _Identified(identification, scope)
    folders = _find_folders(app, conn, guess.artist, release_title)
    if (from_folders := identify_from_folders(guess, folders, target.video_duration)) is None:
        return _Identified(identification, scope)
    scope = proposal_scope(from_folders, app.settings.max_release_tracks)
    if not store.save_identification(conn, target.id, from_folders, scope, app.clock.now()):
        return None
    return _Identified(from_folders, scope, folders)


def _search(
    app: App, conn: sqlite3.Connection, identified: _Identified, video_duration: int | None
) -> list[OfferedCandidate]:
    identification, min_bitrate = identified.identification, app.settings.min_mp3_bitrate
    release = identification.release
    if identified.scope is Scope.RELEASE and release is not None:
        folders = identified.folders
        if folders is None:
            folders = _find_folders(app, conn, release.artist, release.title)
        return release_candidates(folders, release, identification.track_index, min_bitrate)
    if identification.full_release:
        return []  # no tracklist to check folders against, and a search for one Track would find the wrong thing
    _wait_for_search_slot(conn, app)
    found = app.soulseek.search_track(identification.artist, identification.title)
    expected = expected_track_length(release, identification.track_index, video_duration)
    return track_candidates(found, min_bitrate, expected)


def _find_folders(app: App, conn: sqlite3.Connection, artist: str, release_title: str) -> list[FoundFolder]:
    """Uploaders' folders of a Release. No folder is named after a compilation's artist, "Various", so
    a compilation is searched for by its title alone."""
    _wait_for_search_slot(conn, app)
    return app.soulseek.search_release(None if is_various(artist) else artist, release_title)


def _wait_for_search_slot(conn: sqlite3.Connection, app: App) -> None:
    """Stay under Soulseek's search limit (breaching it earns a 30-minute ban).

    Sockseek limits searches itself, but only within one run, and each search here is its own run,
    so the count of recent searches lives in the state database.
    """
    window, limit = app.settings.window_seconds, app.settings.searches_per_window
    while True:
        now = app.clock.now().timestamp()
        recent = store.recent_search_times(conn, since=now - window)
        if len(recent) < limit:
            store.record_search_time(conn, now)
            return
        app.clock.sleep(max(1.0, recent[0] + window - now))
