"""Format rules (ADR 0001): which shared files are good enough, and which downloads are encoded."""

from enum import IntEnum
from pathlib import Path

from .soulseek import file_extension

# Any lossless format ffmpeg can decode is welcome, since it all becomes MP3 320 kbps CBR.
LOSSLESS_EXTENSIONS = frozenset({"flac", "wav", "aiff", "aif", "ape", "wv", "tta", "tak", "shn", "dsf", "dff"})
# These hold lossless or lossy audio (.m4a: ALAC or AAC; .wma: WMA Lossless or WMA). Only lossless
# audio reaches this bitrate, and the codec is checked again once the file is downloaded.
MAYBE_LOSSLESS_EXTENSIONS = frozenset({"m4a", "wma"})
MIN_LOSSLESS_BITRATE = 500
# Never taken (ADR 0001), but recognised as audio rather than, say, a folder's cover picture.
OTHER_LOSSY_EXTENSIONS = frozenset({"ogg", "opus", "aac", "mp2", "mpc", "ac3"})
# ffmpeg's names for the lossless codecs above (PCM ones all start with 'pcm_').
LOSSLESS_CODECS = frozenset({
    "flac", "alac", "ape", "wavpack", "tta", "tak", "shorten", "wmalossless",
    "dsd_lsbf", "dsd_msbf", "dsd_lsbf_planar", "dsd_msbf_planar",
})


class Quality(IntEnum):
    """How a shared file measures up to the format rules, best last."""

    NEVER = 0  # other lossy formats: never taken
    LOW = 1  # MP3 below the minimum bitrate, or of unknown bitrate: only when nothing else exists
    GOOD = 2  # MP3 at the minimum bitrate or above
    LOSSLESS = 3


def is_audio(extension: str) -> bool:
    return extension in LOSSLESS_EXTENSIONS | MAYBE_LOSSLESS_EXTENSIONS | OTHER_LOSSY_EXTENSIONS | {"mp3"}


def is_lossless(extension: str, bitrate: int | None) -> bool:
    """Whether a shared file looks lossless from what Soulseek reports about it."""
    if extension in LOSSLESS_EXTENSIONS:
        return True
    return extension in MAYBE_LOSSLESS_EXTENSIONS and (bitrate or 0) >= MIN_LOSSLESS_BITRATE


def is_lossless_codec(codec: str) -> bool:
    return codec in LOSSLESS_CODECS or codec.startswith("pcm_")


def quality(extension: str, bitrate: int | None, min_mp3_bitrate: int) -> Quality:
    if is_lossless(extension, bitrate):
        return Quality.LOSSLESS
    if extension == "mp3":
        return Quality.GOOD if bitrate is not None and bitrate >= min_mp3_bitrate else Quality.LOW
    return Quality.NEVER


def best_copies(file_names: list[str]) -> list[int]:
    """A folder can hold a Track twice: by the same name in another format, or again in a subfolder
    ('[original]'). Which of these files to keep, one per name, in name order: lossless before possibly
    lossless before MP3."""
    best: dict[str, int] = {}
    for i, name in enumerate(file_names):
        stem = name.rsplit(".", 1)[0].lower()
        if stem not in best or _copy_rank(name) < _copy_rank(file_names[best[stem]]):
            best[stem] = i
    return sorted(best.values(), key=lambda i: file_names[i].lower())


def _copy_rank(name: str) -> int:
    extension = file_extension(name)
    return 0 if extension in LOSSLESS_EXTENSIONS else 1 if extension in MAYBE_LOSSLESS_EXTENSIONS else 2


def needs_encoding(path: Path) -> bool:
    """Lossless downloads become MP3 320 kbps CBR; MP3s are imported unchanged."""
    return file_extension(path.name) != "mp3"
