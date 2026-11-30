"""The Release lookup: searching Discogs and reading its releases. A thin adapter over the Discogs API.

Discogs allows 25 requests a minute without a token and about 60 with one.
"""

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

from .releases import Release, ReleaseTrack

API = "https://api.discogs.com"
# Discogs asks every client to name itself.
USER_AGENT = "MegaMusicManager/0.1"


@dataclass(frozen=True)
class SearchCriteria:
    """What to search Discogs for. Only the fields given are used."""

    query: str | None = None
    artist: str | None = None
    track: str | None = None
    release_title: str | None = None
    catalogue_number: str | None = None


class ReleaseLookup(Protocol):
    def search(self, criteria: SearchCriteria) -> list[int]:
        """IDs of matching releases, best first."""
        ...

    def release(self, release_id: int) -> Release:
        """Raises ReleaseNotFound if Discogs has no such release."""
        ...

    def main_release(self, master_id: int) -> int:
        """The main (usually original) release of a master. Raises ReleaseNotFound."""
        ...

    def cover_art(self, url: str) -> bytes: ...


class DiscogsError(Exception):
    pass


class ReleaseNotFound(DiscogsError):
    pass


_LINK = re.compile(r"discogs\.com/(?:[^/?#]+/)*(release|master)s?/(\d+)", re.IGNORECASE)
_SHORTHAND = re.compile(r"^\[?([rm])(\d+)\]?$", re.IGNORECASE)


def parse_link(text: str) -> tuple[str, int] | None:
    """('release', id) or ('master', id) from a Discogs page link or [r123] / [m123] shorthand."""
    text = text.strip()
    if match := _LINK.search(text):
        return match.group(1).lower(), int(match.group(2))
    if match := _SHORTHAND.match(text):
        return ("release" if match.group(1).lower() == "r" else "master"), int(match.group(2))
    return None


class DiscogsApi:
    def __init__(self, token: str | None = None, timeout: int = 30) -> None:
        self._token = token
        self._timeout = timeout

    def search(self, criteria: SearchCriteria) -> list[int]:
        params = {
            "type": "release",
            "per_page": "5",
            "q": criteria.query,
            "artist": criteria.artist,
            "track": criteria.track,
            "release_title": criteria.release_title,
            "catno": criteria.catalogue_number,
        }
        data = self._get("/database/search", {k: v for k, v in params.items() if v})
        return [int(r["id"]) for r in data.get("results") or [] if r.get("type") == "release" and r.get("id")]

    def release(self, release_id: int) -> Release:
        return _release(self._get(f"/releases/{release_id}"))

    def main_release(self, master_id: int) -> int:
        return int(self._get(f"/masters/{master_id}")["main_release"])

    def cover_art(self, url: str) -> bytes:
        return self._fetch(url, accept="image/*")

    def _get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        return json.loads(self._fetch(url, accept="application/json"))

    def _fetch(self, url: str, accept: str) -> bytes:
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        if self._token and url.startswith(API):
            headers["Authorization"] = f"Discogs token={self._token}"
        for attempt in range(4):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=self._timeout) as response:
                    body: bytes = response.read()
                    if response.headers.get("X-Discogs-Ratelimit-Remaining") == "0":
                        time.sleep(60)  # the limit is over a moving minute: let it pass before the next request
                    return body
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise ReleaseNotFound(f"Discogs has nothing at {url}") from e
                if e.code == 429 and attempt < 3:
                    time.sleep(60)
                    continue
                raise DiscogsError(f"Discogs answered {e.code} for {url}") from e
            except (urllib.error.URLError, TimeoutError) as e:
                raise DiscogsError(f"couldn't reach Discogs: {e}") from e
        raise DiscogsError(f"Discogs kept refusing {url} (rate limit)")


# --- Reading Discogs' JSON ----------------------------------------------------

_NUMBERED_NAME = re.compile(r"\s+\(\d+\)$")  # Discogs tells apart same-named artists and labels: "Name (2)"


def _name(name: str) -> str:
    return _NUMBERED_NAME.sub("", name.strip()).rstrip("*")


def _artists(artists: list[dict[str, Any]] | None) -> str | None:
    if not artists:
        return None
    text = ""
    for i, artist in enumerate(artists):
        text += _name(artist.get("anv") or artist.get("name") or "")
        join = (artist.get("join") or "").strip()
        if i < len(artists) - 1:
            text += f" {join} " if join and join != "," else ", "
    return text.strip() or None


def _duration(text: str | None) -> int | None:
    if not text:
        return None
    try:
        seconds = 0
        for part in text.split(":"):
            seconds = seconds * 60 + int(part)
        return seconds
    except ValueError:
        return None


def _tracks(entries: list[dict[str, Any]], release_artist: str) -> list[ReleaseTrack]:
    tracks: list[ReleaseTrack] = []
    for entry in entries:
        kind = entry.get("type_", "track")
        if kind == "index":  # a track made of sub-tracks: they're the Tracks
            tracks.extend(_tracks(entry.get("sub_tracks") or [], release_artist))
        elif kind == "track":
            artist = _artists(entry.get("artists"))
            tracks.append(
                ReleaseTrack(
                    position=entry.get("position") or "",
                    title=entry.get("title") or "",
                    artist=artist if artist and artist != release_artist else None,
                    duration=_duration(entry.get("duration")),
                )
            )
    return tracks


def _release(data: dict[str, Any]) -> Release:
    artist = _artists(data.get("artists")) or "Various"
    labels: list[dict[str, Any]] = data.get("labels") or []
    label = labels[0] if labels else {}
    catalogue_number = (label.get("catno") or "").strip()
    images: list[dict[str, Any]] = data.get("images") or []
    cover = next((i for i in images if i.get("type") == "primary"), images[0] if images else None)
    return Release(
        id=int(data["id"]),
        artist=artist,
        title=data.get("title") or "",
        tracks=_tracks(data.get("tracklist") or [], artist),
        label=_name(label["name"]) if label.get("name") else None,
        catalogue_number=catalogue_number if catalogue_number.lower() not in ("", "none") else None,
        year=int(data["year"]) if data.get("year") else None,
        cover_url=cover.get("uri") if cover else None,
        url=data.get("uri") or f"https://www.discogs.com/release/{data['id']}",
        master_id=int(data["master_id"]) if data.get("master_id") else None,
    )
