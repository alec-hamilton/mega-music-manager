"""Identification: which Track and Release a Source Item is, from the title reader's guess matched to
a Discogs release or, when Discogs doesn't list it, an uploader's folder of it. Also the Expansion rule,
and telling which shared file is which Track."""

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

from .discogs import DiscogsError, ReleaseLookup, ReleaseNotFound, SearchCriteria, parse_link
from .releases import Release, ReleaseTrack, release_from_folder
from .soulseek import FoundFolder
from .titles import TitleGuess

# Discogs allows 25 requests a minute without a token, so each Identification looks at a few releases at most.
MAX_RELEASES_FETCHED = 4
SEARCH_RESULTS_CONSIDERED = 3

# How long a Track counts as, when its length isn't known, in telling whether a video is a whole Release.
ASSUMED_TRACK_SECONDS = 5 * 60


class Scope(StrEnum):
    """What a Proposal fetches: the Track alone, or its whole Release (Expansion)."""

    TRACK = "track"
    RELEASE = "release"


@dataclass(frozen=True)
class Identification:
    artist: str
    title: str  # the Track's title with its mix, or the Release's title for a full-Release video
    release: Release | None = None
    track_index: int | None = None  # the Source Item's Track on the Release's tracklist, when known
    full_release: bool = False  # the Source Item is the whole Release
    unsure: str | None = None  # why the Identification may be wrong, for Review


def proposal_scope(identification: Identification, max_release_tracks: int) -> Scope:
    """The Expansion rule: a Track from a Release of up to `max_release_tracks` Tracks, compilations
    included, is proposed as the whole Release, and so is a full-Release video."""
    release = identification.release
    if release is None:
        return Scope.TRACK
    if identification.full_release or len(release.tracks) <= max_release_tracks:
        return Scope.RELEASE
    return Scope.TRACK


def long_enough_for_whole(release: Release, video_duration: int | None) -> bool:
    """Whether a video this long can be the whole Release, not just one Track of it: it runs at least
    nine tenths of the Release's length, a Track whose length isn't known counting as five minutes.
    Nearly every video in the user's playlists is one Track, and the title reader often takes a title Track
    ("Artist - Vacuum", from the Vacuum EP) for the whole Release, so it has to be this long to count."""
    if video_duration is None or len(release.tracks) < 2:
        return True
    return video_duration >= 0.9 * sum(t.duration or ASSUMED_TRACK_SECONDS for t in release.tracks)


def can_switch_scope(release: Release | None, full_release: bool) -> bool:
    """A Proposal can switch between Track and Release when there's a Release and the Source Item is
    one Track on it, not the whole of it."""
    return release is not None and not full_release


def identify(guess: TitleGuess, lookup: ReleaseLookup, video_duration: int | None) -> Identification:
    """Match the guess to a Discogs release whose tracklist has the Track (or that is the Release, for a
    full-Release video long enough to be it). Raises DiscogsError if Discogs can't be asked."""
    fetched: dict[int, Release] = {}

    def fetch(release_id: int) -> Release | None:
        if release_id not in fetched:
            try:
                fetched[release_id] = lookup.release(release_id)
            except ReleaseNotFound:
                return None
        return fetched[release_id]

    doubt = _confidence_doubt(guess)
    for search in _searches(guess):
        for release_id in lookup.search(search.criteria)[:SEARCH_RESULTS_CONSIDERED]:
            if release_id not in fetched and len(fetched) >= MAX_RELEASES_FETCHED:
                break
            release = fetch(release_id)
            if release is None or (match := _match(release, guess, doubt, video_duration)) is None:
                continue
            if search.checks_artist and not _same_artist(guess.artist, match.artist, release.artist):
                continue
            if not search.by_catalogue_number and release.master_id:
                # Any version will do, so take the main (usually original) one if it has the Track too.
                # A catalogue number the video gave pins down the version, though.
                try:
                    main = fetch(lookup.main_release(release.master_id))
                except ReleaseNotFound:
                    main = None
                match = (_match(main, guess, doubt, video_duration) if main else None) or match
            return match
    doubts = [d for d in (_confidence_doubt(guess), "not found on Discogs") if d]
    return Identification(guess.artist, _title_with_mix(guess), full_release=guess.full_release, unsure="; ".join(doubts))


def guessed_release_title(guess: TitleGuess) -> str | None:
    """The title of the Release the guess names: the video's own, for a full-Release video."""
    return guess.title if guess.full_release else guess.release_title


