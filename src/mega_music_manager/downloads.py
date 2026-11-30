"""The background worker: downloads each approved Proposal, brings its files up to the format rules,
tags them from the identified Release (and, for one Discogs doesn't list, from the files themselves),
imports them into Music and adds the Source Item's Track to its Mirrored Playlists.

It runs inside the Review server, one Source Item at a time, starting the moment the user approves. Between
downloads it also searches again for Source Items the user switched or corrected in Review.
"""

import shutil
import sqlite3
import threading
import traceback
from collections.abc import Collection
from dataclasses import dataclass, replace
from pathlib import Path

from . import audio, formats, mirrored, pipeline, store
from .app import App
from .audio import AudioError, OwnTags, Tags
from .discogs import DiscogsError
from .identify import Identification, Scope, match_files
from .music import MusicError
from .owned import Library, WantedTrack
from .releases import Release, title_from_file_name, track_number_from_file_name
from .soulseek import ProgressCallback, SoulseekError, SoulseekNotConfigured, file_extension
from .store import ApprovedProposal, CandidateView


@dataclass(frozen=True)
class _Downloaded:
    files: list[Path]  # the audio files, ready to tag and import, in file name order
    own_tags: list[OwnTags]  # what each file's own tags said when it arrived
    picture: bytes | None  # the folder's cover picture, if one came with the files


