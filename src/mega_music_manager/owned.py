"""Owned matching: whether the Library already has a Source Item's Track, whatever Release it's on.

Artist and title are compared once normalised, keeping the mix or version as part of the Track's
identity: a different mix or edit is a different Track. Duration breaks ties. A confident match means
Owned; a near one means Possibly Owned, for the user to settle.
"""

import re
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

from .identify import Identification
from .music import LibraryTrack


@dataclass(frozen=True)
class WantedTrack:
    artist: str
    title: str  # with its mix, as the record names it
    duration: float | None = None  # seconds, when known


@dataclass(frozen=True)
class LibraryMatch:
    track: LibraryTrack
    sure: bool  # False for a near match, which the user settles


def wanted_tracks(identification: Identification, video_duration: float | None) -> list[WantedTrack]:
    """The Tracks a Source Item stands for: its own Track, or every Track of a full-Release video."""
    release = identification.release
    if identification.full_release:
        if release is None:
            return []  # no tracklist to look for
        return [WantedTrack(release.track_artist(i), t.title, t.duration) for i, t in enumerate(release.tracks)]
    if release is None:
        return [WantedTrack(identification.artist, identification.title, video_duration)]
    if identification.track_index is None:
        return []  # which Track on the Release isn't known until the user picks it
    track = release.tracks[identification.track_index]
    return [WantedTrack(identification.artist, identification.title, track.duration or video_duration)]


@dataclass(frozen=True)
class _TrackName:
    """A Track's artist and title as compared: normalised, with the mix apart."""

    artist: str
    title: str  # without its mix
    mix: frozenset[str]  # the words naming the mix, if any


class Library:
    """The Library's Tracks, read in bulk once and indexed for matching."""

    def __init__(self, tracks: Sequence[LibraryTrack]) -> None:
        self._tracks = [(track, _track_name(track.artist, track.name)) for track in tracks]
        self._by_title: dict[str, list[tuple[LibraryTrack, _TrackName]]] = {}
        for track, name in self._tracks:
            self._by_title.setdefault(name.title, []).append((track, name))

    def ownership(self, wanted: list[WantedTrack], different_from: Collection[str]) -> list[LibraryMatch] | None:
        """A match for every wanted Track, in order; None when the Library lacks any of them.

        `different_from` are persistent IDs of Library Tracks the user said aren't the wanted Track.
        """
        matches: list[LibraryMatch] = []
        for track in wanted:
            match = self.find(track, different_from)
            if match is None:
                return None
            matches.append(match)
        return matches or None

    def find(self, wanted: WantedTrack, different_from: Collection[str]) -> LibraryMatch | None:
        """The Library Track that is the wanted one (sure), or may be (near), closest in duration."""
        want = _track_name(wanted.artist, wanted.title)
        if not want.title:
            return None
        matches: list[LibraryMatch] = []
        for track, have in self._by_title.get(want.title, []):
            if track.persistent_id in different_from or not _same_artist(want.artist, have.artist):
                continue
            if want.mix and have.mix and want.mix != have.mix:
                continue  # a different mix or edit is a different Track
            # Only one naming the mix, or a duration that's far off, could be another mix or edit.
            sure = want.mix == have.mix and _durations_agree(wanted.duration, track.duration)
            matches.append(LibraryMatch(track, sure))
        if not matches:
            matches = [LibraryMatch(track, sure=False) for track in self._spelled_differently(want, different_from)]
        return min(matches, key=lambda m: (not m.sure, _duration_gap(wanted.duration, m.track.duration)), default=None)

    def _spelled_differently(self, want: _TrackName, different_from: Collection[str]) -> list[LibraryTrack]:
        """The artist's Tracks whose title is spelled a little differently ('Can U Feel It')."""
        matcher = SequenceMatcher(b=want.title, autojunk=False)
        found: list[LibraryTrack] = []
        for track, have in self._tracks:
            if track.persistent_id in different_from or not _same_artist(want.artist, have.artist):
                continue
            if (want.mix and have.mix and want.mix != have.mix) or _numbers(want.title) != _numbers(have.title):
                continue  # 'Untitled A1' isn't 'Untitled A2'
            matcher.set_seq1(have.title)
            if matcher.real_quick_ratio() >= _SIMILAR and matcher.quick_ratio() >= _SIMILAR and matcher.ratio() >= _SIMILAR:
                found.append(track)
        return found


# --- Normalising ----------------------------------------------------------------

_BRACKETED = re.compile(r"[(\[]([^)\]]*)[)\]]")
# "Track - Extended Mix", as shops write it, says the mix too.
_DASHED_MIX = re.compile(
    r"\s+[-–]\s+([^-–]*\b(?:mix|edit|remix|version|dub|remaster(?:ed)?|instrumental|rework|live)\b[^-–]*)$",
    re.IGNORECASE,
)
_FEATURING = re.compile(r"(?:^|\s)(?:feat|ft|featuring)\b.*$", re.IGNORECASE)
# Words that don't tell recordings apart: a "Club Mix" is the "Club Version", a remaster the same recording.
_NOT_MIX_WORDS = frozenset({"mix", "version", "original", "remaster", "remastered", "digital"})
_YEAR = re.compile(r"^(?:19|20)\d\d$")
# How alike two titles by the same artist must be to be a near match.
_SIMILAR = 0.85


def _track_name(artist: str, title: str) -> _TrackName:
    mixes = [m.group(1) for m in _BRACKETED.finditer(title) if not _FEATURING.match(m.group(1).strip())]
    base = _BRACKETED.sub(" ", title)
    if dashed := _DASHED_MIX.search(base):
        mixes.append(dashed.group(1))
        base = base[: dashed.start()]
    base = _FEATURING.sub("", base)
    mix = {w for m in mixes for w in _words(m)}
    return _TrackName(
        artist=_norm(artist),
        title=_norm(base) or _norm(title) or title.strip(),  # a title of symbols only ('?') is itself
        mix=frozenset(w for w in mix if w not in _NOT_MIX_WORDS and not _YEAR.match(w)),
    )


def _words(text: str) -> list[str]:
    """Lowercase words without accents, in any script ('知己知彼' stays, 'Pascäal' is 'pascaal')."""
    folded = "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", " ", folded.replace("&", " and ")).split()


def _norm(text: str) -> str:
    return " ".join(_words(text))


def _numbers(title: str) -> set[str]:
    return {w for w in title.split() if any(c.isdigit() for c in w)}


def _same_artist(a: str, b: str) -> bool:
    """The same artist, or one credited inside the other ('Artist One' in 'Artist One feat. Someone')."""
    if not a or not b:
        return False
    a, b = f" {a} ", f" {b} "
    return a in b or b in a


def _durations_agree(a: float | None, b: float | None) -> bool:
    """Within 20 seconds or a tenth, so a vinyl rip's run-in doesn't count, but an edit does."""
    return a is None or b is None or abs(a - b) <= max(20.0, 0.1 * max(a, b))


def _duration_gap(a: float | None, b: float | None) -> float:
    return abs(a - b) if a is not None and b is not None else 0.0
