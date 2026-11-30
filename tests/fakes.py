"""In-memory stand-ins for the outside world: YouTube, the title reader, Discogs, Soulseek, Music and the clock."""

import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import mutagen
from mutagen.id3 import ID3
from mutagen.mp3 import MP3, BitrateMode, MPEGInfo

from mega_music_manager.discogs import ReleaseNotFound, SearchCriteria
from mega_music_manager.music import AddedTrack, LibraryTrack, MusicError
from mega_music_manager.releases import Release, ReleaseTrack
from mega_music_manager.soulseek import FoundFile, FoundFolder, SoulseekError, file_name
from mega_music_manager.titles import TitleGuess, VideoText
from mega_music_manager.youtube import PlaylistEntry, PlaylistListing, VideoDetails


@dataclass
class FakeVideo:
    video_id: str
    title: str
    channel: str = "Some Uploader"
    description: str = ""
    duration: int | None = 240
    taken_down: bool = False  # still listed in its playlists, as YouTube lists a deleted video


def video(video_id: str, title: str, **kwargs: object) -> FakeVideo:
    return FakeVideo(video_id, title, **kwargs)  # type: ignore[arg-type]


class FakeYouTube:
    def __init__(self) -> None:
        self._playlists: dict[str, tuple[str, list[FakeVideo]]] = {}

    def add_playlist(self, url: str, title: str, videos: list[FakeVideo]) -> None:
        """Or change what an existing playlist holds, and in what order."""
        self._playlists[url] = (title, videos)

    def list_playlist(self, url: str, use_cookies: bool) -> PlaylistListing:
        title, videos = self._playlists[url]
        return PlaylistListing(
            playlist_id=url.rsplit("=", 1)[-1],
            title=title,
            entries=[
                PlaylistEntry(v.video_id, "[Deleted video]", available=False) if v.taken_down
                else PlaylistEntry(video_id=v.video_id, title=v.title)
                for v in videos
            ],
        )

    def video_details(self, video_id: str, use_cookies: bool) -> VideoDetails | None:
        for _, videos in self._playlists.values():
            for v in videos:
                if v.video_id == video_id and not v.taken_down:
                    return VideoDetails(
                        video_id=v.video_id,
                        title=v.title,
                        description=v.description,
                        channel=v.channel,
                        duration=v.duration,
                    )
        return None


# --- The title reader (Gemini) -----------------------------------------------


class FakeTitleReader:
    """Reads the guesses a test scripts for each video title. Any other title it reads the obvious
    way, "Artist - Title", as a single Track it's sure of."""

    def __init__(self) -> None:
        self._guesses: dict[str, TitleGuess] = {}

    def reads(self, video_title: str, guess: TitleGuess) -> None:
        self._guesses[video_title] = guess

    def read(self, video: VideoText) -> TitleGuess:
        if video.title in self._guesses:
            return self._guesses[video.title]
        artist, _, title = video.title.partition(" - ")
        return TitleGuess(artist=artist.strip(), title=title.strip())


# --- Discogs (the Release lookup) ---------------------------------------------


def release(
    release_id: int,
    artist: str,
    title: str,
    tracks: list[str | tuple[str, str]],
    label: str | None = None,
    catalogue_number: str | None = None,
    year: int | None = None,
) -> Release:
    """A Discogs release. Each Track is its title, or (artist, title) on a compilation."""
    return Release(
        id=release_id,
        artist=artist,
        title=title,
        tracks=[
            ReleaseTrack(position=str(i + 1), title=t, duration=240)
            if isinstance(t, str)
            else ReleaseTrack(position=str(i + 1), title=t[1], artist=t[0], duration=240)
            for i, t in enumerate(tracks)
        ],
        label=label,
        catalogue_number=catalogue_number,
        year=year,
        cover_url=f"https://i.discogs.com/{release_id}.jpg",
        url=f"https://www.discogs.com/release/{release_id}",
    )


def cover_art(release_id: int) -> bytes:
    """What the fake Discogs serves as a release's cover: a JPEG, as far as tags are concerned."""
    return b"\xff\xd8\xff\xe0 cover of release %d" % release_id


