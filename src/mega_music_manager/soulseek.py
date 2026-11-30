"""Searching and downloading on Soulseek: a thin adapter over the Sockseek CLI (ADR 0002)."""

import fcntl
import json
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


def file_name(shared_path: str) -> str:
    """The file's name from a shared path, which Soulseek usually writes with backslashes."""
    return shared_path.replace("\\", "/").rsplit("/", 1)[-1]


def file_extension(shared_path: str) -> str:
    name = file_name(shared_path)
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def soulseek_link(username: str, shared_path: str) -> str:
    """The exact `slsk://` path of one shared file. A folder's ends in '/', which Sockseek downloads whole."""
    return f"slsk://{username}/" + shared_path.replace("\\", "/")


def folder_of(shared_path: str) -> str:
    """The shared folder a file is in, written the way Soulseek wrote the file's path."""
    return shared_path.rsplit("\\" if "\\" in shared_path else "/", 1)[0]


# Called as a download goes: bytes received so far, and the total if Sockseek knows it.
ProgressCallback = Callable[[int, int | None], None]


@dataclass(frozen=True)
class FoundFile:
    """One file a Soulseek user shares that matched a search."""

    username: str
    filename: str  # full shared path
    size: int
    bitrate: int | None
    length: int | None
    upload_speed: float  # MB/s
    has_free_slot: bool

    @property
    def extension(self) -> str:
        return file_extension(self.filename)


@dataclass(frozen=True)
class FoundFolder:
    """One folder a Soulseek user shares that matched an album search: every file in it."""

    username: str
    folder: str  # full shared path
    files: list[FoundFile]
    upload_speed: float  # MB/s
    has_free_slot: bool


class Soulseek(Protocol):
    def search_track(self, artist: str, title: str) -> list[FoundFile]:
        """Matching files, best first."""
        ...

    def search_release(self, artist: str | None, release_title: str) -> list[FoundFolder]:
        """Matching folders, best first. Without an artist, searches by the Release's title alone."""
        ...

    def download(self, username: str, filename: str, dest_dir: Path, on_progress: ProgressCallback) -> list[Path]:
        """Download one shared file by its exact path into `dest_dir`; returns the files written.

        Raises SoulseekError if the uploader fails or stalls.
        """
        ...

    def download_folder(self, username: str, folder: str, dest_dir: Path, on_progress: ProgressCallback) -> list[Path]:
        """Download every file in one shared folder into `dest_dir`; returns the files written.

        Raises SoulseekError if the uploader fails or stalls, or any file doesn't arrive.
        """
        ...


class SoulseekError(Exception):
    pass


class SoulseekNotConfigured(SoulseekError):
    pass


