"""Settings come from config.toml (personal, git-ignored) and secrets from .env."""

import os
import tomllib
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from typing import Any

from dotenv import dotenv_values


class ConfigError(Exception):
    pass


# Music's default media folder on macOS. Music can't report it to scripts, so it lives in config.
DEFAULT_MUSIC_MEDIA_FOLDER = Path.home() / "Music" / "Music" / "Media.localized"


@dataclass(frozen=True)
class YouTubePlaylist:
    url: str
    # Private playlists are read with browser cookies; public and unlisted ones never are,
    # because an account used with yt-dlp risks a ban.
    private: bool = False


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    playlists: list[YouTubePlaylist] = field(default_factory=list)
    cookies_from_browser: str | None = None
    sockseek_path: str = "sockseek"
    gemini_api_key: str | None = None
    discogs_token: str | None = None
    soulseek_username: str = ""
    soulseek_password: str = ""
    searches_per_window: int = 30
    window_seconds: int = 220
    min_mp3_bitrate: int = 256
    # A Track from a Release of this many Tracks or fewer is proposed as the whole Release (Expansion).
    max_release_tracks: int = 30
    music_media_folder: Path = DEFAULT_MUSIC_MEDIA_FOLDER
    review_host: str = "127.0.0.1"
    review_port: int = 8765
    # When the daily Snapshot runs, once `mmm schedule` has installed it.
    snapshot_time: time = time(12, 0)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "state.db"

    @property
    def staging_dir(self) -> Path:
        """Where downloads wait until Music has its own copy."""
        return self.data_dir / "staging"


def load_settings(project_dir: Path) -> Settings:
    config_path = project_dir / "config.toml"
    if not config_path.exists():
        raise ConfigError(f"{config_path} not found. Copy config.example.toml to config.toml and fill it in.")
    try:
        raw = tomllib.loads(config_path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{config_path} is not valid TOML: {e}") from e

    secrets = {k: v for k, v in dotenv_values(project_dir / ".env").items() if v is not None}
    secrets.update({k: v for k, v in os.environ.items() if k.startswith(("SOULSEEK_", "GEMINI_", "DISCOGS_"))})

    youtube: dict[str, Any] = raw.get("youtube", {})
    soulseek: dict[str, Any] = raw.get("soulseek", {})
    fmt: dict[str, Any] = raw.get("format", {})
    expansion: dict[str, Any] = raw.get("expansion", {})
    music: dict[str, Any] = raw.get("music", {})
    review: dict[str, Any] = raw.get("review", {})
    snapshot: dict[str, Any] = raw.get("snapshot", {})
    try:
        snapshot_time = time.fromisoformat(str(snapshot.get("time", "12:00")))
    except ValueError as e:
        raise ConfigError(f'snapshot.time must be a time of day like "12:00"; got {snapshot.get("time")!r}') from e

    playlists = [_playlist(entry) for entry in youtube.get("playlists", [])]
    cookies_from_browser = youtube.get("cookies_from_browser") or None
    if any(p.private for p in playlists) and not cookies_from_browser:
        raise ConfigError("A playlist is marked private, so youtube.cookies_from_browser must name a browser")

    return Settings(
        data_dir=project_dir / "data",
        playlists=playlists,
        cookies_from_browser=cookies_from_browser,
        sockseek_path=soulseek.get("sockseek_path", "sockseek"),
        gemini_api_key=secrets.get("GEMINI_API_KEY") or None,
        discogs_token=secrets.get("DISCOGS_TOKEN") or None,
        soulseek_username=secrets.get("SOULSEEK_USERNAME", ""),
        soulseek_password=secrets.get("SOULSEEK_PASSWORD", ""),
        searches_per_window=int(soulseek.get("searches_per_window", 30)),
        window_seconds=int(soulseek.get("window_seconds", 220)),
        min_mp3_bitrate=int(fmt.get("min_mp3_bitrate", 256)),
        max_release_tracks=int(expansion.get("max_release_tracks", 30)),
        music_media_folder=Path(music.get("media_folder") or DEFAULT_MUSIC_MEDIA_FOLDER).expanduser(),
        review_host=review.get("host", "127.0.0.1"),
        review_port=int(review.get("port", 8765)),
        snapshot_time=snapshot_time,
    )


def _playlist(entry: object) -> YouTubePlaylist:
    if isinstance(entry, str):
        return YouTubePlaylist(entry)
    if isinstance(entry, dict) and isinstance(entry.get("url"), str):  # pyright: ignore[reportUnknownMemberType]
        return YouTubePlaylist(entry["url"], private=bool(entry.get("private", False)))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    raise ConfigError(f"youtube.playlists entries must be a URL or {{ url = ..., private = true }}; got {entry!r}")
