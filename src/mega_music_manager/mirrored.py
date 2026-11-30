"""Mirrored Playlists: one per YouTube Playlist, with the same name, in a "YouTube" folder in Music.

The tool keeps its own record of each one's Tracks, in YouTube order, and rewrites the Music playlist
to match it, so hand edits don't last. The record only grows: a Takedown never takes a Track out.
"""

import sqlite3

from . import store
from .app import App
from .music import MusicError

FOLDER = "YouTube"


def youtube_order(recorded: list[str], listed: list[str]) -> list[str]:
    """A YouTube Playlist's Source Items in the order its Mirrored Playlist keeps them: as YouTube lists
    them now, with each one gone from the listing (a Takedown) right after whatever came before it in
    the tool's record. `recorded` is that record's order, `listed` YouTube's."""
    order = list(dict.fromkeys(listed))
    still_listed = set(order)
    after = -1  # where in `order` the last recorded Source Item went
    for source_item_id in recorded:
        if source_item_id in still_listed:
            after = order.index(source_item_id)
        elif source_item_id not in order:
            after += 1
            order.insert(after, source_item_id)
    return order


def rewrite_containing(app: App, conn: sqlite3.Connection, source_item_id: str) -> None:
    """Rewrite the Mirrored Playlists the Source Item is in, now its Tracks are in the Library. What goes
    wrong shows on the Source Item in Review."""
    problems = rewrite(app, store.mirrored_playlists_containing(conn, source_item_id))
    if problems:
        store.save_warning(conn, source_item_id, " ".join(problems) + " It catches up at the next Sync.")


def rewrite(app: App, playlists: list[store.MirroredPlaylist]) -> list[str]:
    """Rewrite each Mirrored Playlist in Music from the tool's record. Returns what went wrong."""
    problems: list[str] = []
    for playlist in playlists:
        try:
            app.music.replace_playlist(FOLDER, playlist.name, playlist.persistent_ids)
        except MusicError as e:
            problems.append(f"The Mirrored Playlist {playlist.name} couldn't be updated: {e}.")
    return problems