def identify_from_folders(guess: TitleGuess, folders: list[FoundFolder], video_duration: int | None) -> Identification | None:
    """When Discogs doesn't list the Release the guess names, an uploader's folder of it gives its
    tracklist (ADR 0004): of the folders holding the Source Item's Track (any folder, for a full-Release
    video as long as the folder's files), the one with the most audio files. Artist, title, label, year
    and catalogue number come from the guess. None when no folder will do."""
    release_title = guessed_release_title(guess)
    if not release_title:
        return None
    best: tuple[Release, int | None] | None = None
    for folder in folders:
        release = release_from_folder(folder, guess.artist, release_title, guess.label, guess.catalogue_number, guess.year)
        if release is None:
            continue
        whole = guess.full_release and long_enough_for_whole(release, video_duration)
        track_index = None if whole else _find_in_folder(release, guess)
        if not whole and track_index is None:
            continue
        if best is None or len(release.tracks) > len(best[0].tracks):
            best = release, track_index
    if best is None:
        return None
    release, track_index = best
    # The tracklist is the uploader's and may be off, but the Release is the one the video names, so
    # only the title reader's doubt counts.
    unsure = _confidence_doubt(guess)
    if track_index is None:
        return Identification(guess.artist, release.title, release, full_release=True, unsure=unsure)
    return Identification(guess.artist, _title_with_mix(guess), release, track_index, unsure=unsure)


def _find_in_folder(release: Release, guess: TitleGuess) -> int | None:
    """The guessed Track on a tracklist read from file names, which may carry more than the title
    ('Inhale the Mist - Original Mix'). A different mix is a different Track, so when the video names
    none, only the plain or original mix will do: a folder of remixes doesn't hold the Track."""
    wanted_mix = _mix_words(guess.title, guess.mix)

    def right_mix(track: ReleaseTrack) -> bool:
        return wanted_mix <= set(_words(track.title)) if wanted_mix else not _mix_words(track.title, None)

    index = find_track(release, guess.title, guess.mix)
    if index is not None and right_mix(release.tracks[index]):
        return index
    wanted = f" {_norm(guess.title)} "
    return next((i for i, t in enumerate(release.tracks) if wanted in f" {_norm(t.title)} " and right_mix(t)), None)


class CorrectionError(Exception):
    """A Discogs link the user pasted can't be used. The message says why."""


def identify_from_link(link: str, guess: TitleGuess, lookup: ReleaseLookup, video_duration: int | None) -> Identification:
    """The user's correction, by a link to a Discogs release (or master, meaning its main release)."""
    target = parse_link(link)
    if target is None:
        raise CorrectionError(f"{link!r} isn't a link to a Discogs release")
    kind, number = target
    try:
        release = lookup.release(lookup.main_release(number) if kind == "master" else number)
    except ReleaseNotFound as e:
        raise CorrectionError(f"Discogs has no {kind} {number}") from e
    except DiscogsError as e:
        raise CorrectionError(f"Couldn't ask Discogs: {e}") from e
    return identify_as(release, guess, video_duration)


def identify_as(release: Release, guess: TitleGuess, video_duration: int | None) -> Identification:
    """The user's correction: the Source Item is on this Release. The guess still says which Track it is;
    when it can't, the user picks the Track from the tracklist (identify_track)."""
    if not guess.title:  # a Lost Source Item: taken down before anything said what it was
        unsure = "nothing says which Track it was: pick it there, or the whole Release"
        return Identification(release.artist, release.title, release, unsure=unsure)
    if match := _match(release, guess, None, video_duration):
        return match
    if guess.full_release and long_enough_for_whole(release, video_duration):
        return Identification(release.artist, release.title, release, full_release=True)
    doubt = f"couldn't find {_title_with_mix(guess)} on this Release's tracklist: pick the Track there"
    return Identification(guess.artist, _title_with_mix(guess), release, unsure=doubt)


def identify_whole_release(release: Release) -> Identification:
    """The user's correction: the Source Item is the whole Release (a full-Release video)."""
    return Identification(release.artist, release.title, release, full_release=True)


def identify_track(release: Release, track_index: int) -> Identification:
    """The user's correction: the Source Item is this Track on its Release."""
    if not 0 <= track_index < len(release.tracks):
        raise CorrectionError("That Track isn't on the Release's tracklist")
    return Identification(release.track_artist(track_index), release.tracks[track_index].title, release, track_index)


@dataclass(frozen=True)
class _Search:
    criteria: SearchCriteria
    by_catalogue_number: bool = False  # pins down the version
    # Catalogue numbers aren't unique across labels, and a free-text search matches anything, so a
    # match found by either must have the guessed artist too. (Discogs' own artist filter does that
    # for the others, though it can miss short names like "Jack J": the free-text search catches those.)
    checks_artist: bool = False


def _searches(guess: TitleGuess) -> list[_Search]:
    """Discogs searches to try in turn, most specific first."""
    searches: list[_Search] = []
    if guess.catalogue_number:
        catalogue = SearchCriteria(catalogue_number=guess.catalogue_number)
        searches.append(_Search(catalogue, by_catalogue_number=True, checks_artist=True))
    if guess.full_release:
        searches.append(_Search(SearchCriteria(artist=guess.artist, release_title=guess.title)))
    else:
        # A named mix is often only on a 12" or promo of its own, which a plain search ranks below the LP.
        if guess.mix:
            searches.append(_Search(SearchCriteria(artist=guess.artist, track=f"{guess.title} {guess.mix}")))
        # The Release the video names before any Release with the Track, which may be a compilation.
        if guess.release_title:
            searches.append(_Search(SearchCriteria(artist=guess.artist, release_title=guess.release_title)))
        searches.append(_Search(SearchCriteria(artist=guess.artist, track=guess.title)))
    searches.append(_Search(SearchCriteria(query=f"{guess.artist} {guess.title}"), checks_artist=True))
    return searches


