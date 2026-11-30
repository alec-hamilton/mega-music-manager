"""Encoding and tagging audio files: ffmpeg (LAME) and mutagen."""

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mutagen
from mutagen.apev2 import APEv2
from mutagen.flac import FLAC
from mutagen.id3 import APIC, ID3, TALB, TDRC, TIT2, TPE1, TPE2, TPUB, TRCK, TXXX, PictureType
from mutagen.mp4 import MP4Tags


class AudioError(Exception):
    pass


def audio_codec(path: Path) -> str:
    """ffmpeg's name for the codec of the file's first audio stream, such as 'flac' or 'aac'."""
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise AudioError(f"couldn't read {path.name}: {result.stderr.strip()[-300:] or 'no audio stream'}")
    return result.stdout.strip()


def encode_mp3_320(original: Path) -> Path:
    """Encode to MP3 320 kbps CBR next to `original`, keeping its tags. Returns the new file."""
    dest = original.with_suffix(".mp3")
    result = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(original),
            "-map", "0:a:0", "-map_metadata", "0",
            # A fixed bitrate with LAME is constant bitrate. ID3v2.3 suits older CDJs best.
            "-c:a", "libmp3lame", "-b:a", "320k", "-id3v2_version", "3",
            str(dest),
        ],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        dest.unlink(missing_ok=True)
        raise AudioError(f"couldn't encode {original.name}: {result.stderr.strip()[-300:]}")
    return dest


@dataclass(frozen=True)
class Tags:
    artist: str
    title: str
    album: str | None = None  # the Release's title
    album_artist: str | None = None
    track_number: int | None = None
    track_total: int | None = None
    year: int | None = None
    label: str | None = None
    catalogue_number: str | None = None
    cover: bytes | None = None  # JPEG or PNG


@dataclass(frozen=True)
class OwnTags:
    """What a downloaded file's own tags say, read before encoding (which drops pictures) and tagging."""

    title: str | None = None
    track_number: int | None = None
    cover: bytes | None = None  # the embedded front cover, or any embedded picture


def read_own_tags(path: Path) -> OwnTags:
    """The file's own title, track number and cover art, from whichever tag format it carries.
    Missing or unreadable tags give nothing rather than fail the download."""
    try:
        file = mutagen.File(path)  # pyright: ignore[reportPrivateImportUsage]
    except Exception:  # mutagen raises a variety of errors on odd files
        return OwnTags()
    tags = file.tags if file is not None else None
    if isinstance(file, FLAC):
        return OwnTags(_first_value(tags, "title"), _track_number(_first_value(tags, "tracknumber")), _front_cover(file.pictures))
    if isinstance(tags, ID3):  # MP3, AIFF, WAV
        title, track = tags.get("TIT2"), tags.get("TRCK")
        return OwnTags(
            str(title.text[0]) if title and title.text else None,
            _track_number(str(track.text[0])) if track and track.text else None,
            _front_cover(tags.getall("APIC")),
        )
    if isinstance(tags, MP4Tags):  # ALAC
        numbers, covers = tags.get("trkn"), tags.get("covr")
        return OwnTags(_first_value(tags, "\xa9nam"), numbers[0][0] or None if numbers else None, bytes(covers[0]) if covers else None)
    if isinstance(tags, APEv2):  # WavPack, Monkey's Audio, TAK
        cover = tags.get("Cover Art (Front)")
        return OwnTags(
            str(tags["Title"]) if "Title" in tags else None,
            _track_number(str(tags["Track"])) if "Track" in tags else None,
            cover.value.split(b"\0", 1)[-1] if cover is not None else None,  # the picture's file name, NUL, its bytes
        )
    return OwnTags()


def _first_value(tags: object, key: str) -> str | None:
    values = getattr(tags, "get", lambda _: None)(key)
    return str(values[0]) if values else None


def _front_cover(pictures: list[Any]) -> bytes | None:
    """The front cover among a file's embedded pictures (FLAC's or ID3's), or else the first of them."""
    front = [p for p in pictures if p.type == PictureType.COVER_FRONT]
    return (front or pictures)[0].data if pictures else None


def _track_number(text: str | None) -> int | None:
    """'3', '03' or '3/10' is 3."""
    number = (text or "").split("/", 1)[0].strip()
    return int(number) or None if number.isdigit() else None


def write_tags(path: Path, tags: Tags) -> None:
    """Replace an MP3's tags with these. ID3v2.3, which older CDJs read best; no ID3v1."""
    id3 = ID3()
    id3.add(TPE1(encoding=3, text=tags.artist))
    id3.add(TIT2(encoding=3, text=tags.title))
    if tags.album:
        id3.add(TALB(encoding=3, text=tags.album))
    if tags.album_artist:
        id3.add(TPE2(encoding=3, text=tags.album_artist))
    if tags.track_number:
        id3.add(TRCK(encoding=3, text=f"{tags.track_number}/{tags.track_total}" if tags.track_total else str(tags.track_number)))
    if tags.year:
        id3.add(TDRC(encoding=3, text=str(tags.year)))
    if tags.label:
        id3.add(TPUB(encoding=3, text=tags.label))
    if tags.catalogue_number:
        id3.add(TXXX(encoding=3, desc="CATALOGNUMBER", text=tags.catalogue_number))
    if tags.cover:
        mime = "image/png" if tags.cover.startswith(b"\x89PNG") else "image/jpeg"
        id3.add(APIC(encoding=3, mime=mime, type=PictureType.COVER_FRONT, desc="Cover", data=tags.cover))
    try:
        id3.save(path, v1=0, v2_version=3)
    except mutagen.MutagenError as e:  # pyright: ignore[reportPrivateImportUsage]
        raise AudioError(f"couldn't tag {path.name}: {e}") from e