class DownloadWorker:
    def __init__(self, app: App) -> None:
        self._app = app
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._mirrored_changed: set[str] = set()  # Source Items whose Mirrored Playlists need rewriting

    def start(self) -> None:
        """Run in a background thread until stop(), picking up anything a restart interrupted."""
        conn = self._app.connect()
        try:
            store.requeue_interrupted_downloads(conn, self._app.clock.now())
        finally:
            conn.close()
        threading.Thread(target=self._run_in_background, name="downloads", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        """Something was approved: start on it now rather than at the next check."""
        self._wake.set()

    def rewrite_mirrored_playlists(self, source_item_id: str) -> None:
        """The user changed what a Source Item has in its Mirrored Playlists (settled it as Owned, or sent it
        back): rewrite them. Music is only ever scripted from this worker, one thing at a time."""
        with self._lock:
            self._mirrored_changed.add(source_item_id)
        self._wake.set()

    def run_pending(self) -> None:
        """Rewrite the Mirrored Playlists of what the user settled as Owned or sent back, search again for what
        he switched or corrected in Review, then download and import every approved Source Item, oldest
        approval first."""
        conn = self._app.connect()
        try:
            with self._lock:
                mirrored_changed, self._mirrored_changed = self._mirrored_changed, set()
            for source_item_id in mirrored_changed:
                mirrored.rewrite_containing(self._app, conn, source_item_id)
            self._search_again(conn)
            while not self._stop.is_set() and (proposal := store.start_next_download(conn, self._app.clock.now())):
                self._process(conn, proposal)
        finally:
            conn.close()

    def _search_again(self, conn: sqlite3.Connection) -> None:
        targets = store.source_items_needing_search(conn, requested_in_review=True)
        if not targets:
            return
        try:
            library = pipeline.read_library(self._app)
        except MusicError as e:  # tried again at the next approval or check
            print(e)
            return
        for target in targets:
            if self._stop.is_set():
                return
            if pipeline.propose(self._app, conn, target, library) is pipeline.Outcome.OWNED:
                mirrored.rewrite_containing(self._app, conn, target.id)

    def _run_in_background(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_pending()
            except Exception:  # keep the worker alive; the next approval or check tries again
                traceback.print_exc()
            self._wake.wait(timeout=60)
            self._wake.clear()

    def _process(self, conn: sqlite3.Connection, proposal: ApprovedProposal) -> None:
        staging = self._app.settings.staging_dir / str(proposal.seq)
        try:
            downloaded, failures = self._download(conn, proposal, staging)
            if downloaded is None:
                left_out = (
                    f" (leaving out {proposal.left_out} whose lengths don't fit, which only you can choose)"
                    if proposal.left_out else ""
                )
                store.download_not_found(
                    conn, proposal.seq,
                    f"Every Candidate failed to download{left_out}, so it's searched for again at the next Sync. "
                    + "; ".join(failures),
                    self._app.clock.now(),
                )
                shutil.rmtree(staging, ignore_errors=True)
                return
            imported = self._import(conn, proposal, staging, downloaded)
        except Exception as e:  # anything unexpected: stop, keep the files, and tell the user
            traceback.print_exc()
            store.stop_download(
                conn, proposal.seq,
                f"Stopped: {e}. Anything downloaded is kept in {staging}.",
                self._app.clock.now(),
            )
            return
        if imported:
            mirrored.rewrite_containing(self._app, conn, proposal.source_item_id)

    def _download(
        self, conn: sqlite3.Connection, proposal: ApprovedProposal, staging: Path
    ) -> tuple[_Downloaded | None, list[str]]:
        """Try the chosen Candidate, then the others best first. Every Candidate already meets the
        format rules. Returns the audio files, ready to tag and import, or None and why each Candidate failed."""
        failures: list[str] = []
        for candidate in proposal.candidates:
            shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True)
            store.save_download_progress(conn, proposal.seq, candidate.id, 0, candidate.size)
            on_progress = _progress_saver(conn, proposal.seq, candidate)
            soulseek = self._app.soulseek
            try:
                if candidate.folder:
                    downloaded = soulseek.download_folder(candidate.username, candidate.folder, staging, on_progress)
                else:
                    downloaded = soulseek.download(candidate.username, candidate.filename, staging, on_progress)
                # A folder's pictures, cue sheets and logs stay in staging, and go with it.
                audio_files = [p for p in downloaded if formats.is_audio(file_extension(p.name))]
                # Only one copy of each Track is imported; the others go with staging.
                tracks = [audio_files[i] for i in formats.best_copies([p.name for p in audio_files])]
                if not tracks:
                    raise SoulseekError("no audio files arrived")
                own_tags = [audio.read_own_tags(path) for path in tracks]  # before encoding drops their pictures
                files = [self._bring_up_to_format(path) for path in tracks]
                return _Downloaded(files, own_tags, _folder_picture(downloaded)), failures
            except SoulseekNotConfigured:
                raise
            except (SoulseekError, AudioError) as e:
                failures.append(f"{candidate.username}: {e}")
        return None, failures

    def _bring_up_to_format(self, path: Path) -> Path:
        """The file to import: lossless is encoded to MP3 320 CBR, MP3 is left as it is."""
        if formats.needs_encoding(path):
            # An .m4a or .wma is only offered as lossless on its reported bitrate, so check what's in it.
            codec = audio.audio_codec(path)
            if not formats.is_lossless_codec(codec):
                raise AudioError(f"{path.name} isn't lossless after all: it holds {codec}")
            # The lossless original stays in staging until Music has its copy of the MP3, then goes
            # with the rest of staging (ADR 0001): a Stopped import keeps everything.
            path = audio.encode_mp3_320(path)
        return path

    def _import(
        self, conn: sqlite3.Connection, proposal: ApprovedProposal, staging: Path, downloaded: _Downloaded
    ) -> bool:
        """Tag from the Release and import into Music whatever the Library doesn't have yet. Stops,
        keeping the files, unless Music reports its own copy of each."""
        library = Library(self._app.music.library_tracks())
        files = downloaded.files
        plan = plan_import(proposal.identification, proposal.scope, files, downloaded.own_tags, library, proposal.different_from)
        persistent_ids = dict(plan.in_library)
        covers, warnings = self._covers(proposal.identification.release, downloaded)
        media_folder = self._app.settings.music_media_folder
        for i, (path, tags) in enumerate(zip(files, plan.tags, strict=True)):
            if i in plan.in_library:
                continue  # the file goes with the rest of staging
            audio.write_tags(path, replace(tags, cover=covers[i]))
            track = self._app.music.add_file(path)
            if not _is_inside(track.location, media_folder):
                store.stop_download(
                    conn, proposal.seq,
                    f"Music didn't copy {path.name} into its media folder ({media_folder}): it reported"
                    f" {track.location or 'no file location'}. The file is kept in {staging}, and the Library's"
                    " Track plays from it, so don't delete it. Check that Music's “Copy files to Music Media"
                    " folder when adding to Library” setting is on and that music.media_folder in config.toml"
                    " is right, then use File › Library › Organize Library › Consolidate files.",
                    self._app.clock.now(),
                )
                return False
            persistent_ids[i] = track.persistent_id
        # Music has its own copies, so the staging files can go.
        mirrored = [persistent_ids[i] for i in plan.mirrored]
        store.finish_import(conn, proposal.seq, mirrored, self._app.clock.now())
        shutil.rmtree(staging, ignore_errors=True)
        if not mirrored:
            warnings.append(
                f"Couldn't tell which file is {proposal.identification.title}, so it isn't in the Mirrored Playlist."
            )
        if warnings:
            store.save_warning(conn, proposal.source_item_id, " ".join(warnings))
        return True

    def _covers(self, release: Release | None, downloaded: _Downloaded) -> tuple[list[bytes | None], list[str]]:
        """Each file's cover art, and a warning if Discogs' couldn't be had. A Release from an uploader's
        folder has the folder's picture, or else each file's own embedded art."""
        if release is not None and release.from_folder:
            return [downloaded.picture or own.cover for own in downloaded.own_tags], []
        no_covers: list[bytes | None] = [None for _ in downloaded.files]
        if release is None or not release.cover_url:
            return no_covers, []
        try:
            cover = self._app.release_lookup.cover_art(release.cover_url)
        except DiscogsError as e:
            return no_covers, [f"The files have no cover art: Discogs didn't send it ({e})."]
        return [cover for _ in downloaded.files], []


_PICTURE_EXTENSIONS = frozenset({"jpg", "jpeg", "png"})
_COVER_WORDS = ("cover", "folder", "front")


def _folder_picture(downloaded: list[Path]) -> bytes | None:
    """The picture that came with a folder's files: one named as its cover, or else the largest."""
    pictures = [p for p in downloaded if file_extension(p.name) in _PICTURE_EXTENSIONS and p.is_file()]
    if not pictures:
        return None
    named = [p for p in pictures if any(word in p.stem.lower() for word in _COVER_WORDS)]
    return max(named or pictures, key=lambda p: p.stat().st_size).read_bytes()


@dataclass(frozen=True)
class ImportPlan:
    tags: list[Tags]  # for each downloaded file, without the cover
    in_library: dict[int, str]  # files whose Track the Library already has, so they aren't imported: its persistent ID
    mirrored: list[int]  # which files go into the Mirrored Playlists, in order


def plan_import(
    identification: Identification, scope: Scope, files: list[Path], own_tags: list[OwnTags], library: Library,
    different_from: Collection[str],
) -> ImportPlan:
    """Tags for each file, from the identified Release; which files the Library already has (of a partly
    Owned Release, only the missing Tracks go in); and which files are the Source Item's Track.

    A Release from an uploader's folder takes each file's title and track number from its own tags, or
    else its name: the tracklist was only read from the names of one uploader's files.

    The Mirrored Playlists get only the Source Item's own Track from an Expanded Release, and every
    Track of a full-Release video, in Release order.
    """
    release = identification.release
    # Each file's Track on the Release, if known.
    track_of: list[int | None] = [identification.track_index for _ in files]
    if release is not None and scope is Scope.RELEASE:
        track_of = match_files(release, [p.name for p in files]).tracks
    if release is None:
        tags = [Tags(identification.artist, identification.title) for _ in files]
    elif release.from_folder:
        tags = [_folder_file_tags(release, p.name, own) for p, own in zip(files, own_tags, strict=True)]
    elif scope is Scope.TRACK:
        index = identification.track_index
        tag = _release_tags(release, index) if index is not None else _off_tracklist_tags(release, identification.title)
        tags = [tag for _ in files]
    else:
        tags = [
            _release_tags(release, t) if t is not None else _off_tracklist_tags(release, title_from_file_name(p.name))
            for p, t in zip(files, track_of, strict=True)
        ]
    in_library: dict[int, str] = {}
    for i, (tag, t) in enumerate(zip(tags, track_of, strict=True)):
        duration = release.tracks[t].duration if release is not None and t is not None else None
        match = library.find(WantedTrack(tag.artist, tag.title, duration), different_from)
        if match and match.sure:
            in_library[i] = match.track.persistent_id
    if release is None or scope is Scope.TRACK:
        return ImportPlan(tags, in_library, [0] if files else [])
    if identification.full_release:
        wanted = range(len(release.tracks))
    else:
        wanted = [identification.track_index] if identification.track_index is not None else []
    mirrored = [track_of.index(t) for t in wanted if t in track_of]
    return ImportPlan(tags, in_library, mirrored)


def _release_tags(release: Release, track_index: int) -> Tags:
    return replace(
        _off_tracklist_tags(release, release.tracks[track_index].title),
        artist=release.track_artist(track_index),
        track_number=track_index + 1,
        track_total=len(release.tracks),
    )


def _off_tracklist_tags(release: Release, title: str) -> Tags:
    """The Release's tags, for a file that isn't on its tracklist (another version's bonus Track, say)."""
    return Tags(
        artist=release.artist, title=title, album=release.title, album_artist=release.artist,
        year=release.year, label=release.label, catalogue_number=release.catalogue_number,
    )


def _folder_file_tags(release: Release, name: str, own: OwnTags) -> Tags:
    """Tags for a file of a Release Discogs doesn't list: the Release's (from the guess), with the
    file's own title and track number, or else those its name gives."""
    return replace(
        _off_tracklist_tags(release, own.title or title_from_file_name(name, release.artist, release.title)),
        track_number=own.track_number or track_number_from_file_name(name, release.artist, release.title),
        track_total=len(release.tracks),
    )


def _progress_saver(conn: sqlite3.Connection, seq: int, candidate: CandidateView) -> ProgressCallback:
    """Saves progress for the Review page each time the percentage moves."""
    last_percent = -1

    def on_progress(received: int, total: int | None) -> None:
        nonlocal last_percent
        size = total or candidate.size
        percent = received * 100 // size if size else 0
        if percent != last_percent:
            last_percent = percent
            store.save_download_progress(conn, seq, candidate.id, received, size)

    return on_progress


def _is_inside(location: Path | None, folder: Path) -> bool:
    return location is not None and location.resolve().is_relative_to(folder.expanduser().resolve())
