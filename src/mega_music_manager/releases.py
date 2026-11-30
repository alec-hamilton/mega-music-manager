"""Releases and their tracklists. A tracklist comes from Discogs or, when Discogs doesn't list the
Release, from an uploader's Soulseek folder of it (ADR 0004)."""

import hashlib
import json
import re
from dataclasses import asdict, dataclass, replace

from .formats import best_copies, is_audio
from .soulseek import FoundFolder, file_name


@dataclass(frozen=True)
class ReleaseTrack:
    position: str  # as Discogs writes it: "A1", "3", "2-04"
    title: str  # including the mix, as the record names it: "Track (Club Mix)"
    artist: str | None = None  # set when it differs from the Release's artist, as on compilations
    duration: int | None = None  # seconds


@dataclass(frozen=True)
class Release:
    id: int  # Discogs' release ID; negative for a Release whose tracklist comes from an uploader's folder
    artist: str  # "Various" for a compilation
    title: str
    tracks: list[ReleaseTrack]
    label: str | None = None
    catalogue_number: str | None = None
    year: int | None = None
    cover_url: str | None = None
    url: str = ""  # the release's page on discogs.com
    master_id: int | None = None
    folder: str | None = None  # the uploader's folder (full shared path) the tracklist was read from

    @property
    def from_folder(self) -> bool:
        """Discogs doesn't list the Release: its tracklist is an uploader's folder's audio files."""
        return self.folder is not None

    @property
    def folder_name(self) -> str:
        return file_name(self.folder or "")

    @property
    def is_compilation(self) -> bool:
        return is_various(self.artist)

    def track_artist(self, index: int) -> str:
        return self.tracks[index].artist or self.artist

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, text: str) -> "Release":
        data = json.loads(text)
        data["tracks"] = [ReleaseTrack(**t) for t in data["tracks"]]
        return cls(**data)


def release_from_folder(
    folder: FoundFolder, artist: str, title: str, label: str | None, catalogue_number: str | None, year: int | None
) -> Release | None:
    """The Release an uploader's folder holds, its tracklist read from the folder's audio files in name
    order, each Track once however many copies the folder has. What the files can't say (artist, title,
    label and the rest) comes from the caller. None when the folder holds no audio."""
    audio = [f for f in folder.files if is_audio(f.extension)]
    audio = [audio[i] for i in best_copies([file_name(f.filename) for f in audio])]
    if not audio:
        return None
    release = Release(
        id=0,
        artist=artist,
        title=title,
        tracks=[
            ReleaseTrack(str(i + 1), title_from_file_name(file_name(f.filename), artist, title), duration=f.length)
            for i, f in enumerate(audio)
        ],
        label=label,
        catalogue_number=catalogue_number,
        year=year,
        folder=folder.folder,
    )
    # Never a Discogs ID. Source Items share the Release only when all of it is the same: another guess,
    # or the uploader's files changing, makes another, so no Source Item's Release changes under it.
    digest = hashlib.sha256(f"{folder.username}\n{release.to_json()}".encode()).digest()
    return replace(release, id=-1 - int.from_bytes(digest[:7], "big"))


def is_various(artist: str) -> bool:
    """The artist a compilation is credited to."""
    return artist.strip().lower() in ("various", "various artists")


# "01 ", "01. ", "1-", "01 - ", "1-01 ", "A1 ": a track number (after any disc number), or a vinyl side
# and number, before the title.
_TRACK_NUMBER_PREFIX = re.compile(
    r"^\s*(?:\d{1,2}-(?=\d))?(?P<side>[A-Za-z]?)(?P<number>\d{1,3})(?:\s*[-._)]\s*|\s+)(?=\S)"
)


def title_from_file_name(name: str, artist: str | None = None, release_title: str | None = None) -> str:
    """A Track's title from its file's name, without the track number and, if given, the artist and
    Release title it may start with: '01-other_joe-inhale_the_mist.flac' is 'inhale the mist' for the
    artist 'Other Joe', and so is 'Other Joe - The Best - 01 Inhale the Mist.flac' on 'The Best'."""
    return _read_file_name(name, artist, release_title)[1]


def track_number_from_file_name(name: str, artist: str | None = None, release_title: str | None = None) -> int | None:
    """The track number a file's name gives, if any (a vinyl position like 'A1' gives none)."""
    return _read_file_name(name, artist, release_title)[0]


def _read_file_name(name: str, *known_names: str | None) -> tuple[int | None, str]:
    stem = title = name.rsplit(".", 1)[0]
    # A known name followed by a dash: 'Other Joe - ', 'other_joe-'.
    prefixes = [
        re.compile(r"^\s*" + r"[\W_]+".join(map(re.escape, words)) + r"[\s_]*[-–]+[\s_]*", re.IGNORECASE)
        for known in known_names
        if known and (words := re.findall(r"[^\W_]+", known))
    ]
    numbered = None
    stripped = True
    while stripped:  # each pass takes something off the front, so it ends
        stripped = False
        if numbered is None and (numbered := _TRACK_NUMBER_PREFIX.match(title)):
            title, stripped = title[numbered.end():], True
        for prefix in prefixes:
            if known := prefix.match(title):
                title, stripped = title[known.end():], True
    number = int(numbered["number"]) if numbered and not numbered["side"] else None
    return number or None, " ".join(title.replace("_", " ").split()) or stem
