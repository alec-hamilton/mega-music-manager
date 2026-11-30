"""Reading and changing Source Items, Proposals and Candidates in the state database."""

import json
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum

from .candidates import ExpectedLength, OfferedCandidate, expected_track_length, length_fits
from .formats import is_audio, is_lossless
from .identify import Identification, Scope, can_switch_scope
from .music import LibraryTrack
from .owned import LibraryMatch
from .releases import Release
from .soulseek import file_extension, file_name, folder_of
from .titles import TitleGuess, VideoText
from .youtube import PlaylistListing, VideoDetails, watch_url


class Status(StrEnum):
    """Where a Source Item is in its lifecycle, as far as the slices so far go (the v1 spec)."""

    RECORDED = "recorded"
    LOST = "lost"  # taken down before it was recorded: its title is unknown, so the user identifies it
    OWNED = "owned"  # the Library has its Track: never proposed, but in its Mirrored Playlists
    POSSIBLY_OWNED = "possibly_owned"  # the Library has something close: the user says whether it's the same
    PROPOSED = "proposed"
    NOT_FOUND = "not_found"
    APPROVED = "approved"
    DOWNLOADING = "downloading"
    IMPORTED = "imported"
    STOPPED = "stopped"  # a download or import that needs the user: its files are kept and a warning says why
    REJECTED = "rejected"
    SNOOZED = "snoozed"


STATUS_LABELS: dict[Status, str] = {
    Status.RECORDED: "Waiting for a Sync",
    Status.LOST: "Lost",
    Status.OWNED: "Owned",
    Status.POSSIBLY_OWNED: "Possibly Owned",
    Status.PROPOSED: "Proposed",
    Status.NOT_FOUND: "Not Found",
    Status.APPROVED: "Approved",
    Status.DOWNLOADING: "Downloading",
    Status.IMPORTED: "Imported",
    Status.STOPPED: "Stopped",
    Status.REJECTED: "Rejected",
    Status.SNOOZED: "Snoozed until the next Sync",
}

# Sync searches Soulseek for new Source Items and retries Not Found ones.
NEEDS_SEARCH = (Status.RECORDED, Status.NOT_FOUND)
# Sync checks these against the Library: a Proposal's Track may have come into it since.
CAN_TURN_OUT_OWNED = (*NEEDS_SEARCH, Status.PROPOSED)
# Correcting the Identification searches again.
CAN_SEARCH_AGAIN = (Status.PROPOSED, Status.NOT_FOUND, Status.POSSIBLY_OWNED, Status.LOST)
# So does switching between Track and Release, which only matters to what's searched for.
CAN_SWITCH_SCOPE = (Status.PROPOSED, Status.NOT_FOUND)


class InvalidTransition(Exception):
    pass


@dataclass(frozen=True)
class CandidateFileView:
    filename: str
    length: int | None
    track_index: int | None  # a Release Candidate's file: its Track on the Release
    expected: int | None = None  # that Track's length on the tracklist

    @property
    def name(self) -> str:
        return file_name(self.filename)

    @property
    def is_audio(self) -> bool:
        return is_audio(file_extension(self.filename))

    @property
    def fits(self) -> bool | None:
        return length_fits(self.length, self.expected)


@dataclass(frozen=True)
class CandidateView:
    id: int
    rank: int
    username: str
    filename: str
    file_count: int
    size: int
    bitrate: int | None
    upload_speed: float
    has_free_slot: bool
    flag: str | None = None
    folder: str | None = None
    length: int | None = None  # seconds; a folder's audio files' together
    lengths_off: bool = False  # a file's length doesn't fit its Track's: never a download fallback
    files: list[CandidateFileView] = field(default_factory=list)  # none for one found before files were recorded

    @property
    def audio_files(self) -> list[CandidateFileView]:
        return [f for f in self.files if f.is_audio]

    @property
    def other_file_count(self) -> int:
        """Pictures, cue sheets, logs and the like, which come with a folder."""
        return len(self.files) - len(self.audio_files)

    @property
    def name(self) -> str:
        return file_name(self.folder or self.filename)

    @property
    def folder_name(self) -> str:
        """The uploader's folder the Candidate is in, or is: often names the Release, which helps check the Identification."""
        return file_name(self.folder or folder_of(self.filename))

    @property
    def extension(self) -> str:
        return file_extension(self.filename)

    @property
    def is_lossless(self) -> bool:
        return is_lossless(self.extension, self.bitrate)

    @property
    def size_mb(self) -> float:
        return self.size / 1_000_000


