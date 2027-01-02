"""Run and schedule CLI downloads for the web interface."""

import json
import os
import signal
import subprocess
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ownmail import inbox_checks
from ownmail.child_process import module_command
from ownmail.terminal import UNATTENDED
from ownmail.yaml_util import load_yaml

_PROGRESS_PHASES = {"starting", "authenticating", "checking", "scanning", "downloading", "refreshing", "finished"}
_MAX_PROGRESS_BYTES = 65536
_RECENT = timedelta(minutes=1)
_OPEN = timedelta(minutes=1)  # How long a list counts as open after its last request
_CHECK_LIMIT = timedelta(seconds=10)  # How long a due download waits for a quick check
_ANSWER_LIMIT = timedelta(minutes=1)  # How long the helper may take before it is replaced
_RETRY = timedelta(minutes=5)  # How long changes wait after a download that did not capture them


class DownloadManager:
    """Keep at most one download subprocess running for a web server."""

    def __init__(self, archive_root: Path, config_path: str | None, interval_minutes: int = 0):
        self._archive_root = archive_root.resolve()
        self._config_path = Path(config_path).resolve() if config_path else None
        self._condition = threading.Condition()
        self._thread: threading.Thread | None = None
        self._process: subprocess.Popen | None = None
        self._stopped = False
        self._state = "idle"
        self._started_at: datetime | None = None
        self._finished_at: datetime | None = None
        self._next_run: datetime | None = None
        self._progress_dir: tempfile.TemporaryDirectory | None = None
        self._progress_path: Path | None = None
        self._progress = self._empty_progress()
        self._source: str | None = None  # What the latest download covers; None is every source
        self._listing_failed = False  # It may have missed mail, even if it reports no error
        self._all_finished_at: datetime | None = None
        self._failures: dict[str | None, str] = {}  # Reasons that no later download has cleared
        self._all_due = False  # An opened list waits for a download of every source
        self._changed: dict[str, datetime] = {}  # Sources with changes to download, and from when
        self._list_seen_at: datetime | None = None
        self._helper: inbox_checks.InboxHelper | None = None
        self._helper_settings: tuple | None = None  # What the helper read from the config
        self._asked_at: datetime | None = None  # While the helper is checking
        self._next_check: datetime | None = None
        self._helper_failures = 0
        self._interval = 0
        self.set_interval(interval_minutes)

    def start_scheduler(self) -> None:
        """Start watching downloads and running the configured schedule."""
        with self._condition:
            if not self._stopped:
                self._ensure_thread()

    def start_download(self) -> bool:
        """Start a download without waiting, unless one is already running."""
        with self._condition:
            self._reap()
            if self._stopped or not self._config_path or self._process is not None:
                return False
            started = self._launch(None)
            self._ensure_thread()
            self._condition.notify_all()
            return started

    def start_if_due(self) -> bool:
        """Download for an opened message list, unless one finished in the last minute or the schedule is off.

        Mail that arrives during the download must count as a change in the next quick
        check, so a helper that has not checked yet does so before the download starts.
        """
        with self._condition:
            self._reap()
            now = datetime.now(timezone.utc)
            self._list_seen_at = now
            recent = self._all_finished_at and now - self._all_finished_at <= _RECENT
            running = self._process is not None and self._source is None
            due = bool(self._config_path and self._interval) and not (
                self._stopped or recent or running or self._all_due
            )
            if due:
                self._all_due = True
            self._advance(now)
            self._ensure_thread()
            self._condition.notify_all()
            return due

    def keep_checking(self) -> None:
        """Note that a message list is still open, which keeps the quick checks of Inbox going."""
        with self._condition:
            self._list_seen_at = datetime.now(timezone.utc)
            self._ensure_thread()
            self._condition.notify_all()

    def set_interval(self, minutes: int) -> None:
        """Change the interval; zero disables future scheduled downloads."""
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0:
            raise ValueError("Download interval must be a nonnegative integer.")
        with self._condition:
            self._interval = minutes
            if not minutes:
                self._stop_checks()
            self._schedule(datetime.now(timezone.utc))
            self._condition.notify_all()

    def snapshot(self) -> dict:
        """Return current status without including command output."""
        with self._condition:
            self._reap()
            self._read_progress()
            return {
                "available": self._config_path is not None,
                "running": self._process is not None,
                "queued": self._process is None and self._is_due(datetime.now(timezone.utc)),
                "state": self._state,
                "interval_minutes": self._interval,
                "started_at": self._started_at.isoformat() if self._started_at else None,
                "finished_at": self._finished_at.isoformat() if self._finished_at else None,
                "next_run": self._next_run.isoformat() if self._next_run else None,
                **self._progress,
            }

    def stop(self) -> None:
        """Stop scheduling and give an active download time to save progress."""
        with self._condition:
            self._stopped = True
            self._next_run = None
            self._stop_checks()
            self._condition.notify_all()
            thread = self._thread
            process = self._process
        if thread:
            thread.join(timeout=1)
        if process is not None and process.poll() is None:
            actions = (
                (lambda: process.send_signal(signal.SIGINT), 5),
                (process.terminate, 2),
                (process.kill, 2),
            )
            for action, timeout in actions:
                try:
                    action()
                except (OSError, ValueError):
                    continue
                try:
                    process.wait(timeout=timeout)
                    break
                except subprocess.TimeoutExpired:
                    continue
        with self._condition:
            self._reap()

    def _ensure_thread(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="ownmail-downloads", daemon=True)
            self._thread.start()

    def _schedule(self, now: datetime) -> None:
        self._next_run = (
            now + timedelta(minutes=self._interval)
            if self._config_path and self._interval and not self._stopped and self._process is None
            else None
        )

    def _launch(self, source: str | None) -> bool:
        if self._asked_at is not None:
            self._stop_helper()
        self._started_at = datetime.now(timezone.utc)
        self._source = source
        self._listing_failed = False
        if source is None:
            self._next_run = None
            self._all_due = False
        self._progress = self._empty_progress()
        self._progress["phase"] = "starting"
        try:
            self._progress_dir = tempfile.TemporaryDirectory(prefix="ownmail-download-", ignore_cleanup_errors=True)
            self._progress_path = Path(self._progress_dir.name) / "progress.json"
            # A subprocess preserves the downloader's main-thread SIGINT handling.
            self._process = subprocess.Popen(
                [
                    *module_command("ownmail"),
                    "--config",
                    str(self._config_path),
                    "--archive-root",
                    str(self._archive_root),
                    "download",
                    "--progress-file",
                    str(self._progress_path),
                    *([] if source is None else [f"--source={source}"]),
                ],
                stdin=subprocess.DEVNULL,
                env={**os.environ, UNATTENDED: "1"},
                # The server sends SIGINT on shutdown; avoid receiving it twice.
                start_new_session=os.name != "nt",
            )
        except OSError:
            self._progress["failure_reason"] = "Could not start the downloader. Restart ownmail serve and try again."
            self._finish("failed")
            return False
        self._state = "running"
        return True

    def _reap(self) -> None:
        if self._process is None:
            return
        returncode = self._process.poll()
        if returncode is None:
            return
        self._read_progress()
        self._process = None
        if returncode and not self._progress["failure_reason"]:
            self._progress["failure_reason"] = (
                "Another download is already running. Try again after it finishes."
                if returncode == 75
                else "The downloader stopped before it finished. Check the server console and try again."
            )
        self._finish({0: "succeeded", 75: "busy"}.get(returncode, "failed"))

    def _finish(self, state: str) -> None:
        """Record how a download ended. One source's success does not hide the failure of another."""
        self._finished_at = datetime.now(timezone.utc)
        self._progress["phase"] = "finished"
        captured = state == "succeeded" and not self._listing_failed
        for name in list(self._changed) if self._source is None else [self._source]:
            if captured:
                self._changed.pop(name, None)
            elif name in self._changed:
                self._changed[name] = self._finished_at + _RETRY
        if state != "busy":
            if self._source is None:
                self._failures.clear()
            self._failures.pop(self._source, None)
            if state == "failed":
                self._failures[self._source] = self._progress["failure_reason"]
            elif self._failures:
                state = "failed"
                self._progress["failure_reason"] = list(self._failures.values())[-1]
        self._state = state
        self._cleanup_progress()
        if self._source is None:
            self._all_finished_at = self._finished_at
        # A download of one source leaves the schedule as it was, unless an interval set meanwhile waits for it.
        if self._source is None or self._next_run is None:
            self._schedule(self._finished_at)

    @staticmethod
    def _empty_progress() -> dict:
        return {
            "phase": None,
            "source": None,
            "downloaded": 0,
            "skipped": 0,
            "errors": 0,
            "failure_reason": None,
            "has_progress": False,
            "active_refreshed": 0,
            "active_complete": None,
            "scan_checked": 0,
        }

    def _read_progress(self) -> None:
        if self._progress_path is None:
            return
        try:
            with self._progress_path.open("rb") as stream:
                data = stream.read(_MAX_PROGRESS_BYTES + 1)
            if len(data) > _MAX_PROGRESS_BYTES:
                return
            report = json.loads(data)
        except (OSError, ValueError, RecursionError):
            return
        if not isinstance(report, dict):
            return
        phase = report.get("phase")
        counters = ("downloaded", "skipped", "errors")
        if not isinstance(phase, str) or phase not in _PROGRESS_PHASES:
            return
        if any(type(report.get(key)) is not int or report[key] < 0 for key in counters):
            return
        if report.get("source") is not None and not isinstance(report["source"], str):
            return
        if report.get("failure_reason") is not None and not isinstance(report["failure_reason"], str):
            return
        if type(report.get("active_refreshed", 0)) is not int or report.get("active_refreshed", 0) < 0:
            return
        if type(report.get("scan_checked", 0)) is not int or report.get("scan_checked", 0) < 0:
            return
        if report.get("active_complete") is not None and type(report["active_complete"]) is not bool:
            return
        self._progress = {key: report.get(key) for key in self._progress if key != "has_progress"}
        self._progress["active_refreshed"] = report.get("active_refreshed", 0)
        self._progress["scan_checked"] = report.get("scan_checked", 0)
        self._listing_failed = report.get("listing_failed") is True
        self._progress["has_progress"] = True

    def _cleanup_progress(self) -> None:
        if self._progress_dir is not None:
            self._progress_dir.cleanup()
            self._progress_dir = None
            self._progress_path = None

    def _has_open_list(self, now: datetime) -> bool:
        seen = self._list_seen_at
        return bool(self._interval) and not self._stopped and seen is not None and now - seen <= _OPEN

    def _advance(self, now: datetime) -> None:
        """Ask for a quick check and start a download, as far as either is due."""
        self._update_helper(now)
        if self._process is not None:
            return
        everything = self._all_due or self._next_run is not None and now >= self._next_run
        if not everything and not self._is_due(now):
            return
        if self._asked_at is not None and now - self._asked_at < _CHECK_LIMIT:
            return
        # The longest wait goes first, so that a source that keeps failing holds back no other
        self._launch(None if everything else min(self._changed, key=self._changed.get))

    def _is_due(self, now: datetime) -> bool:
        """Whether an opened list or a change asks for a download now."""
        return self._all_due or any(at <= now for at in self._changed.values())

    def _update_helper(self, now: datetime) -> None:
        """Run the helper while a list is open, and ask it for a check when none was made for a while."""
        if not self._config_path or not self._has_open_list(now):
            self._stop_helper()
            # Without an open list, a failed download waits for the schedule
            self._changed = {name: at for name, at in self._changed.items() if at <= now}
            return
        if self._asked_at is not None:
            if now - self._asked_at > _ANSWER_LIMIT:
                self._helper_failed(now)
            return
        if self._process is not None or (self._next_check is not None and now < self._next_check):
            return
        try:
            config = load_yaml(self._config_path)
            sources = inbox_checks.checked_sources(config)
            settings = (config.get("credential_store"), sources)
            if settings != self._helper_settings:
                self._stop_helper()
                names = {source["name"] for source in sources}
                self._changed = {name: at for name, at in self._changed.items() if name in names}
                if sources:
                    self._helper = inbox_checks.InboxHelper(self._config_path, self._checked)
                    self._helper_settings = settings
            if self._helper is None:
                self._next_check = now + timedelta(seconds=inbox_checks.INTERVAL)
                return
            self._helper.ask()
            self._asked_at = now
        except Exception:  # Scheduled downloads go on without quick checks
            self._helper_failed(now)

    def _checked(self, helper: inbox_checks.InboxHelper, changed: list[str] | None) -> None:
        """Take an answer from the helper's thread; None means that the helper has ended."""
        with self._condition:
            if helper is not self._helper:
                return
            now = datetime.now(timezone.utc)
            if changed is None:
                self._helper_failed(now)
            else:
                self._asked_at = None
                self._helper_failures = 0
                self._next_check = now + timedelta(seconds=inbox_checks.INTERVAL)
                for name in changed:
                    self._changed[name] = min(now, self._changed.get(name, now))
            self._condition.notify_all()

    def _helper_failed(self, now: datetime) -> None:
        self._stop_helper()
        self._helper_failures += 1
        self._next_check = now + timedelta(seconds=inbox_checks.retry_delay(self._helper_failures))

    def _stop_helper(self) -> None:
        if self._helper is not None:
            self._helper.stop(at_once=self._asked_at is not None)
        self._helper = self._helper_settings = self._asked_at = self._next_check = None

    def _stop_checks(self) -> None:
        """Stop the helper, so that no late answer counts, and forget what waits for a download."""
        self._stop_helper()
        self._all_due = False
        self._changed.clear()

    def _run(self) -> None:
        with self._condition:
            while not self._stopped:
                self._reap()
                now = datetime.now(timezone.utc)
                self._advance(now)
                if self._process is not None:
                    timeout = 0.25
                elif self._has_open_list(now):
                    timeout = 1
                elif self._next_run is not None:
                    timeout = max(0, (self._next_run - datetime.now(timezone.utc)).total_seconds())
                else:
                    timeout = None
                self._condition.wait(timeout=timeout)
