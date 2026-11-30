"""`mmm snapshot`, `mmm sync`, `mmm review` and `mmm schedule`."""

import argparse
import sys
from pathlib import Path

from .app import App, build_app
from . import schedule
from .config import ConfigError
from .music import MusicError
from .schedule import ScheduleError
from .pipeline import AlreadyRunning, SnapshotReport, run_sync, take_snapshot
from .soulseek import SoulseekNotConfigured
from .titles import TitleReaderNotConfigured


def main(argv: list[str] | None = None, app: App | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mmm", description="Mega Music Manager")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("snapshot", help="Record new Source Items from every Source. Never searches or downloads.")
    commands.add_parser("sync", help="Take a Snapshot, then search Soulseek and produce Proposals.")
    review = commands.add_parser("review", help="Serve the Review page, and download what you approve there.")
    review.add_argument("--port", type=int, help="Port to listen on (default: review.port in config.toml)")
    schedule_parser = commands.add_parser(
        "schedule", help="Take a Snapshot every day in the background (a launchd job), at snapshot.time in config.toml."
    )
    schedule_parser.add_argument("--remove", action="store_true", help="Stop taking the daily Snapshot.")
    args = parser.parse_args(argv)

    try:
        app = app or build_app(Path.cwd())
        if args.command == "snapshot":
            print(_describe_snapshot(take_snapshot(app)))
        elif args.command == "sync":
            report = run_sync(app)
            print(_describe_snapshot(report.snapshot))
            print(
                f"Sync: {report.proposed} proposed, {report.not_found} not found"
                + (f", {report.owned} already Owned" if report.owned else "")
                + (f", {report.possibly_owned} Possibly Owned (settle them in Review)" if report.possibly_owned else "")
                + (f", {report.back_from_snooze} back from Snooze" if report.back_from_snooze else "")
                + (f", {report.failed} couldn't be identified or searched for (retried next Sync)" if report.failed else "")
                + (f", {report.unread} left for Gemini to read at a later Sync" if report.unread else "")
            )
        elif args.command == "review":
            import uvicorn

            from .downloads import DownloadWorker
            from .review import create_review_app

            port = args.port or app.settings.review_port
            print(f"Review page: http://{app.settings.review_host}:{port}")
            web = create_review_app(app, DownloadWorker(app))
            uvicorn.run(web, host=app.settings.review_host, port=port, log_level="warning")
        elif args.command == "schedule":
            _schedule(app, remove=args.remove)
    except (ConfigError, AlreadyRunning, SoulseekNotConfigured, TitleReaderNotConfigured, MusicError, ScheduleError) as e:
        print(f"mmm: {e}", file=sys.stderr)
        return 2
    return 0


def _schedule(app: App, remove: bool) -> None:
    if remove:
        print("The daily Snapshot is stopped." if schedule.remove() else "There was no daily Snapshot to stop.")
        return
    settings = app.settings
    log = settings.data_dir / "snapshot.log"
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    plist = schedule.install(schedule.snapshot_job(settings.data_dir.parent, log, settings.snapshot_time))
    print(f"A Snapshot now runs every day at {settings.snapshot_time:%H:%M} ({plist}). Its output goes to {log}.")


def _describe_snapshot(report: SnapshotReport) -> str:
    text = f"Snapshot: {report.new_source_items} new Source Item(s) from {report.playlists} playlist(s)"
    if report.taken_down:
        text += f"; {report.taken_down} taken down from YouTube (kept in their Mirrored Playlists)"
    if report.lost:
        text += f"; {report.lost} Lost (taken down before they were recorded: identify them in Review)"
    if report.unreadable_source_items:
        text += f"; {report.unreadable_source_items} video(s) couldn't be read and will be retried"
    if report.unreadable_playlists:
        text += f"; {report.unreadable_playlists} playlist(s) couldn't be read"
    return text
