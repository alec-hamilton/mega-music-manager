"""The state database. Snapshot, Sync and the Review page share it (WAL mode)."""

import fcntl
import sqlite3
from pathlib import Path

# Append-only: each entry upgrades the schema by one version (PRAGMA user_version).
MIGRATIONS: list[str] = [
    """
    CREATE TABLE playlists (
        playlist_id TEXT PRIMARY KEY,
        url TEXT NOT NULL,
        title TEXT NOT NULL
    );

    CREATE TABLE source_items (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,   -- recording order: higher = added more recently
        id TEXT NOT NULL UNIQUE,                 -- e.g. 'youtube:<video id>'
        kind TEXT NOT NULL,
        external_id TEXT NOT NULL,
        url TEXT NOT NULL,
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        channel TEXT NOT NULL DEFAULT '',
        duration INTEGER,
        music_artist TEXT,
        music_track TEXT,
        music_album TEXT,
        recorded_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'recorded',
        status_changed_at TEXT NOT NULL,
        identified_artist TEXT,
        identified_title TEXT,
        chosen_candidate_id INTEGER,
        proposed_seq INTEGER,                    -- order Proposals became ready, for live updates
        search_count INTEGER NOT NULL DEFAULT 0,
        last_searched_at TEXT
    );

    CREATE TABLE playlist_entries (
        playlist_id TEXT NOT NULL REFERENCES playlists (playlist_id),
        source_item_id TEXT NOT NULL REFERENCES source_items (id),
        position INTEGER NOT NULL,
        PRIMARY KEY (playlist_id, source_item_id)
    );

    CREATE TABLE candidates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_item_id TEXT NOT NULL REFERENCES source_items (id),
        rank INTEGER NOT NULL,
        username TEXT NOT NULL,
        filename TEXT NOT NULL,                  -- full shared path of the file (or first file of a folder)
        file_count INTEGER NOT NULL DEFAULT 1,
        size INTEGER NOT NULL,
        bitrate INTEGER,
        length INTEGER,
        upload_speed REAL NOT NULL,
        has_free_slot INTEGER NOT NULL
    );
    CREATE INDEX candidates_by_source_item ON candidates (source_item_id);

    CREATE TABLE soulseek_searches (at REAL NOT NULL);
    """,
    """
    ALTER TABLE candidates ADD COLUMN flag TEXT;                -- shown in Review, e.g. 'low bitrate'

    ALTER TABLE source_items ADD COLUMN download_candidate_id INTEGER;  -- the Candidate being downloaded
    ALTER TABLE source_items ADD COLUMN downloaded_bytes INTEGER;
    ALTER TABLE source_items ADD COLUMN download_size INTEGER;
    ALTER TABLE source_items ADD COLUMN warning TEXT;           -- shown in Review when something needs the user

    -- The Library Tracks each Source Item contributes to its Mirrored Playlists, in order.
    -- A Mirrored Playlist is its YouTube Playlist's entries, in YouTube order, mapped through this.
    CREATE TABLE mirrored_tracks (
        source_item_id TEXT NOT NULL REFERENCES source_items (id),
        ordinal INTEGER NOT NULL,
        persistent_id TEXT NOT NULL,                            -- Music's persistent ID for the Track
        PRIMARY KEY (source_item_id, ordinal)
    );
    """,
    """
    -- Discogs releases that Source Items were identified as, so Review and tagging needn't ask again.
    CREATE TABLE releases (
        id INTEGER PRIMARY KEY,                                 -- the Discogs release ID
        data TEXT NOT NULL                                      -- the release as JSON
    );

    ALTER TABLE source_items ADD COLUMN guess TEXT;             -- the title reader's guess as JSON: read once
    ALTER TABLE source_items ADD COLUMN identified_at TEXT;     -- when the guess was matched against Discogs
    ALTER TABLE source_items ADD COLUMN release_id INTEGER REFERENCES releases (id);
    ALTER TABLE source_items ADD COLUMN track_index INTEGER;    -- the Source Item's Track on the Release's tracklist
    ALTER TABLE source_items ADD COLUMN full_release INTEGER NOT NULL DEFAULT 0;  -- the Source Item is the whole Release
    ALTER TABLE source_items ADD COLUMN unsure TEXT;            -- why the Identification may be wrong, shown in Review
    ALTER TABLE source_items ADD COLUMN scope TEXT NOT NULL DEFAULT 'track';      -- 'track' or 'release' (Expansion)
    ALTER TABLE source_items ADD COLUMN search_requested INTEGER NOT NULL DEFAULT 0;  -- searched again from Review

    ALTER TABLE candidates ADD COLUMN folder TEXT;              -- a Release Candidate's shared folder, downloaded whole
    """,
    """
    -- The Library Tracks an Owned or Possibly Owned Source Item matched, as JSON, in Mirrored Playlist order.
    ALTER TABLE source_items ADD COLUMN in_library TEXT;
    """,
    """
    -- Library Tracks the user said are different from the Source Item's Track, as a JSON list of persistent IDs.
    ALTER TABLE source_items ADD COLUMN different_from TEXT NOT NULL DEFAULT '[]';
    -- When a Snapshot found it gone from YouTube (a Takedown). A flag: it doesn't change the status.
    ALTER TABLE source_items ADD COLUMN taken_down_at TEXT;
    """,
    """
    -- The releases table now also holds Releases read from an uploader's folder (ADR 0004), under
    -- negative IDs. Proposals of a Track whose Release Discogs didn't list, though the guess names it, go
    -- back to Waiting for a Sync, so that the next one looks for a folder of it. (Not Found ones are
    -- looked for again anyway.) The Discogs result is kept, so Discogs isn't asked again.
    CREATE TEMP TABLE without_release AS SELECT id FROM source_items
        WHERE status IN ('proposed', 'snoozed') AND identified_at IS NOT NULL AND release_id IS NULL
        AND (json_extract(guess, '$.release_title') IS NOT NULL OR json_extract(guess, '$.full_release'));
    DELETE FROM candidates WHERE source_item_id IN (SELECT id FROM without_release);
    UPDATE source_items SET status = 'recorded', status_changed_at = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'),
        chosen_candidate_id = NULL, proposed_seq = NULL, warning = NULL
        WHERE id IN (SELECT id FROM without_release);
    DROP TABLE without_release;
    """,
    """
    -- Releases read from an uploader's folder counted a Track twice when the folder held it in two
    -- formats. Their Source Items go back to Waiting for a Sync without the Release (as Discogs left
    -- them), so that the next Sync reads the folder again.
    CREATE TEMP TABLE on_folder_release AS SELECT id FROM source_items
        WHERE status IN ('proposed', 'snoozed', 'not_found') AND release_id < 0;
    DELETE FROM candidates WHERE source_item_id IN (SELECT id FROM on_folder_release);
    UPDATE source_items SET status = 'recorded', status_changed_at = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'),
        release_id = NULL, track_index = NULL, scope = 'track', chosen_candidate_id = NULL, proposed_seq = NULL,
        warning = NULL,
        unsure = CASE WHEN COALESCE(unsure, '') = '' THEN 'not found on Discogs' ELSE unsure || '; not found on Discogs' END
        WHERE id IN (SELECT id FROM on_folder_release);
    DROP TABLE on_folder_release;
    DELETE FROM releases WHERE id < 0 AND id NOT IN (SELECT release_id FROM source_items WHERE release_id IS NOT NULL);
    """,
    """
    -- Every file in each Candidate, as Soulseek listed it, for Review to show against the tracklist.
    CREATE TABLE candidate_files (
        candidate_id INTEGER NOT NULL REFERENCES candidates (id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL,
        filename TEXT NOT NULL,                                 -- full shared path
        size INTEGER NOT NULL,
        bitrate INTEGER,
        length INTEGER,                                         -- seconds
        track_index INTEGER,                                    -- a Release Candidate's file: its Track on the Release
        PRIMARY KEY (candidate_id, ordinal)
    );
    -- A file's length doesn't fit its Track's: such a Candidate is never a download fallback.
    ALTER TABLE candidates ADD COLUMN lengths_off INTEGER NOT NULL DEFAULT 0;
    -- Proposals so far have no files recorded, so they go back to Waiting for a Sync, which records them.
    CREATE TEMP TABLE without_files AS SELECT id FROM source_items WHERE status IN ('proposed', 'snoozed');
    DELETE FROM candidates WHERE source_item_id IN (SELECT id FROM without_files);
    UPDATE source_items SET status = 'recorded', status_changed_at = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'),
        chosen_candidate_id = NULL, proposed_seq = NULL, warning = NULL
        WHERE id IN (SELECT id FROM without_files);
    DROP TABLE without_files;
    """,
    """
    -- The title reader took single Tracks for whole Releases (often a title Track: "Artist - Vacuum",
    -- from the Vacuum EP), so every Track of the Release went into the Mirrored Playlists. It now sees
    -- each video's length, and a video too short for its Release is one Track of it. Those it read as a
    -- whole Release and that the user hasn't approved go back to Waiting for a Sync, to be read again, and
    -- come out of the Mirrored Playlists until then.
    CREATE TEMP TABLE read_as_whole AS SELECT id FROM source_items
        WHERE full_release = 1 AND json_extract(guess, '$.full_release')
        AND status IN ('proposed', 'snoozed', 'not_found', 'owned', 'possibly_owned');
    DELETE FROM candidates WHERE source_item_id IN (SELECT id FROM read_as_whole);
    DELETE FROM mirrored_tracks WHERE source_item_id IN (SELECT id FROM read_as_whole);
    UPDATE source_items SET status = 'recorded', status_changed_at = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'),
        guess = NULL, identified_at = NULL, identified_artist = NULL, identified_title = NULL, release_id = NULL,
        track_index = NULL, full_release = 0, unsure = NULL, scope = 'track', chosen_candidate_id = NULL,
        proposed_seq = NULL, warning = NULL, in_library = NULL, search_requested = 0
        WHERE id IN (SELECT id FROM read_as_whole);
    DROP TABLE read_as_whole;
    """,
]


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    # Sync and the Review server may both open a brand-new database at once.
    with open(path.with_name(path.name + ".migrate-lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    version: int = conn.execute("PRAGMA user_version").fetchone()[0]
    for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
        conn.executescript(f"BEGIN; {script}; PRAGMA user_version = {number}; COMMIT;")