@dataclass(frozen=True)
class SourceItemView:
    """A Source Item as the Review page shows it."""

    seq: int
    id: str
    url: str
    external_id: str
    title: str
    channel: str
    status: Status
    identified_artist: str | None
    identified_title: str | None
    chosen_candidate_id: int | None
    proposed_seq: int | None
    search_count: int
    last_searched_at: str | None
    download_candidate_id: int | None = None
    downloaded_bytes: int | None = None
    download_size: int | None = None
    warning: str | None = None
    playlists: list[str] = field(default_factory=list)
    candidates: list[CandidateView] = field(default_factory=list)
    release: Release | None = None
    track_index: int | None = None
    full_release: bool = False
    unsure: str | None = None
    scope: Scope = Scope.TRACK
    search_requested: bool = False

    in_mirrored_playlist: bool = False  # the Library has its Track, recorded for its Mirrored Playlists
    in_library: list[LibraryMatch] = field(default_factory=list)  # for Owned and Possibly Owned
    taken_down_at: str | None = None  # when a Snapshot found it gone from YouTube
    duration: int | None = None  # the video's, in seconds

    @property
    def expected_length(self) -> ExpectedLength | None:
        """What its Candidates' lengths are shown against: the whole Release's, for a Release, else the Track's."""
        if self.scope is Scope.RELEASE and self.release is not None:
            durations = [t.duration for t in self.release.tracks]
            return ExpectedLength(sum(d for d in durations if d), "Release") if all(durations) else None
        return expected_track_length(self.release, self.track_index, self.duration)

    @property
    def can_switch_scope(self) -> bool:
        return can_switch_scope(self.release, self.full_release)

    @property
    def identification(self) -> str | None:
        if not self.identified_title:
            return None
        return f"{self.identified_artist} – {self.identified_title}" if self.identified_artist else self.identified_title

    @property
    def chosen_candidate(self) -> CandidateView | None:
        return next((c for c in self.candidates if c.id == self.chosen_candidate_id), None)

    @property
    def download_candidate(self) -> CandidateView | None:
        """The Candidate being downloaded: the chosen one, or a fallback if its uploader failed."""
        return next((c for c in self.candidates if c.id == self.download_candidate_id), None)

    @property
    def download_percent(self) -> int:
        if not (self.downloaded_bytes and self.download_size):
            return 0
        return min(100, self.downloaded_bytes * 100 // self.download_size)


@dataclass(frozen=True)
class SearchTarget:
    id: str
    video: VideoText
    guess: TitleGuess | None  # None until the title reader has read the video
    identification: Identification | None  # None until the Source Item is identified
    scope: Scope
    video_duration: int | None = None  # seconds
    different_from: frozenset[str] = frozenset()  # Library Tracks the user said are a different Track

    @property
    def needs_reading(self) -> bool:
        """Whether only the title reader can identify it: it hasn't read the video, and the user hasn't said."""
        return self.guess is None and self.identification is None


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


# --- Snapshot -----------------------------------------------------------------


def save_playlist(conn: sqlite3.Connection, url: str, listing: PlaylistListing) -> None:
    conn.execute(
        "INSERT INTO playlists (playlist_id, url, title) VALUES (?, ?, ?)"
        " ON CONFLICT (playlist_id) DO UPDATE SET url = excluded.url, title = excluded.title",
        (listing.playlist_id, url, listing.title),
    )


def youtube_source_item_id(video_id: str) -> str:
    return f"youtube:{video_id}"


def is_recorded(conn: sqlite3.Connection, source_item_id: str) -> bool:
    return conn.execute("SELECT 1 FROM source_items WHERE id = ?", (source_item_id,)).fetchone() is not None


def record_youtube_video(conn: sqlite3.Connection, details: VideoDetails, now: datetime) -> str:
    source_item_id = youtube_source_item_id(details.video_id)
    conn.execute(
        "INSERT OR IGNORE INTO source_items"
        " (id, kind, external_id, url, title, description, channel, duration,"
        "  music_artist, music_track, music_album, recorded_at, status, status_changed_at)"
        " VALUES (?, 'youtube', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            source_item_id, details.video_id, watch_url(details.video_id), details.title, details.description,
            details.channel, details.duration, details.music_artist, details.music_track, details.music_album,
            _iso(now), Status.RECORDED, _iso(now),
        ),
    )
    return source_item_id


def playlist_order(conn: sqlite3.Connection, playlist_id: str) -> list[str]:
    """The Source Items recorded in a YouTube Playlist, in Mirrored Playlist order (Takedowns kept)."""
    return [
        r[0]
        for r in conn.execute(
            "SELECT source_item_id FROM playlist_entries WHERE playlist_id = ? ORDER BY position", (playlist_id,)
        )
    ]


def flag_takedowns(conn: sqlite3.Connection, gone: set[str], available: set[str], now: datetime) -> int:
    """Source Items gone from YouTube are taken down from now, unless a playlist still lists them as
    available; one that's available again isn't any more. Returns how many were newly taken down."""
    with conn:
        conn.executemany("UPDATE source_items SET taken_down_at = NULL WHERE id = ?", [(i,) for i in available])
        return sum(
            conn.execute(
                "UPDATE source_items SET taken_down_at = ? WHERE id = ? AND taken_down_at IS NULL", (_iso(now), i)
            ).rowcount
            for i in gone - available
        )


