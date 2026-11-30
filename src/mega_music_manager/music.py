"""The Music app: a thin adapter over its scripting interface (JXA through osascript).

Needs only the "control Music" permission, never Full Disk Access.
"""

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class LibraryTrack:
    """A Track in the Library, as Music names it."""

    persistent_id: str
    name: str
    artist: str
    album: str = ""
    duration: float | None = None  # seconds


@dataclass(frozen=True)
class AddedTrack:
    persistent_id: str
    location: Path | None  # the file Music plays: inside its media folder if it made its own copy


class MusicError(Exception):
    pass


class Music(Protocol):
    def library_tracks(self) -> list[LibraryTrack]:
        """Every Track in the Library, read in bulk: scripting Music track by track is slow on
        macOS 26. Raises MusicError if Music can't be read."""
        ...

    def add_file(self, path: Path) -> AddedTrack:
        """Add an audio file to the Library. Raises MusicError if Music can't."""
        ...

    def replace_playlist(self, folder: str, name: str, persistent_ids: list[str]) -> None:
        """Make the playlist `name` inside the folder `folder` (creating either if missing)
        hold exactly these Library Tracks, in this order. Raises MusicError if Music can't."""
        ...


# Asking a whole element list for one property is a single Apple Event, however many Tracks there are.
_LIBRARY_TRACKS = """
function run() {
  const music = Application('Music');
  const tracks = music.sources().find(s => s.kind() === 'library').libraryPlaylists[0].tracks;
  if (!tracks.length) return JSON.stringify({});
  return JSON.stringify({
    persistentIds: tracks.persistentID(), names: tracks.name(), artists: tracks.artist(),
    albums: tracks.album(), durations: tracks.duration(),
  });
}
"""

_ADD_FILE = """
function run(argv) {
  const music = Application('Music');
  const track = music.add(Path(argv[0]));
  if (!track) throw new Error('Music did not add ' + argv[0]);
  let location = null;
  try { const file = track.location(); location = file ? file.toString() : null; } catch (e) {}
  return JSON.stringify({ persistentId: track.persistentID(), location: location });
}
"""

# Appends when the playlist already starts with the wanted Tracks (the usual case), otherwise
# empties it and refills it. Deleting a user playlist's tracks removes them from that playlist only.
_REPLACE_PLAYLIST = """
function run(argv) {
  const folderName = argv[0], playlistName = argv[1], wanted = JSON.parse(argv[2]);
  const music = Application('Music');
  // Folders only show up among the app's playlists: the library source's user playlists leave them out.
  const named = name => music.playlists.whose({ name: name })();
  const parentId = p => { try { return p.parent.persistentID(); } catch (e) { return null; } };

  // The top-level folder of that name, and a plain (not smart, not folder) playlist inside it.
  let folder = named(folderName).find(p => p.class() === 'folderPlaylist' && parentId(p) === null);
  if (!folder) folder = music.make({ new: 'folderPlaylist', withProperties: { name: folderName } });
  const folderId = folder.persistentID();

  let playlist = named(playlistName).find(
    p => p.class() === 'userPlaylist' && !p.smart() && parentId(p) === folderId
  );
  if (!playlist) {
    playlist = music.make({ new: 'userPlaylist', withProperties: { name: playlistName } });
    music.move(playlist, { to: folder });
  }

  const current = playlist.tracks.length ? playlist.tracks.persistentID() : [];
  const keep = current.length <= wanted.length && current.every((id, i) => id === wanted[i]) ? current.length : 0;
  if (keep === 0 && current.length) music.delete(playlist.tracks);

  const library = music.sources().find(s => s.kind() === 'library').libraryPlaylists[0];
  const libraryIds = library.tracks.persistentID();
  const missing = [];
  for (const id of wanted.slice(keep)) {
    const index = libraryIds.indexOf(id);
    if (index < 0) { missing.push(id); continue; }
    music.duplicate(library.tracks[index], { to: playlist });
  }
  return JSON.stringify({ missing: missing });
}
"""


class OsascriptMusic:
    def __init__(self, timeout: int = 600) -> None:
        # Scripting Music on macOS 26 is slow, and the first call waits for the permission prompt.
        self._timeout = timeout

    def library_tracks(self) -> list[LibraryTrack]:
        result = json.loads(self._run(_LIBRARY_TRACKS))
        columns = zip(
            result.get("persistentIds", []), result.get("names", []), result.get("artists", []),
            result.get("albums", []), result.get("durations", []), strict=True,
        )
        return [
            LibraryTrack(persistent_id, name or "", artist or "", album or "", duration)
            for persistent_id, name, artist, album, duration in columns
        ]

    def add_file(self, path: Path) -> AddedTrack:
        result = json.loads(self._run(_ADD_FILE, str(path)))
        location = result.get("location")
        return AddedTrack(persistent_id=result["persistentId"], location=Path(location) if location else None)

    def replace_playlist(self, folder: str, name: str, persistent_ids: list[str]) -> None:
        result = json.loads(self._run(_REPLACE_PLAYLIST, folder, name, json.dumps(persistent_ids)))
        if result.get("missing"):
            raise MusicError(f"{len(result['missing'])} Track(s) are no longer in the Library: {result['missing']}")

    def _run(self, script: str, *args: str) -> str:
        try:
            result = subprocess.run(
                ["osascript", "-l", "JavaScript", "-e", script, *args],
                capture_output=True, text=True, timeout=self._timeout, check=False,
            )
        except subprocess.TimeoutExpired as e:
            raise MusicError(f"Music didn't answer within {self._timeout}s") from e
        if result.returncode != 0:
            raise MusicError((result.stderr or result.stdout).strip()[-500:] or f"osascript exited with {result.returncode}")
        return result.stdout.strip()