class SockseekCli:
    """Runs one Sockseek process per search or download, on Sockseek's own account."""

    def __init__(
        self,
        sockseek_path: str,
        username: str,
        password: str,
        data_dir: Path,
        timeout: int = 180,
        stall_timeout: int = 300,
    ) -> None:
        self._sockseek_path = sockseek_path
        self._username = username
        self._password = password
        self._config_path = data_dir / "sockseek.conf"
        self._lock_path = data_dir / "sockseek.lock"
        self._timeout = timeout
        self._stall_timeout = stall_timeout

    def search_track(self, artist: str, title: str) -> list[FoundFile]:
        query = f"artist={_clean(artist)}, title={_clean(title)}" if artist else f"title={_clean(title)}"
        return [_found_file(r["User"], r["File"]) for r in self._search(query, "--song")]

    def search_release(self, artist: str | None, release_title: str) -> list[FoundFolder]:
        query = f"artist={_clean(artist)}, album={_clean(release_title)}" if artist else f"album={_clean(release_title)}"
        return [_found_folder(r) for r in self._search(query, "--album") if r.get("Files")]

    def _search(self, query: str, mode: str) -> list[dict[str, Any]]:
        args = [*self._command(query), mode, "--print", "json-all", "--no-progress"]
        with self._one_login_at_a_time():
            try:
                result = subprocess.run(args, capture_output=True, text=True, timeout=self._timeout, check=False)
            except FileNotFoundError as e:
                raise self._not_found() from e
            except subprocess.TimeoutExpired as e:
                raise SoulseekError(f"Sockseek search timed out after {self._timeout}s") from e
        # Sockseek exits 1 when a search finds nothing, but still prints its (empty) results.
        results = _json_results(result.stdout)
        if results is None:
            raise SoulseekError(f"Sockseek exited with {result.returncode}: {(result.stderr or result.stdout)[-500:]}")
        return results

    def download(self, username: str, filename: str, dest_dir: Path, on_progress: ProgressCallback) -> list[Path]:
        return self._download(username, soulseek_link(username, filename), dest_dir, on_progress)

    def download_folder(self, username: str, folder: str, dest_dir: Path, on_progress: ProgressCallback) -> list[Path]:
        link = soulseek_link(username, folder).rstrip("/") + "/"
        return self._download(username, link, dest_dir, on_progress)

    def _download(self, username: str, link: str, dest_dir: Path, on_progress: ProgressCallback) -> list[Path]:
        args = [
            *self._command(link),
            "--output-dir", str(dest_dir),
            "--progress-json",
            "--no-skip-existing",
            # Retrying the same uploader at length only delays falling back to the next Candidate.
            "--max-retries", "2",
        ]
        downloaded: list[Path] = []
        failure: str | None = None
        output_tail: deque[str] = deque(maxlen=10)
        received_by_file: dict[str, int] = {}  # a folder's files download side by side, each with its own job
        with self._one_login_at_a_time():
            try:
                process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            except FileNotFoundError as e:
                raise self._not_found() from e
            watchdog = _StallWatchdog(process, self._stall_timeout)
            try:
                assert process.stdout is not None
                for line in process.stdout:
                    watchdog.saw_output()
                    event = _json_event(line)
                    if event is None:
                        output_tail.append(line.strip())
                        continue
                    data: dict[str, Any] = event.get("data") or {}
                    if event.get("type") == "download_progress":
                        received_by_file[str(data.get("jobId"))] = int(data.get("bytesTransferred") or 0)
                        total = int(data.get("totalBytes") or 0) if len(received_by_file) == 1 else 0
                        on_progress(sum(received_by_file.values()), total or None)
                    elif event.get("type") == "track_state" and data.get("lifecycleState") == "Terminal":
                        if data.get("terminalOutcome") == "Succeeded" and data.get("downloadPath"):
                            downloaded.append(Path(data["downloadPath"]))
                        else:
                            failure = data.get("failureReason") or data.get("terminalOutcome") or "failed"
                returncode = process.wait()
            finally:
                watchdog.stop()
                if process.poll() is None:
                    process.kill()
                    process.wait()
        if watchdog.fired:
            raise SoulseekError(f"stalled: no progress from {username} for {self._stall_timeout}s")
        if failure or returncode != 0 or not downloaded:
            detail = " ".join(line for line in output_tail if line)[-300:]
            raise SoulseekError(f"download from {username} failed ({failure or f'exit {returncode}'}): {detail}")
        return downloaded

    def _command(self, sockseek_input: str) -> list[str]:
        if not (self._username and self._password):
            raise SoulseekNotConfigured("SOULSEEK_USERNAME and SOULSEEK_PASSWORD must be set in .env")
        self._write_config()
        return [self._sockseek_path, sockseek_input, "--no-write-index", "--config", str(self._config_path)]

    def _not_found(self) -> SoulseekNotConfigured:
        return SoulseekNotConfigured(f"Sockseek not found at {self._sockseek_path!r}; set soulseek.sockseek_path")

    @contextmanager
    def _one_login_at_a_time(self) -> Iterator[None]:
        """Two logins on one Soulseek account kick each other off (ADR 0002), and a Sync's searches
        and the Review page's downloads run in different processes, so they take turns."""
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _write_config(self) -> None:
        # Credentials go in a private config file rather than on the command line, where `ps` would show them.
        self._config_path.parent.mkdir(parents=True, exist_ok=True)
        self._config_path.touch(mode=0o600, exist_ok=True)
        self._config_path.chmod(0o600)
        self._config_path.write_text(f"username = {self._username}\npassword = {self._password}\n")


def _clean(text: str) -> str:
    # Commas and '=' separate Sockseek's query properties; Soulseek search is word-based anyway.
    return " ".join(text.replace(",", " ").replace("=", " ").split())


class _StallWatchdog:
    """Kills a Sockseek download that prints nothing for `seconds`: the uploader has stalled."""

    def __init__(self, process: subprocess.Popen[str], seconds: int) -> None:
        self._process = process
        self._seconds = seconds
        self._last_output = time.monotonic()
        self._stopped = threading.Event()
        self.fired = False
        threading.Thread(target=self._watch, name="sockseek-watchdog", daemon=True).start()

    def saw_output(self) -> None:
        self._last_output = time.monotonic()

    def stop(self) -> None:
        self._stopped.set()

    def _watch(self) -> None:
        while not self._stopped.wait(1):
            if time.monotonic() - self._last_output > self._seconds:
                self.fired = True
                self._process.kill()
                return


def _json_event(line: str) -> dict[str, Any] | None:
    """One of Sockseek's `--progress-json` events, or None for an ordinary log line."""
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        parsed = json.loads(line)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _json_results(stdout: str) -> list[dict[str, Any]] | None:
    """The search results Sockseek printed, or None if it printed none (it failed)."""
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("["):
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, list):
                return parsed
    return None


def _found_file(user: dict[str, Any], file: dict[str, Any]) -> FoundFile:
    # Shape from Sockseek's JsonPrinter: [{"User": {...}, "File": {...}}, ...], best first.
    return FoundFile(
        username=user["Username"],
        filename=file["Filename"],
        size=int(file.get("Size", 0)),
        bitrate=file.get("Bitrate"),
        length=file.get("Length"),
        upload_speed=float(user.get("UploadSpeed", 0.0)),
        has_free_slot=bool(user.get("HasFreeUploadSlot", False)),
    )


def _found_folder(result: dict[str, Any]) -> FoundFolder:
    # Album mode: [{"User": {...}, "Files": [{...}, ...]}, ...], one entry per folder, best first.
    user = result["User"]
    files = [_found_file(user, f) for f in result["Files"]]
    return FoundFolder(
        username=user["Username"],
        folder=folder_of(files[0].filename),
        files=files,
        upload_speed=float(user.get("UploadSpeed", 0.0)),
        has_free_slot=bool(user.get("HasFreeUploadSlot", False)),
    )