def record_lost(conn: sqlite3.Connection, video_id: str, listed_title: str, now: datetime) -> str:
    """A video already taken down when first seen: only its ID and what the playlist calls it are known."""
    source_item_id = youtube_source_item_id(video_id)
    conn.execute(
        "INSERT OR IGNORE INTO source_items"
        " (id, kind, external_id, url, title, recorded_at, status, status_changed_at, taken_down_at)"
        " VALUES (?, 'youtube', ?, ?, ?, ?, ?, ?, ?)",
        (source_item_id, video_id, watch_url(video_id), listed_title, _iso(now), Status.LOST, _iso(now), _iso(now)),
    )
    return source_item_id


def save_playlist_entry(conn: sqlite3.Connection, playlist_id: str, source_item_id: str, position: int) -> None:
    conn.execute(
        "INSERT INTO playlist_entries (playlist_id, source_item_id, position) VALUES (?, ?, ?)"
        " ON CONFLICT (playlist_id, source_item_id) DO UPDATE SET position = excluded.position",
        (playlist_id, source_item_id, position),
    )


# --- Sync ---------------------------------------------------------------------


def source_items_needing_search(conn: sqlite3.Connection, requested_in_review: bool = False) -> list[SearchTarget]:
    """Newest additions first, so a long first Sync proposes the recent stuff first. With
    `requested_in_review`, only those whose search the user asked for again in Review."""
    placeholders = ",".join("?" * len(NEEDS_SEARCH))
    requested = " AND search_requested = 1" if requested_in_review else ""
    rows = conn.execute(
        f"SELECT * FROM source_items WHERE status IN ({placeholders}){requested} ORDER BY seq DESC", NEEDS_SEARCH
    ).fetchall()
    return [_search_target(conn, r) for r in rows]


def proposals_to_check(conn: sqlite3.Connection) -> list[SearchTarget]:
    """Proposals, to check against the Library again: the user may have got their Track since."""
    rows = conn.execute(
        "SELECT * FROM source_items WHERE status = ? AND identified_at IS NOT NULL ORDER BY seq DESC", (Status.PROPOSED,)
    ).fetchall()
    return [_search_target(conn, r) for r in rows]


def _search_target(conn: sqlite3.Connection, row: sqlite3.Row) -> SearchTarget:
    video = VideoText(
        title=row["title"], description=row["description"], channel=row["channel"],
        music_artist=row["music_artist"], music_track=row["music_track"], music_album=row["music_album"],
        duration=row["duration"],
    )
    guess = _guess(row["guess"]) if row["guess"] else None
    return SearchTarget(
        row["id"], video, guess, _identification(conn, row), Scope(row["scope"]), row["duration"],
        frozenset(json.loads(row["different_from"])),
    )


def _identification(conn: sqlite3.Connection, row: sqlite3.Row) -> Identification | None:
    if row["identified_at"] is None:
        return None
    return Identification(
        artist=row["identified_artist"] or "",
        title=row["identified_title"] or "",
        release=_release(conn, row["release_id"]),
        track_index=row["track_index"],
        full_release=bool(row["full_release"]),
        unsure=row["unsure"],
    )


def _release(conn: sqlite3.Connection, release_id: int | None) -> Release | None:
    if release_id is None:
        return None
    row = conn.execute("SELECT data FROM releases WHERE id = ?", (release_id,)).fetchone()
    return Release.from_json(row[0]) if row else None


def save_guess(conn: sqlite3.Connection, source_item_id: str, guess: TitleGuess) -> None:
    with conn:
        conn.execute("UPDATE source_items SET guess = ? WHERE id = ?", (json.dumps(asdict(guess)), source_item_id))


def _guess(stored: str) -> TitleGuess:
    return TitleGuess(**json.loads(stored))


def guess_for(conn: sqlite3.Connection, seq: int) -> TitleGuess:
    """The title reader's guess, or for a Source Item proposed before there was one, its Identification."""
    row = conn.execute("SELECT guess, identified_artist, identified_title FROM source_items WHERE seq = ?", (seq,)).fetchone()
    if row is None:
        raise LookupError(f"No Source Item {seq}")
    if row["guess"]:
        return _guess(row["guess"])
    return TitleGuess(artist=row["identified_artist"] or "", title=row["identified_title"] or "")


def save_identification(
    conn: sqlite3.Connection, source_item_id: str, identification: Identification, scope: Scope, now: datetime
) -> bool:
    """The tool's own Identification, replacing any it made before without a Release. Returns False,
    changing nothing, if the user corrected it in Review meanwhile (a correction always has a Release) or decided on
    the Source Item."""
    placeholders = ",".join("?" * len(NEEDS_SEARCH))
    with conn:
        where = f"id = ? AND release_id IS NULL AND status IN ({placeholders})"
        return bool(_write_identification(conn, where, (source_item_id, *NEEDS_SEARCH), identification, scope, now))