class FakeDiscogs:
    """Discogs with a handful of releases. Search matches loosely, like the real thing."""

    def __init__(self) -> None:
        self.releases: dict[int, Release] = {}

    def add(self, *releases: Release) -> None:
        for r in releases:
            self.releases[r.id] = r

    def search(self, criteria: SearchCriteria) -> list[int]:
        def matches(r: Release) -> bool:
            track_titles = " ".join(t.title for t in r.tracks).lower()
            artists = " ".join([r.artist, *(t.artist for t in r.tracks if t.artist)]).lower()
            words = f"{artists} {r.title} {track_titles}".lower()
            return all((
                not criteria.artist or criteria.artist.lower() in artists,
                not criteria.track or criteria.track.lower() in track_titles,
                not criteria.release_title or criteria.release_title.lower() in r.title.lower(),
                not criteria.catalogue_number or criteria.catalogue_number == r.catalogue_number,
                not criteria.query or all(w in words for w in criteria.query.lower().split()),
            ))

        return [r.id for r in self.releases.values() if matches(r)]

    def release(self, release_id: int) -> Release:
        if release_id not in self.releases:
            raise ReleaseNotFound(f"no release {release_id}")
        return self.releases[release_id]

    def main_release(self, master_id: int) -> int:
        """The first release added with that master: the original, in these tests."""
        versions = [r.id for r in self.releases.values() if r.master_id == master_id]
        if not versions:
            raise ReleaseNotFound(f"no master {master_id}")
        return versions[0]

    def cover_art(self, url: str) -> bytes:
        return cover_art(int(url.rsplit("/", 1)[-1].removesuffix(".jpg")))


# --- Soulseek -----------------------------------------------------------------


@dataclass(frozen=True)
class SharedFile(FoundFile):
    """A file an uploader shares: what Soulseek reports about it, plus what's really in it."""

    codec: str | None = "libmp3lame"  # the ffmpeg encoder that makes the file; None for a non-audio file
    tagged: bool = True  # tagged files carry the shared artist and title
    own_tags: tuple[str, int] | None = None  # a folder's file can carry its own title and track number


def _shared(
    username: str, filename: str, bitrate: int | None, codec: str | None, tagged: bool, length: int | None = 240
) -> SharedFile:
    return SharedFile(
        username=username,
        filename=filename,
        size=9_000_000,
        bitrate=bitrate,
        length=length,
        upload_speed=1.5,
        has_free_slot=True,
        codec=codec,
        tagged=tagged,
    )


def mp3(
    username: str = "uploader1",
    bitrate: int | None = 320,
    filename: str = "@@music\\Some Track.mp3",
    tagged: bool = True,
    length: int | None = 240,
) -> SharedFile:
    """An MP3 file. Soulseek reports its length (in seconds) as `length`."""
    return _shared(username, filename, bitrate, "libmp3lame", tagged, length)


_LOSSLESS_ENCODERS = {"flac": "flac", "wav": "pcm_s16le", "aiff": "pcm_s16be", "m4a": "alac", "wv": "wavpack"}


def lossless(
    username: str = "uploader1", extension: str = "flac", bitrate: int | None = None, tagged: bool = True,
    length: int | None = 240,
) -> SharedFile:
    """A lossless file. Soulseek reports a bitrate for some, such as ALAC in an .m4a."""
    return _shared(username, f"@@music\\Some Track.{extension}", bitrate, _LOSSLESS_ENCODERS[extension], tagged, length)


def aac_in_m4a(username: str, reported_bitrate: int) -> SharedFile:
    """An .m4a that Soulseek reports at a lossless bitrate, but which holds AAC."""
    return _shared(username, "@@music\\Some Track.m4a", reported_bitrate, "aac", tagged=True)


@dataclass(frozen=True)
class SharedFolder:
    username: str
    folder: str
    files: list[SharedFile]


def folder(
    username: str, path: str, names: list[str], bitrate: int | None = None, tagged: dict[str, tuple[str, int]] | None = None,
    length: int | None = 240,
) -> SharedFolder:
    """A shared folder of files, each made by the encoder its extension suggests and `length` seconds
    long, as far as Soulseek says. They're untagged, but for those `tagged` gives a title and track number."""
    codecs = {**_LOSSLESS_ENCODERS, "mp3": "libmp3lame"}
    files = []
    for name in names:
        extension = name.rsplit(".", 1)[-1]
        codec = codecs.get(extension)
        mp3_bitrate = bitrate if codec == "libmp3lame" else None
        shared = _shared(username, f"{path}\\{name}", mp3_bitrate, codec, tagged=False, length=length if codec else None)
        files.append(replace(shared, own_tags=(tagged or {}).get(name)))
    return SharedFolder(username, path, files)


def picture(shared_path: str) -> bytes:
    """What a picture an uploader shares holds: a JPEG, as far as tags are concerned."""
    return b"\xff\xd8\xff\xe0 picture at " + shared_path.encode()


