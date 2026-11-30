"""Wires the outside world (YouTube, Gemini, Discogs, Soulseek, Music, the clock) to the core. Tests swap in fakes."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import db
from .clock import Clock, SystemClock
from .config import Settings, load_settings
from .discogs import DiscogsApi, ReleaseLookup
from .music import Music, OsascriptMusic
from .soulseek import SockseekCli, Soulseek
from .titles import GeminiTitleReader, TitleReader
from .youtube import YouTubeReader, YtDlpYouTube


@dataclass
class App:
    settings: Settings
    youtube: YouTubeReader
    title_reader: TitleReader
    release_lookup: ReleaseLookup
    soulseek: Soulseek
    music: Music
    clock: Clock

    def connect(self) -> sqlite3.Connection:
        return db.connect(self.settings.db_path)


def build_app(project_dir: Path) -> App:
    settings = load_settings(project_dir)
    return App(
        settings=settings,
        youtube=YtDlpYouTube(settings.cookies_from_browser),
        title_reader=GeminiTitleReader(settings.gemini_api_key),
        release_lookup=DiscogsApi(settings.discogs_token),
        soulseek=SockseekCli(
            sockseek_path=settings.sockseek_path,
            username=settings.soulseek_username,
            password=settings.soulseek_password,
            data_dir=settings.data_dir,
        ),
        music=OsascriptMusic(),
        clock=SystemClock(),
    )