def _write_identification(
    conn: sqlite3.Connection, where: str, args: tuple[object, ...], identification: Identification, scope: Scope,
    now: datetime,
) -> int:
    """Write the Identification to the Source Items `where` picks; returns how many."""
    release = identification.release
    if release is not None:
        conn.execute(
            "INSERT INTO releases (id, data) VALUES (?, ?) ON CONFLICT (id) DO UPDATE SET data = excluded.data",
            (release.id, release.to_json()),
        )
    return conn.execute(
        f"UPDATE source_items SET identified_at = ?, identified_artist = ?, identified_title = ?, release_id = ?,"
        f" track_index = ?, full_release = ?, unsure = ?, scope = ? WHERE {where}",
        (
            _iso(now), identification.artist, identification.title, release.id if release else None,
            identification.track_index, int(identification.full_release), identification.unsure, scope, *args,
        ),
    ).rowcount


def recent_search_times(conn: sqlite3.Connection, since: float) -> list[float]:
    """Unix times of Soulseek searches since `since`, oldest first. Older records are dropped."""
    with conn:
        conn.execute("DELETE FROM soulseek_searches WHERE at <= ?", (since,))
    return [r[0] for r in conn.execute("SELECT at FROM soulseek_searches ORDER BY at")]


def record_search_time(conn: sqlite3.Connection, at: float) -> None:
    with conn:
        conn.execute("INSERT INTO soulseek_searches (at) VALUES (?)", (at,))


def save_search_result(
    conn: sqlite3.Connection, source_item_id: str, candidates: list[OfferedCandidate], now: datetime
) -> bool:
    """Store the Candidates; the Source Item becomes Proposed, or Not Found if there are none.

    Returns False, changing nothing, if the Source Item was decided on (say Rejected) while Sync was searching.
    """
    placeholders = ",".join("?" * len(NEEDS_SEARCH))
    with conn:
        # The status update goes first: it takes the write lock, so a Review action can't slip in between.
        updated = conn.execute(
            f"UPDATE source_items SET status = ?, status_changed_at = ?, search_requested = 0,"
            f" chosen_candidate_id = NULL, proposed_seq = NULL, search_count = search_count + 1, last_searched_at = ?,"
            f" warning = NULL, in_library = NULL WHERE id = ? AND status IN ({placeholders})",
            (Status.PROPOSED if candidates else Status.NOT_FOUND, _iso(now), _iso(now), source_item_id, *NEEDS_SEARCH),
        ).rowcount
        if not updated:
            return False
        conn.execute("DELETE FROM candidates WHERE source_item_id = ?", (source_item_id,))
        candidate_ids = [_save_candidate(conn, source_item_id, rank, c) for rank, c in enumerate(candidates)]
        if candidate_ids:
            conn.execute(
                "UPDATE source_items SET chosen_candidate_id = ?,"
                " proposed_seq = (SELECT COALESCE(MAX(proposed_seq), 0) + 1 FROM source_items) WHERE id = ?",
                (candidate_ids[0], source_item_id),
            )
    return True


def _save_candidate(conn: sqlite3.Connection, source_item_id: str, rank: int, c: OfferedCandidate) -> int | None:
    candidate_id = conn.execute(
        "INSERT INTO candidates (source_item_id, rank, username, filename, folder, file_count, size, bitrate,"
        " length, upload_speed, has_free_slot, flag, lengths_off) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (source_item_id, rank, c.username, c.filename, c.folder, c.file_count, c.size, c.bitrate,
         c.length, c.upload_speed, int(c.has_free_slot), c.flag, int(c.lengths_off)),
    ).lastrowid
    conn.executemany(
        "INSERT INTO candidate_files (candidate_id, ordinal, filename, size, bitrate, length, track_index)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(candidate_id, i, f.filename, f.size, f.bitrate, f.length, f.track_index) for i, f in enumerate(c.files)],
    )
    return candidate_id


def save_ownership(
    conn: sqlite3.Connection, source_item_id: str, status: Status, matches: list[LibraryMatch], now: datetime
) -> bool:
    """The Source Item is Owned or Possibly Owned: these Library Tracks match it. An Owned one's go into
    its Mirrored Playlists. Returns False, changing nothing, if it was decided on in Review meanwhile."""
    placeholders = ",".join("?" * len(CAN_TURN_OUT_OWNED))
    with conn:
        updated = conn.execute(
            f"UPDATE source_items SET status = ?, status_changed_at = ?, search_requested = 0,"
            f" chosen_candidate_id = NULL, proposed_seq = NULL, warning = NULL, in_library = ?"
            f" WHERE id = ? AND status IN ({placeholders})",
            (status, _iso(now), _matches_json(matches), source_item_id, *CAN_TURN_OUT_OWNED),
        ).rowcount
        if not updated:
            return False
        conn.execute("DELETE FROM candidates WHERE source_item_id = ?", (source_item_id,))
        if status is Status.OWNED:
            _save_mirrored_tracks(conn, source_item_id, [m.track.persistent_id for m in matches])
    return True


