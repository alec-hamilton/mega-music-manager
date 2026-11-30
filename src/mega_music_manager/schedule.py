"""The daily Snapshot: a launchd job in the user's LaunchAgents. A thin adapter over launchctl."""

import os
import plistlib
import subprocess
import sys
from datetime import time
from pathlib import Path
from typing import Any

LABEL = "local.mega-music-manager.snapshot"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


class ScheduleError(Exception):
    pass


def snapshot_job(project_dir: Path, log: Path, at: time) -> dict[str, Any]:
    """`mmm snapshot` in the project folder every day at `at`. launchd runs it on waking if the Mac was
    asleep then."""
    mmm = Path(sys.executable).with_name("mmm")  # this virtualenv's own `mmm`
    if not mmm.exists():
        raise ScheduleError(f"Can't find the mmm command next to {sys.executable}; run this with `uv run mmm schedule`")
    return {
        "Label": LABEL,
        "ProgramArguments": [str(mmm), "snapshot"],
        "WorkingDirectory": str(project_dir),
        "StartCalendarInterval": {"Hour": at.hour, "Minute": at.minute},
        # yt-dlp may need tools from the PATH this was installed from, such as a JavaScript runtime.
        "EnvironmentVariables": {"PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")},
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
        "ProcessType": "Background",
    }


def install(job: dict[str, Any]) -> Path:
    """Install the job, replacing any earlier one, and load it. Returns its plist."""
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    _launchctl("bootout", f"{_domain()}/{LABEL}", check=False)  # an earlier version, if one is loaded
    PLIST.write_bytes(plistlib.dumps(job))
    _launchctl("bootstrap", _domain(), str(PLIST))
    return PLIST


def remove() -> bool:
    """Unload and delete the job. False if there wasn't one."""
    if not PLIST.exists():
        return False
    _launchctl("bootout", f"{_domain()}/{LABEL}", check=False)
    PLIST.unlink()
    return True


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args: str, check: bool = True) -> None:
    result = subprocess.run(["launchctl", *args], capture_output=True, text=True, check=False)
    if check and result.returncode != 0:
        raise ScheduleError(f"launchctl {' '.join(args)} failed: {(result.stderr or result.stdout).strip()}")