def _match(release: Release, guess: TitleGuess, unsure: str | None, video_duration: int | None) -> Identification | None:
    """The Identification if this release is the guessed Release, or has the guessed Track on it. A
    video guessed to be the whole Release but too short for it is the Track named like it (its title
    Track), or else one Track the user picks."""
    if guess.full_release:
        if not _same_title(release.title, guess.title):
            return None
        if long_enough_for_whole(release, video_duration):
            return Identification(release.artist, release.title, release, full_release=True, unsure=unsure)
        if (title_track := find_track(release, guess.title, guess.mix)) is not None:
            title = release.tracks[title_track].title
            return Identification(release.track_artist(title_track), title, release, title_track, unsure=unsure)
        doubt = "the video is too short to be the whole Release: pick its Track there"
        return Identification(guess.artist, release.title, release, unsure="; ".join(d for d in (unsure, doubt) if d))
    track_index = find_track(release, guess.title, guess.mix)
    if track_index is None:
        return None
    title = release.tracks[track_index].title
    if not guess.mix and _mix_words(title, None):
        other_mixes = sum(1 for t in release.tracks if _base(t.title) == _base(title)) > 1
        if other_mixes:
            unsure = "; ".join(d for d in (unsure, "the video doesn't name the mix, and the Release has more than one") if d)
    return Identification(release.track_artist(track_index), title, release, track_index, unsure=unsure)


def _same_title(a: str, b: str) -> bool:
    """Release titles that agree once brackets go, or where one holds the other ("The Album" in "The Album LP")."""
    a, b = f" {_base(a)} ", f" {_base(b)} "
    return a in b or b in a


def _same_artist(guessed: str, *on_discogs: str) -> bool:
    guessed = f" {_norm(guessed)} "
    return any(f" {_norm(a)} " in guessed or guessed in f" {_norm(a)} " for a in on_discogs)


def _confidence_doubt(guess: TitleGuess) -> str | None:
    return None if guess.confidence == "high" else f"the video's title was hard to read ({guess.confidence} confidence)"


def _title_with_mix(guess: TitleGuess) -> str:
    if guess.mix and _norm(guess.mix) not in _norm(guess.title):
        return f"{guess.title} ({guess.mix})"
    return guess.title


# --- Telling Tracks apart -----------------------------------------------------

_BRACKETED = re.compile(r"\s*[(\[][^)\]]*[)\]]")
# Words that name a mix generically; "Club Mix" and "Club Version" are the same mix.
_GENERIC_MIX_WORDS = frozenset({"mix", "version", "original"})


def _words(text: str) -> list[str]:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", ascii_text.replace("&", " and ")).split()


def _norm(text: str) -> str:
    return " ".join(_words(text))


def _base(title: str) -> str:
    """A title without its bracketed parts, such as the mix: 'Track (Club Mix)' -> 'track'."""
    return _norm(_BRACKETED.sub("", title)) or _norm(title)


def _mix_words(title: str, mix: str | None) -> set[str]:
    bracketed = " ".join(m.group(0) for m in _BRACKETED.finditer(title))
    return set(_words(f"{bracketed} {mix or ''}")) - _GENERIC_MIX_WORDS


def find_track(release: Release, title: str, mix: str | None = None) -> int | None:
    """The index of the Track on the Release's tracklist. A different mix is a different Track."""
    full = _norm(f"{title} {mix}" if mix else title)
    for i, track in enumerate(release.tracks):
        if _norm(track.title) == full:
            return i
    same_title = [i for i, t in enumerate(release.tracks) if _base(t.title) == _base(title)]
    wanted_mix = _mix_words(title, mix)
    if wanted_mix:
        return next((i for i in same_title if wanted_mix <= set(_words(release.tracks[i].title))), None)
    # No mix named: the plain or original mix if there is one.
    plain = [i for i in same_title if not _mix_words(release.tracks[i].title, None)]
    return (plain or same_title or [None])[0]


@dataclass(frozen=True)
class FileMatch:
    tracks: list[int | None]  # which Track on the Release each file is (None: can't tell)
    by_order: bool = False  # the file names gave nothing away, so the files were taken in order


def match_files(release: Release, file_names: list[str]) -> FileMatch:
    """Which Track on the Release each shared file is, by the titles in the file names.

    When file names give nothing away but there's one file per Track, they're taken in order.
    """
    titles = [(i, _norm(t.title)) for i, t in enumerate(release.tracks)]
    titles.sort(key=lambda it: -len(it[1]))  # 'Track Club Mix' before 'Track'
    matched: list[int | None] = []
    for name in file_names:
        stem = f" {_norm(name.rsplit('.', 1)[0])} "
        matched.append(next((i for i, title in titles if title and f" {title} " in stem), None))
    if not any(m is not None for m in matched) and len(file_names) == len(release.tracks):
        order = sorted(range(len(file_names)), key=lambda i: file_names[i].lower())
        for track_index, file_index in enumerate(order):
            matched[file_index] = track_index
        return FileMatch(matched, by_order=True)
    return FileMatch(matched)