def _matches_json(matches: list[LibraryMatch]) -> str:
    return json.dumps([asdict(m) for m in matches])


def _matches(stored: str | None) -> list[LibraryMatch]:
    return [LibraryMatch(LibraryTrack(**m["track"]), m["sure"]) for m in json.loads(stored)] if stored else []


def bring_back_snoozed(conn: sqlite3.Connection, now: datetime) -> int:
    """Snoozed Proposals come back at the next Sync, unchanged: same Candidates, same pick."""
    with conn:
        seqs = [r[0] for r in conn.execute("SELECT seq FROM source_items WHERE status = ? ORDER BY seq DESC", (Status.SNOOZED,))]
        for seq in seqs:
            conn.execute(
                "UPDATE source_items SET status = ?, status_changed_at = ?,"
                " proposed_seq = (SELECT COALESCE(MAX(proposed_seq), 0) + 1 FROM source_items) WHERE seq = ?",
                (Status.PROPOSED, _iso(now), seq),
            )
    return len(seqs)


# --- Review -------------------------------------------------------------------


def source_items_with_status(conn: sqlite3.Connection, *statuses: Status) -> list[SourceItemView]:
    """Newest additions first."""
    placeholders = ",".join("?" * len(statuses))
    rows = conn.execute(
        f"SELECT * FROM source_items WHERE status IN ({placeholders}) ORDER BY seq DESC", statuses
    ).fetchall()
    return [_source_item_view(conn, row) for row in rows]


def proposals_ready_after(conn: sqlite3.Connection, proposed_seq: int) -> list[SourceItemView]:
    """Proposals that became ready after `proposed_seq`, in the order they became ready."""
    rows = conn.execute(
        "SELECT * FROM source_items WHERE status = ? AND proposed_seq > ? ORDER BY proposed_seq",
        (Status.PROPOSED, proposed_seq),
    ).fetchall()
    return [_source_item_view(conn, row) for row in rows]


def source_item_view(conn: sqlite3.Connection, seq: int) -> SourceItemView | None:
    row = conn.execute("SELECT * FROM source_items WHERE seq = ?", (seq,)).fetchone()
    return _source_item_view(conn, row) if row else None