def write_test_audio(path: Path, codec: str, bitrate: int | None, tags: dict[str, str]) -> None:
    """One second of real audio, made by the ffmpeg encoder `codec`, with these tags."""
    args = ["-c:a", codec, *(["-b:a", f"{bitrate}k"] if codec == "libmp3lame" and bitrate else [])]
    metadata = [arg for key, value in tags.items() for arg in ("-metadata", f"{key}={value}")]
    subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=1", *args, *metadata, str(path)],
        check=True,
    )


@dataclass
class FakeSoulseek:
    shares: dict[tuple[str, str], list[SharedFile]] = field(default_factory=dict)
    folders: dict[tuple[str | None, str], list[SharedFolder]] = field(default_factory=dict)
    failing: dict[str, str] = field(default_factory=dict)  # uploader -> how their downloads fail
    served: dict[str, bytes] = field(default_factory=dict)  # uploader -> the bytes of the last file they sent

    def share(self, artist: str, title: str, *files: SharedFile) -> None:
        self.shares.setdefault((artist, title), []).extend(files)

    def share_release(self, artist: str | None, release_title: str, *folders: SharedFolder) -> None:
        """Folders found by an album search for this artist (None: no artist given) and Release title."""
        self.folders.setdefault((artist, release_title), []).extend(folders)

    def fail(self, username: str) -> None:
        self.failing[username] = "refused the transfer"

    def stall(self, username: str) -> None:
        self.failing[username] = "stalled with no progress"

    def search_track(self, artist: str, title: str) -> list[FoundFile]:
        return list(self.shares.get((artist, title), []))

    def search_release(self, artist: str | None, release_title: str) -> list[FoundFolder]:
        return [
            FoundFolder(f.username, f.folder, list(f.files), upload_speed=1.5, has_free_slot=True)
            for f in self.folders.get((artist, release_title), [])
        ]

    def download_folder(
        self, username: str, folder: str, dest_dir: Path, on_progress: Callable[[int, int | None], None]
    ) -> list[Path]:
        if username in self.failing:
            raise SoulseekError(f"{username} {self.failing[username]}")
        shared = next(f for folders in self.folders.values() for f in folders if (f.username, f.folder) == (username, folder))
        # Like Sockseek, the files land in a folder named after the shared one.
        written = []
        for f in shared.files:
            path = dest_dir / file_name(folder) / file_name(f.filename)
            path.parent.mkdir(parents=True, exist_ok=True)
            if f.codec:
                title, track = f.own_tags or (None, None)
                write_test_audio(path, f.codec, f.bitrate, {"title": title, "track": str(track)} if title else {})
            elif f.extension in ("jpg", "png"):
                path.write_bytes(picture(f.filename))
            else:
                path.write_bytes(b"not audio")
            written.append(path)
        total = sum(f.size for f in shared.files)
        on_progress(total, None)
        return written

    def download(
        self, username: str, filename: str, dest_dir: Path, on_progress: Callable[[int, int | None], None]
    ) -> list[Path]:
        if username in self.failing:
            raise SoulseekError(f"{username} {self.failing[username]}")
        (artist, title), shared = next(
            (key, f) for key, files in self.shares.items() for f in files
            if f.username == username and f.filename == filename
        )
        path = dest_dir / file_name(filename)
        assert shared.codec, "only audio files are shared on their own"
        write_test_audio(path, shared.codec, shared.bitrate, {"artist": artist, "title": title} if shared.tagged else {})
        on_progress(shared.size // 2, shared.size)
        on_progress(shared.size, shared.size)
        self.served[username] = path.read_bytes()
        return [path]


# --- Music --------------------------------------------------------------------


@dataclass
class FakeTrack:
    persistent_id: str
    file: Path
    name: str | None
    artist: str | None
    album: str | None = None
    duration: float | None = None

    @property
    def bitrate(self) -> int:
        return round(self._mp3_info().bitrate / 1000)  # pyright: ignore[reportAttributeAccessIssue]  # set at parse time

    @property
    def is_cbr(self) -> bool:
        return self._mp3_info().bitrate_mode == BitrateMode.CBR

    @property
    def release_tags(self) -> dict[str, str]:
        """The tags that place the Track on its Release, as Music would show them."""
        tags = ID3(self.file)
        frames = {
            "album": "TALB", "album artist": "TPE2", "track": "TRCK", "year": "TDRC", "label": "TPUB",
            "catalogue number": "TXXX:CATALOGNUMBER",
        }
        return {name: str(tags[frame].text[0]) for name, frame in frames.items() if frame in tags}

    @property
    def cover(self) -> bytes | None:
        pictures = ID3(self.file).getall("APIC")
        return pictures[0].data if pictures else None

    def audio(self) -> bytes:
        """The file without its tags: what's left is the audio as encoded."""
        return without_tags(self.file.read_bytes())

    def _mp3_info(self) -> MPEGInfo:
        info = MP3(self.file).info
        assert isinstance(info, MPEGInfo), f"{self.file.name} isn't an MP3"
        return info


class FakeMusic:
    """Music with an in-memory Library and playlists. Like the real thing, it reads a file's tags
    when the file is added, and copies the file into its media folder unless told not to."""

    def __init__(self, media_folder: Path) -> None:
        self.media_folder = media_folder
        self.copies_files = True
        self.tracks: dict[str, FakeTrack] = {}
        self.playlists: dict[tuple[str, str], list[str]] = {}

    def has(self, artist: str, name: str, album: str = "Some Album", duration: float = 240) -> None:
        """A Track that was in the Library before the tool came along."""
        persistent_id = f"{len(self.tracks) + 1:016X}"
        file = self.media_folder / "Music" / f"{len(self.tracks) + 1} {name}.mp3"  # never read
        self.tracks[persistent_id] = FakeTrack(persistent_id, file, name, artist, album, duration)

    def library_tracks(self) -> list[LibraryTrack]:
        return [
            LibraryTrack(t.persistent_id, t.name or "", t.artist or "", t.album or "", t.duration)
            for t in self.tracks.values()
        ]

    def add_file(self, path: Path) -> AddedTrack:
        location = path
        if self.copies_files:
            location = self.media_folder / "Music" / f"{len(self.tracks) + 1} {path.name}"
            location.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, location)
        tags = mutagen.File(location, easy=True)  # pyright: ignore[reportPrivateImportUsage]
        persistent_id = f"{len(self.tracks) + 1:016X}"
        self.tracks[persistent_id] = FakeTrack(
            persistent_id=persistent_id,
            file=location,
            name=_first(tags, "title") or path.stem,
            artist=_first(tags, "artist"),
            album=_first(tags, "album"),
            duration=tags.info.length if tags else None,  # pyright: ignore[reportOptionalMemberAccess]
        )
        return AddedTrack(persistent_id=persistent_id, location=location)

    def replace_playlist(self, folder: str, name: str, persistent_ids: list[str]) -> None:
        if missing := [i for i in persistent_ids if i not in self.tracks]:
            raise MusicError(f"{len(missing)} Track(s) are no longer in the Library: {missing}")
        self.playlists[(folder, name)] = list(persistent_ids)

    def delete(self, artist: str, name: str) -> None:
        """The user deletes a Track from the Library by hand: it goes from every playlist too."""
        persistent_id = self.track(artist, name).persistent_id
        del self.tracks[persistent_id]
        for playlist in self.playlists.values():
            playlist[:] = [i for i in playlist if i != persistent_id]

    def track(self, artist: str, name: str) -> FakeTrack:
        matches = [t for t in self.tracks.values() if t.artist == artist and t.name == name]
        assert len(matches) == 1, f"expected one {artist} – {name} in Music, found {len(matches)}"
        return matches[0]

    def playlist(self, folder: str, name: str) -> list[str]:
        """The playlist's Tracks as 'Artist – Name'."""
        return [f"{self.tracks[i].artist} – {self.tracks[i].name}" for i in self.playlists.get((folder, name), [])]


def without_tags(data: bytes) -> bytes:
    """An MP3 file's bytes without its ID3 tags."""
    if data[:3] == b"ID3":  # ID3v2 header: 10 bytes, then a 28-bit size
        size = (data[6] << 21) | (data[7] << 14) | (data[8] << 7) | data[9]
        data = data[10 + size:]
    if data[-128:-125] == b"TAG":  # ID3v1 trailer
        data = data[:-128]
    return data


def _first(tags: object, key: str) -> str | None:
    values = getattr(tags, "get", lambda _: None)(key)
    return values[0] if values else None


class FakeClock:
    def __init__(self) -> None:
        self._now = datetime(2026, 11, 11, 9, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, **kwargs: float) -> None:
        self._now += timedelta(**kwargs)

    def sleep(self, seconds: float) -> None:
        self.advance(seconds=seconds)
