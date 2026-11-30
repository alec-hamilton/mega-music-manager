"""Which Candidates a Proposal offers, best first: the format rules (ADR 0001) on top of Sockseek's own
ranking and, for a Release, a check of each folder against the Release's tracklist. Within each format,
Candidates whose lengths fit come first."""

from dataclasses import dataclass, replace

from .formats import Quality, is_audio, quality
from .identify import match_files
from .releases import Release
from .soulseek import FoundFile, FoundFolder, file_name


@dataclass(frozen=True)
class OfferedFile:
    """One file in a Candidate, as Soulseek lists it."""

    filename: str  # full shared path
    size: int
    bitrate: int | None
    length: int | None  # seconds
    track_index: int | None = None  # a Release Candidate's file: which Track on the Release it was matched to


@dataclass(frozen=True)
class OfferedCandidate:
    username: str
    filename: str  # the shared file, or a folder's first audio file
    size: int  # bytes; a folder's include everything in it, since all of it is downloaded
    bitrate: int | None  # a folder's lowest
    length: int | None  # seconds; a folder's audio files' together
    upload_speed: float  # MB/s
    has_free_slot: bool
    folder: str | None = None  # set for a Release Candidate: the shared folder, downloaded whole
    file_count: int = 1  # audio files
    flag: str | None = None  # shown in Review when the Candidate falls short
    files: tuple[OfferedFile, ...] = ()  # every file in it, pictures and logs too
    lengths_off: bool = False  # a file's length doesn't fit its Track's


@dataclass(frozen=True)
class ExpectedLength:
    """How long a Track Candidate's file should be, and whose length that is."""

    seconds: int
    of: str  # "Track" (its length on the tracklist), "video", or "Release" (all its Tracks)


def length_fits(length: int | None, expected: int | None) -> bool | None:
    """Whether a file's length fits its Track's: within 5% or 10 seconds, whichever is more. None when
    either isn't known."""
    if not length or not expected:
        return None
    return abs(length - expected) <= max(10, expected * 0.05)