def latest_proposed_seq(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COALESCE(MAX(proposed_seq), 0) FROM source_items").fetchone()[0]


def _source_item_view(conn: sqlite3.Connection, row: sqlite3.Row) -> SourceItemView:
    playlists = [
        r["title"]
        for r in conn.execute(
            "SELECT p.title FROM playlist_entries e JOIN playlists p USING (playlist_id)"
            " WHERE e.source_item_id = ? ORDER BY p.title",
            (row["id"],),
        )
    ]
    release = _release(conn, row["release_id"])
    files: dict[int, list[CandidateFileView]] = {}
    for f in conn.execute(
        "SELECT f.* FROM candidate_files f JOIN candidates c ON c.id = f.candidate_id WHERE c.source_item_id = ?"
        " ORDER BY f.candidate_id, f.ordinal",
        (row["id"],),
    ):
        t = f["track_index"]
        expected = release.tracks[t].duration if release is not None and t is not None and t < len(release.tracks) else None
        files.setdefault(f["candidate_id"], []).append(CandidateFileView(f["filename"], f["length"], t, expected))
    candidates = [
        CandidateView(
            id=c["id"], rank=c["rank"], username=c["username"], filename=c["filename"],
            file_count=c["file_count"], size=c["size"], bitrate=c["bitrate"], upload_speed=c["upload_speed"],
            has_free_slot=bool(c["has_free_slot"]), flag=c["flag"], folder=c["folder"], length=c["length"],
            lengths_off=bool(c["lengths_off"]), files=files.get(c["id"], []),
        )
        for c in conn.execute("SELECT * FROM candidates WHERE source_item_id = ? ORDER BY rank", (row["id"],))
    ]
    return SourceItemView(
        seq=row["seq"], id=row["id"], url=row["url"], external_id=row["external_id"], title=row["title"],
        channel=row["channel"], status=Status(row["status"]), identified_artist=row["identified_artist"],
        identified_title=row["identified_title"], chosen_candidate_id=row["chosen_candidate_id"],
        proposed_seq=row["proposed_seq"], search_count=row["search_count"],
        last_searched_at=row["last_searched_at"], download_candidate_id=row["download_candidate_id"],
        downloaded_bytes=row["downloaded_bytes"], download_size=row["download_size"], warning=row["warning"],
        playlists=playlists, candidates=candidates, release=release,
        track_index=row["track_index"], full_release=bool(row["full_release"]), unsure=row["unsure"],
        scope=Scope(row["scope"]), search_requested=bool(row["search_requested"]),
        in_mirrored_playlist=conn.execute(
            "SELECT 1 FROM mirrored_tracks WHERE source_item_id = ? LIMIT 1", (row["id"],)
        ).fetchone() is not None,
        in_library=_matches(row["in_library"]),
        taken_down_at=row["taken_down_at"],
        duration=row["duration"],
    )


def choose_candidate(conn: sqlite3.Connection, seq: int, candidate_id: int) -> None:
    with conn:
        updated = conn.execute(
            "UPDATE source_items SET chosen_candidate_id = ? WHERE seq = ? AND status = ?"
            " AND EXISTS (SELECT 1 FROM candidates c WHERE c.id = ? AND c.source_item_id = source_items.id)",
            (candidate_id, seq, Status.PROPOSED, candidate_id),
        ).rowcount
    if not updated:
        raise InvalidTransition("That Candidate can't be chosen for this Source Item")


def _transition(conn: sqlite3.Connection, seq: int, allowed_from: tuple[Status, ...], to: Status, now: datetime) -> None:
    placeholders = ",".join("?" * len(allowed_from))
    with conn:
        updated = conn.execute(
            f"UPDATE source_items SET status = ?, status_changed_at = ? WHERE seq = ? AND status IN ({placeholders})",
            (to, _iso(now), seq, *allowed_from),
        ).rowcount
    if not updated:
        raise InvalidTransition(f"Can't move this Source Item to {to}")


def approve(conn: sqlite3.Connection, seq: int, now: datetime) -> None:
    _transition(conn, seq, (Status.PROPOSED,), Status.APPROVED, now)


def reject(conn: sqlite3.Connection, seq: int, now: datetime) -> None:
    # Not Found Source Items can be rejected too, so the tool stops looking for them.
    _transition(conn, seq, (Status.PROPOSED, Status.NOT_FOUND), Status.REJECTED, now)


def snooze(conn: sqlite3.Connection, seq: int, now: datetime) -> None:
    _transition(conn, seq, (Status.PROPOSED,), Status.SNOOZED, now)


def switch_scope(conn: sqlite3.Connection, seq: int, now: datetime) -> None:
    """Switch a Proposal (or Not Found Source Item) between Track and Release; it's searched for again."""
    row = conn.execute("SELECT * FROM source_items WHERE seq = ?", (seq,)).fetchone()
    if row is None or row["status"] not in CAN_SWITCH_SCOPE:
        raise InvalidTransition("Only a Proposal or a Not Found Source Item can switch between Track and Release")
    identification = _identification(conn, row)
    if identification is None or not can_switch_scope(identification.release, identification.full_release):
        raise InvalidTransition("Only a Track on a known Release can switch between Track and Release")
    scope = Scope.TRACK if row["scope"] == Scope.RELEASE else Scope.RELEASE
    correct_identification(conn, seq, identification, scope, now)


def correct_identification(
    conn: sqlite3.Connection, seq: int, identification: Identification, scope: Scope, now: datetime
) -> None:
    """The user's own Identification (or scope) replaces the tool's; the Source Item is searched for again."""
    placeholders = ",".join("?" * len(CAN_SEARCH_AGAIN))
    with conn:
        # The status goes first, guarded: it takes the write lock, so a download or Sync can't slip in.
        updated = conn.execute(
            f"UPDATE source_items SET status = ?, status_changed_at = ?, search_requested = 1, in_library = NULL"
            f" WHERE seq = ? AND status IN ({placeholders})",
            (Status.RECORDED, _iso(now), seq, *CAN_SEARCH_AGAIN),
        ).rowcount
        if updated:
            _write_identification(conn, "seq = ?", (seq,), identification, scope, now)
    if not updated:
        raise InvalidTransition("This Source Item's Identification can't be corrected now")


def settle_owned(conn: sqlite3.Connection, seq: int, now: datetime) -> None:
    """The user says the Possibly Owned Source Item's Library Track is the same thing: it's Owned, and that
    Library Track goes into its Mirrored Playlists."""
    with conn:
        updated = conn.execute(
            "UPDATE source_items SET status = ?, status_changed_at = ? WHERE seq = ? AND status = ?",
            (Status.OWNED, _iso(now), seq, Status.POSSIBLY_OWNED),
        ).rowcount
        if updated:
            row = conn.execute("SELECT id, in_library FROM source_items WHERE seq = ?", (seq,)).fetchone()
            _save_mirrored_tracks(conn, row["id"], [m.track.persistent_id for m in _matches(row["in_library"])])
    if not updated:
        raise InvalidTransition("Only a Possibly Owned Source Item can be settled")


def settle_different(conn: sqlite3.Connection, seq: int, now: datetime) -> None:
    """The user says the Possibly Owned Source Item's Library Track is different: it's searched for and
    proposed as usual, and that Library Track never counts for it again."""
    row = conn.execute("SELECT in_library, different_from FROM source_items WHERE seq = ?", (seq,)).fetchone()
    if row is None:
        raise InvalidTransition("No such Source Item")
    different = [m.track.persistent_id for m in _matches(row["in_library"]) if not m.sure]
    with conn:
        updated = conn.execute(
            "UPDATE source_items SET status = ?, status_changed_at = ?, search_requested = 1, in_library = NULL,"
            " different_from = ? WHERE seq = ? AND status = ?",
            (Status.RECORDED, _iso(now), json.dumps([*json.loads(row["different_from"]), *different]), seq,
             Status.POSSIBLY_OWNED),
        ).rowcount
    if not updated:
        raise InvalidTransition("Only a Possibly Owned Source Item can be settled")


def undo_reject(conn: sqlite3.Connection, seq: int, now: datetime) -> None:
    has_candidates = conn.execute(
        "SELECT 1 FROM candidates c JOIN source_items s ON s.id = c.source_item_id WHERE s.seq = ?", (seq,)
    ).fetchone()
    _transition(conn, seq, (Status.REJECTED,), Status.PROPOSED if has_candidates else Status.NOT_FOUND, now)


def send_back(conn: sqlite3.Connection, seq: int, now: datetime) -> None:
    """The user says the Imported Source Item's files were the wrong Tracks, and deletes them from the Library
    by hand: it's proposed again without the Candidate they came from (Not Found, if that was the last),
    its Tracks come out of its Mirrored Playlists, and they never count as its Track again."""
    row = conn.execute(
        "SELECT id, download_candidate_id, different_from FROM source_items WHERE seq = ? AND status = ?",
        (seq, Status.IMPORTED),
    ).fetchone()
    if row is None:
        raise InvalidTransition("Only an Imported Source Item can be sent back")
    with conn:
        wrong = [
            r[0] for r in conn.execute("SELECT persistent_id FROM mirrored_tracks WHERE source_item_id = ?", (row["id"],))
        ]
        conn.execute("DELETE FROM mirrored_tracks WHERE source_item_id = ?", (row["id"],))
        conn.execute("DELETE FROM candidates WHERE id = ?", (row["download_candidate_id"],))
        best = conn.execute(
            "SELECT id FROM candidates WHERE source_item_id = ? ORDER BY rank LIMIT 1", (row["id"],)
        ).fetchone()
        conn.execute(
            "UPDATE source_items SET status = ?, status_changed_at = ?, chosen_candidate_id = ?,"
            " proposed_seq = CASE WHEN ? THEN (SELECT COALESCE(MAX(proposed_seq), 0) + 1 FROM source_items) END,"
            " warning = NULL, download_candidate_id = NULL, downloaded_bytes = NULL, download_size = NULL,"
            " different_from = ? WHERE seq = ?",
            (
                Status.PROPOSED if best else Status.NOT_FOUND, _iso(now), best[0] if best else None, best is not None,
                json.dumps([*json.loads(row["different_from"]), *wrong]), seq,
            ),
        )


# --- Downloads ----------------------------------------------------------------


@dataclass(frozen=True)
class ApprovedProposal:
    """What the download worker needs to fetch and import one approved Proposal."""

    seq: int
    source_item_id: str
    identification: Identification
    scope: Scope
    # The chosen one first, then the fallbacks best first: those whose lengths fit, or aren't known.
    candidates: list[CandidateView]
    different_from: frozenset[str] = frozenset()  # Library Tracks the user said are a different Track
    left_out: int = 0  # Candidates that are never fallbacks, since their lengths don't fit


@dataclass(frozen=True)
class MirroredPlaylist:
    name: str  # the same as its YouTube Playlist's
    persistent_ids: list[str]  # its Tracks, in YouTube order


def start_next_download(conn: sqlite3.Connection, now: datetime) -> ApprovedProposal | None:
    """The Source Item approved longest ago becomes Downloading. None when nothing is waiting."""
    row = conn.execute(
        "SELECT * FROM source_items WHERE status = ? ORDER BY status_changed_at, seq LIMIT 1", (Status.APPROVED,)
    ).fetchone()
    if row is None:
        return None
    with conn:
        conn.execute(
            "UPDATE source_items SET status = ?, status_changed_at = ?, warning = NULL, download_candidate_id = NULL,"
            " downloaded_bytes = NULL, download_size = NULL WHERE seq = ?",
            (Status.DOWNLOADING, _iso(now), row["seq"]),
        )
    view = _source_item_view(conn, row)
    # A fallback is downloaded without the user seeing it, so none whose lengths say it's another Track.
    candidates = [c for c in view.candidates if c.id == view.chosen_candidate_id or not c.lengths_off]
    return ApprovedProposal(
        seq=view.seq,
        source_item_id=view.id,
        identification=_identification(conn, row) or Identification(view.identified_artist or "", view.identified_title or ""),
        scope=view.scope,
        candidates=sorted(candidates, key=lambda c: (c.id != view.chosen_candidate_id, c.rank)),
        different_from=frozenset(json.loads(row["different_from"])),
        left_out=len(view.candidates) - len(candidates),
    )


def requeue_interrupted_downloads(conn: sqlite3.Connection, now: datetime) -> None:
    """Downloads cut off when the Review server stopped start again from the beginning."""
    with conn:
        conn.execute(
            "UPDATE source_items SET status = ?, status_changed_at = ? WHERE status = ?",
            (Status.APPROVED, _iso(now), Status.DOWNLOADING),
        )


def save_download_progress(conn: sqlite3.Connection, seq: int, candidate_id: int, received: int, size: int) -> None:
    with conn:
        conn.execute(
            "UPDATE source_items SET download_candidate_id = ?, downloaded_bytes = ?, download_size = ? WHERE seq = ?",
            (candidate_id, received, size, seq),
        )


def finish_import(conn: sqlite3.Connection, seq: int, persistent_ids: list[str], now: datetime) -> None:
    """The Source Item is in Music, and these Library Tracks go into its Mirrored Playlists."""
    with conn:
        conn.execute(
            "UPDATE source_items SET status = ?, status_changed_at = ? WHERE seq = ?", (Status.IMPORTED, _iso(now), seq)
        )
        source_item_id = conn.execute("SELECT id FROM source_items WHERE seq = ?", (seq,)).fetchone()[0]
        _save_mirrored_tracks(conn, source_item_id, persistent_ids)


def _save_mirrored_tracks(conn: sqlite3.Connection, source_item_id: str, persistent_ids: list[str]) -> None:
    conn.execute("DELETE FROM mirrored_tracks WHERE source_item_id = ?", (source_item_id,))
    conn.executemany(
        "INSERT INTO mirrored_tracks (source_item_id, ordinal, persistent_id) VALUES (?, ?, ?)",
        [(source_item_id, ordinal, pid) for ordinal, pid in enumerate(persistent_ids)],
    )


def download_not_found(conn: sqlite3.Connection, seq: int, warning: str, now: datetime) -> None:
    """Every Candidate failed to download: the Source Item is Not Found, and retried at the next Sync."""
    _end_download(conn, seq, Status.NOT_FOUND, warning, now)


def stop_download(conn: sqlite3.Connection, seq: int, warning: str, now: datetime) -> None:
    """The download or import needs the user: the Source Item is Stopped, with a warning saying why."""
    _end_download(conn, seq, Status.STOPPED, warning, now)


def _end_download(conn: sqlite3.Connection, seq: int, status: Status, warning: str, now: datetime) -> None:
    with conn:
        conn.execute(
            "UPDATE source_items SET status = ?, status_changed_at = ?, warning = ? WHERE seq = ?",
            (status, _iso(now), warning, seq),
        )


def save_warning(conn: sqlite3.Connection, source_item_id: str, warning: str) -> None:
    with conn:
        conn.execute("UPDATE source_items SET warning = ? WHERE id = ?", (warning, source_item_id))


def mirrored_playlists_containing(conn: sqlite3.Connection, source_item_id: str) -> list[MirroredPlaylist]:
    """The Mirrored Playlists of every YouTube Playlist the Source Item is in, as the tool records them."""
    playlists = conn.execute(
        "SELECT p.playlist_id, p.title FROM playlist_entries e JOIN playlists p USING (playlist_id)"
        " WHERE e.source_item_id = ? ORDER BY p.title",
        (source_item_id,),
    ).fetchall()
    return [_mirrored_playlist(conn, p["playlist_id"], p["title"]) for p in playlists]


def mirrored_playlists(conn: sqlite3.Connection, urls: list[str]) -> list[MirroredPlaylist]:
    """The Mirrored Playlists of the YouTube Playlists at these URLs that have any Tracks yet."""
    placeholders = ",".join("?" * len(urls))
    playlists = conn.execute(
        f"SELECT playlist_id, title FROM playlists WHERE url IN ({placeholders}) ORDER BY title", urls
    ).fetchall()
    return [m for p in playlists if (m := _mirrored_playlist(conn, p["playlist_id"], p["title"])).persistent_ids]


def _mirrored_playlist(conn: sqlite3.Connection, playlist_id: str, title: str) -> MirroredPlaylist:
    persistent_ids = [
        r[0]
        for r in conn.execute(
            "SELECT m.persistent_id FROM playlist_entries e JOIN mirrored_tracks m USING (source_item_id)"
            " WHERE e.playlist_id = ? ORDER BY e.position, m.ordinal",
            (playlist_id,),
        )
    ]
    return MirroredPlaylist(name=title, persistent_ids=persistent_ids)