def format_length(seconds: int | None) -> str:
    if seconds is None:
        return "?"
    hours, rest = divmod(round(seconds), 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


def expected_track_length(
    release: Release | None, index: int | None, video_duration: int | None
) -> ExpectedLength | None:
    """The Track's length on its Release's tracklist, or else the video's."""
    if release is not None and index is not None and (duration := release.tracks[index].duration):
        return ExpectedLength(duration, "Track")
    if video_duration:
        return ExpectedLength(video_duration, "video")
    return None


def track_candidates(
    found: list[FoundFile], min_mp3_bitrate: int, expected: ExpectedLength | None = None
) -> list[OfferedCandidate]:
    """Lossless first, then MP3s at the minimum bitrate or above, each kept in Sockseek's order but
    with those whose length doesn't fit the Track's last, flagged.

    Lower-bitrate MP3s are offered, flagged, only when nothing else exists. Other lossy formats never are.
    """
    rated: list[tuple[int, OfferedCandidate, Quality]] = []
    for f in found:
        candidate = _file_candidate(f)
        if expected is not None and length_fits(f.length, expected.seconds) is False:
            flag = f"{format_length(f.length)}, but the {expected.of} is {format_length(expected.seconds)}"
            candidate = _flagged(replace(candidate, lengths_off=True), flag)
        rated.append((_DOUBTFUL if candidate.lengths_off else _SURE, candidate, quality(f.extension, f.bitrate, min_mp3_bitrate)))
    return _by_format(rated)


def release_candidates(
    folders: list[FoundFolder], release: Release, track_index: int | None, min_mp3_bitrate: int
) -> list[OfferedCandidate]:
    """Folders of any version of the Release, as long as they have the Source Item's Track (any Track,
    for a full-Release video). Folders missing some of the Release's Tracks are offered, flagged, only
    when no complete one exists; within that, the format rules order them as for a Track.

    Files whose names give nothing away are taken in tracklist order, so such a folder is offered only
    if every length that's known fits; folders whose files are named for their Tracks are offered
    anyway, flagged and last, since the mismatch may be another version the user wants."""
    complete: list[tuple[int, OfferedCandidate, Quality]] = []
    incomplete: list[tuple[int, OfferedCandidate, Quality]] = []
    for folder in folders:
        audio = [f for f in folder.files if is_audio(f.extension)]
        if not audio:
            continue
        match = match_files(release, [file_name(f.filename) for f in audio])
        tracks = {t for t in match.tracks if t is not None}
        if track_index is not None and track_index not in tracks:
            continue
        fits = [
            fit for f, t in zip(audio, match.tracks, strict=True)
            if t is not None and (fit := length_fits(f.length, release.tracks[t].duration)) is not None
        ]
        off = fits.count(False)
        if match.by_order and off:
            continue  # only their order ties these files to the Release, and their lengths say otherwise
        candidate = _folder_candidate(folder, audio, match.tracks)
        doubt = _SURE
        if off:
            candidate, doubt = _flagged(replace(candidate, lengths_off=True), f"lengths don't fit: {off} of {len(fits)}"), _DOUBTFUL
        elif match.by_order and not fits:
            candidate, doubt = _flagged(candidate, "matched by order only"), _UNCHECKED
        rated = (doubt, candidate, min(quality(f.extension, f.bitrate, min_mp3_bitrate) for f in audio))
        if len(tracks) >= len(release.tracks):
            complete.append(rated)
        else:
            flag = f"incomplete: {len(tracks)} of {len(release.tracks)} Tracks"
            incomplete.append((rated[0], _flagged(candidate, flag), rated[2]))
    return _by_format(complete) or _by_format(incomplete)


# How much a Candidate's lengths leave in doubt, which orders Candidates of the same format.
_SURE, _UNCHECKED, _DOUBTFUL = 0, 1, 2


def _by_format(rated: list[tuple[int, OfferedCandidate, Quality]]) -> list[OfferedCandidate]:
    in_order = sorted(rated, key=lambda r: r[0])  # stable, so Sockseek's order otherwise
    offered = [c for wanted in (Quality.LOSSLESS, Quality.GOOD) for _, c, q in in_order if q == wanted]
    if offered:
        return offered
    return [_flagged(c, "low bitrate" if c.bitrate else "unknown bitrate") for _, c, q in in_order if q == Quality.LOW]


def _flagged(candidate: OfferedCandidate, flag: str) -> OfferedCandidate:
    return replace(candidate, flag=f"{candidate.flag}; {flag}" if candidate.flag else flag)


def _offered_file(f: FoundFile, track_index: int | None = None) -> OfferedFile:
    return OfferedFile(f.filename, f.size, f.bitrate, f.length, track_index)


def _file_candidate(f: FoundFile) -> OfferedCandidate:
    return OfferedCandidate(
        username=f.username, filename=f.filename, size=f.size, bitrate=f.bitrate, length=f.length,
        upload_speed=f.upload_speed, has_free_slot=f.has_free_slot, files=(_offered_file(f),),
    )


def _folder_candidate(folder: FoundFolder, audio: list[FoundFile], tracks: list[int | None]) -> OfferedCandidate:
    bitrates = [f.bitrate for f in audio]
    lengths = [f.length for f in audio]
    track_of = {f.filename: t for f, t in zip(audio, tracks, strict=True)}
    return OfferedCandidate(
        username=folder.username,
        filename=audio[0].filename,
        size=sum(f.size for f in folder.files),
        bitrate=None if None in bitrates else min(b for b in bitrates if b is not None),
        length=None if None in lengths else sum(n for n in lengths if n is not None),
        upload_speed=folder.upload_speed,
        has_free_slot=folder.has_free_slot,
        folder=folder.folder,
        file_count=len(audio),
        files=tuple(_offered_file(f, track_of.get(f.filename)) for f in folder.files),
    )
