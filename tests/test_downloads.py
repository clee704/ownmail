"""Background downloads and schedules for the web interface."""

import json
import os
import signal
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

from ownmail import downloads
from ownmail.child_process import module_command
from ownmail.downloads import DownloadManager


class Clock:
    def __init__(self):
        self.current = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def now(self, tz):
        return self.current


def make_process():
    process = Mock()
    process.returncode = None
    process.poll.side_effect = lambda: process.returncode
    process.send_signal.side_effect = lambda sig: setattr(process, "returncode", -sig)
    process.terminate.side_effect = lambda: setattr(process, "returncode", -signal.SIGTERM)
    process.kill.side_effect = lambda: setattr(process, "returncode", -signal.SIGKILL)

    def wait(timeout):
        if process.returncode is None:
            raise subprocess.TimeoutExpired("ownmail", timeout)
        return process.returncode

    process.wait.side_effect = wait
    return process


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(downloads, "datetime", clock)
    return clock


@pytest.fixture
def process(monkeypatch):
    process = make_process()
    monkeypatch.setattr(downloads.subprocess, "Popen", Mock(return_value=process))
    return process


@pytest.fixture
def manager(tmp_path, clock, process):
    manager = DownloadManager(tmp_path / "archive", str(tmp_path / "config.yaml"))
    yield manager
    manager.stop()


def wake_and_wait(manager, waiting):
    with manager._condition:
        waiting.clear()
        manager._condition.notify_all()
    assert waiting.wait(timeout=2), "Scheduler did not return to its wait"


def watch_waits(manager, monkeypatch):
    waiting = threading.Event()
    original_wait = manager._condition.wait

    def wait(timeout=None):
        waiting.set()
        return original_wait(timeout)

    monkeypatch.setattr(manager._condition, "wait", wait)
    return waiting


def write_progress(manager, **updates):
    report = {
        "phase": "downloading",
        "source": "work",
        "downloaded": 0,
        "skipped": 0,
        "errors": 0,
        "failure_reason": None,
        **updates,
    }
    manager._progress_path.write_text(json.dumps(report))


def test_unavailable_without_config(tmp_path):
    manager = DownloadManager(tmp_path, None, interval_minutes=15)
    assert manager.snapshot() == {
        "available": False,
        "running": False,
        "queued": False,
        "state": "idle",
        "interval_minutes": 15,
        "started_at": None,
        "finished_at": None,
        "next_run": None,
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
    assert not manager.start_download()
    manager.stop()


def test_manual_download_starts_asynchronously(manager, process, tmp_path, clock):
    assert manager.start_download()
    progress_path = manager._progress_path
    downloads.subprocess.Popen.assert_called_once_with(
        [
            *module_command("ownmail"),
            "--config",
            str((tmp_path / "config.yaml").resolve()),
            "--archive-root",
            str((tmp_path / "archive").resolve()),
            "download",
            "--progress-file",
            str(progress_path),
        ],
        stdin=subprocess.DEVNULL,
        env={**os.environ, "OWNMAIL_UNATTENDED": "1"},
        start_new_session=os.name != "nt",
    )
    process.wait.assert_not_called()
    assert progress_path.name == "progress.json"
    assert progress_path.parent.stat().st_mode & 0o777 == 0o700
    assert not progress_path.is_relative_to(tmp_path / "archive")
    status = manager.snapshot()
    assert status["running"]
    assert status["state"] == "running"
    assert status["started_at"] == clock.current.isoformat()
    assert status["finished_at"] is None
    assert status["next_run"] is None
    assert not status["has_progress"]
    assert status["phase"] == "starting"
    assert not manager.start_download()
    downloads.subprocess.Popen.assert_called_once()


@pytest.mark.parametrize("returncode, state", [(0, "succeeded"), (1, "failed"), (75, "busy"), (-2, "failed")])
def test_completion_records_cli_outcome(manager, process, clock, returncode, state):
    manager.start_download()
    clock.current += timedelta(seconds=12)
    process.returncode = returncode
    status = manager.snapshot()
    assert not status["running"]
    assert status["state"] == state
    assert status["finished_at"] == clock.current.isoformat()
    assert status["next_run"] is None
    assert status["phase"] == "finished"
    assert not status["has_progress"]
    assert bool(status["failure_reason"]) == (returncode != 0)


@pytest.mark.parametrize("method", ["start_download", "start_if_due"])
def test_concurrent_requests_start_one_child(manager, method):
    manager.set_interval(5)
    barrier = threading.Barrier(2)

    def start():
        barrier.wait(timeout=2)
        return getattr(manager, method)()

    with ThreadPoolExecutor(max_workers=2) as executor:
        requests = [executor.submit(start) for _ in range(2)]
        assert sorted(request.result(timeout=2) for request in requests) == [False, True]
    downloads.subprocess.Popen.assert_called_once()


@pytest.mark.parametrize("returncode", [0, 1, 75])
def test_opened_list_starts_a_download_a_minute_after_the_last_one(manager, process, clock, returncode):
    manager.set_interval(5)
    assert manager.start_if_due()
    assert not manager.start_if_due()
    process.returncode = returncode
    clock.current += timedelta(minutes=2)
    # The request that notices the end of a download counts its minute from then.
    assert not manager.start_if_due()
    clock.current += timedelta(minutes=1)
    assert not manager.start_if_due()
    clock.current += timedelta(seconds=1)
    process.returncode = None
    assert manager.start_if_due()
    assert downloads.subprocess.Popen.call_count == 2


def test_opened_list_starts_no_download_while_the_schedule_is_off(manager, process, clock):
    assert not manager.start_if_due()
    manager.start_download()
    process.returncode = 0
    manager.snapshot()
    clock.current += timedelta(days=1)
    assert not manager.start_if_due()
    downloads.subprocess.Popen.assert_called_once()


CONFIG = """
sources:
  - {name: work, type: imap, host: imap.example, account: a, auth: {secret_ref: "keychain:a"}, active_downloads: true}
  - {name: home, type: imap, host: imap.example, account: b, auth: {secret_ref: "keychain:b"}, active_downloads: true}
"""


class Helper:
    """Stands in for the process that checks Inbox; the test answers for it."""

    started = []

    def __init__(self, config_path, report):
        self.asked = 0
        self.stopped = None
        self._report = report
        self.started.append(self)

    def ask(self):
        self.asked += 1

    def stop(self, *, at_once):
        self.stopped = "at once" if at_once else "after signing out"

    def answer(self, *changed):
        self._report(self, list(changed))

    def end(self):
        self._report(self, None)


@pytest.fixture
def helpers(monkeypatch):
    monkeypatch.setattr(Helper, "started", [])
    monkeypatch.setattr(downloads.inbox_checks, "InboxHelper", Helper)
    return Helper.started


@pytest.fixture
def watched(manager, process, clock, helpers, monkeypatch, tmp_path):
    """A manager with a schedule, advanced by the test instead of its thread."""
    (tmp_path / "config.yaml").write_text(CONFIG)
    monkeypatch.setattr(manager, "_ensure_thread", lambda: None)
    manager.set_interval(15)
    return manager


def tick(manager, clock, seconds=0):
    clock.current += timedelta(seconds=seconds)
    with manager._condition:
        manager._reap()
        manager._advance(clock.current)


def launched():
    """What each download covered: a source, or None for all of them."""
    commands = [call.args[0] for call in downloads.subprocess.Popen.call_args_list]
    return [command[-1].removeprefix("--source=") if "--source=" in command[-1] else None for command in commands]


def finish(process, manager, returncode=0, **progress):
    if progress:
        write_progress(manager, **progress)
    process.returncode = returncode
    manager.snapshot()
    process.returncode = None


def open_list(manager, process, helpers):
    """Open a list and let the first check and the download that it is due finish."""
    assert manager.start_if_due()
    helpers[-1].answer("work", "home")
    with manager._condition:
        manager._advance(manager._list_seen_at)
    finish(process, manager)


def test_opened_list_checks_inbox_before_it_downloads(watched, process, clock, helpers):
    assert watched.start_if_due()
    assert not watched.start_if_due()
    status = watched.snapshot()
    assert (status["running"], status["queued"]) == (False, True)
    tick(watched, clock, 9)
    assert launched() == []
    helpers[0].answer("work", "home")
    tick(watched, clock)
    assert launched() == [None]
    status = watched.snapshot()
    assert (status["running"], status["queued"]) == (True, False)
    finish(process, watched)
    tick(watched, clock, 1)
    assert launched() == [None]


def test_a_slow_check_delays_the_download_by_ten_seconds(watched, clock, helpers):
    watched.start_if_due()
    tick(watched, clock, 10)
    assert launched() == [None]
    assert helpers[0].stopped == "at once"
    helpers[0].answer("work")
    assert not watched.snapshot()["queued"]


def test_a_change_downloads_only_its_source_and_leaves_the_schedule(watched, process, clock, helpers):
    open_list(watched, process, helpers)
    scheduled = watched.snapshot()["next_run"]
    watched.keep_checking()
    tick(watched, clock, 9)
    assert helpers[0].asked == 1
    tick(watched, clock, 1)
    assert helpers[0].asked == 2
    helpers[0].answer()
    tick(watched, clock)
    assert launched() == [None]
    tick(watched, clock, 10)
    helpers[0].answer("work", "home")
    tick(watched, clock)
    assert launched() == [None, "work"]
    clock.current += timedelta(minutes=1)
    watched.keep_checking()
    tick(watched, clock)
    assert helpers[0].asked == 3  # None while a download runs
    finish(process, watched)
    finished = watched.snapshot()["finished_at"]
    tick(watched, clock)
    # The other source follows, once the check that came due has its answer
    assert launched() == [None, "work"]
    helpers[0].answer("home")
    tick(watched, clock)
    assert launched() == [None, "work", "home"]
    status = watched.snapshot()
    assert (status["running"], status["finished_at"]) == (True, finished)  # Lists show the first one's mail now
    finish(process, watched)
    status = watched.snapshot()
    assert (status["next_run"], status["queued"]) == (scheduled, False)
    assert len(helpers) == 1
    assert watched.start_if_due()  # The other sources may have changed outside Inbox


@pytest.mark.parametrize(
    "returncode, progress",
    [(1, {}), (75, {}), (0, {"listing_failed": True})],
    ids=["failed", "busy", "Inbox not listed"],
)
@pytest.mark.parametrize("opened", [False, True], ids=["change", "opened list"])
def test_changes_wait_five_minutes_after_a_download_that_missed_them(
    watched, process, clock, helpers, returncode, progress, opened
):
    if opened:
        watched.start_if_due()
    else:
        open_list(watched, process, helpers)
        tick(watched, clock, 10)
    helpers[0].answer("work")
    tick(watched, clock)
    finish(process, watched, returncode, **progress)
    before = launched()
    assert before[-1] == (None if opened else "work")
    assert not watched.snapshot()["queued"]
    for _ in range(5):
        watched.keep_checking()
        tick(watched, clock, 59)
        helpers[0].answer()
    watched.keep_checking()
    tick(watched, clock, 4)
    assert launched() == before
    tick(watched, clock, 1)
    assert launched() == [*before, "work"]
    finish(process, watched, active_complete=False)  # Excluded folders keep every refresh incomplete
    watched.keep_checking()
    tick(watched, clock, 60)
    helpers[0].answer()
    tick(watched, clock)
    assert launched() == [*before, "work"]


def test_a_source_that_keeps_failing_and_changing_holds_back_no_other(watched, process, clock, helpers):
    open_list(watched, process, helpers)
    tick(watched, clock, 10)
    helpers[0].answer("work", "home")
    tick(watched, clock)
    watched.keep_checking()
    clock.current += timedelta(seconds=40)
    finish(process, watched, 1)
    tick(watched, clock)
    helpers[0].answer("work", "home")
    tick(watched, clock)
    assert launched() == [None, "work", "home"]


def test_a_source_removed_from_the_config_is_not_tried_again(watched, process, clock, helpers, tmp_path):
    open_list(watched, process, helpers)
    tick(watched, clock, 10)
    helpers[0].answer("work")
    tick(watched, clock)
    finish(process, watched, 1)
    (tmp_path / "config.yaml").write_text(CONFIG.replace("name: work", "name: renamed"))
    for _ in range(6):
        watched.keep_checking()
        tick(watched, clock, 59)
        helpers[-1].answer()
        tick(watched, clock)
    assert launched() == [None, "work"]


def test_a_failed_download_waits_for_the_schedule_when_no_list_is_open(watched, process, clock, helpers):
    open_list(watched, process, helpers)
    tick(watched, clock, 10)
    helpers[0].answer("work", "home")
    tick(watched, clock)
    finish(process, watched, 1)
    tick(watched, clock, 61)
    assert launched() == [None, "work", "home"]  # Found while the list was open
    finish(process, watched, 1)
    tick(watched, clock)
    tick(watched, clock, 6 * 60)
    assert launched() == [None, "work", "home"]


def test_the_download_for_an_opened_list_covers_the_changes_found_before(watched, process, clock, helpers):
    open_list(watched, process, helpers)
    watched.keep_checking()
    tick(watched, clock, 10)
    helpers[0].answer("work", "home")
    tick(watched, clock)
    clock.current += timedelta(minutes=2)
    assert watched.start_if_due()
    finish(process, watched)
    helpers[-1].answer()
    tick(watched, clock)
    assert launched() == [None, "work", None]
    assert not watched.snapshot()["queued"]


def test_checks_go_on_between_the_requests_of_a_list(manager, process, clock, helpers, monkeypatch, tmp_path):
    waiting = watch_waits(manager, monkeypatch)
    (tmp_path / "config.yaml").write_text(CONFIG)
    manager.set_interval(15)
    open_list(manager, process, helpers)
    for count in (2, 3):
        clock.current += timedelta(seconds=10)
        deadline = time.monotonic() + 5
        while helpers[0].asked < count:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        waiting.clear()
        helpers[0].answer()
        assert waiting.wait(timeout=2)


def test_checks_stop_a_minute_after_the_last_list_closes(watched, process, clock, helpers):
    open_list(watched, process, helpers)
    tick(watched, clock, 50)
    helpers[0].answer()
    watched.keep_checking()
    tick(watched, clock, 60)
    assert (helpers[0].asked, helpers[0].stopped) == (3, None)
    helpers[0].answer()
    tick(watched, clock, 1)
    assert helpers[0].stopped == "after signing out"
    tick(watched, clock, 60)
    assert len(helpers) == 1
    watched.keep_checking()
    tick(watched, clock)
    assert (len(helpers), helpers[1].asked) == (2, 1)


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("off", [lambda manager: manager.set_interval(0), DownloadManager.stop])
def test_no_check_or_download_follows_when_downloads_are_turned_off(watched, process, clock, helpers, off, late):
    open_list(watched, process, helpers)
    watched.keep_checking()
    tick(watched, clock, 10)
    if not late:
        helpers[0].answer("work")
    off(watched)
    helpers[0].answer("work")
    clock.current += timedelta(minutes=2)
    watched.keep_checking()
    assert not watched.start_if_due()
    tick(watched, clock, 10)
    assert launched() == [None]
    assert (len(helpers), helpers[0].stopped) == (1, "at once" if late else "after signing out")


def test_a_config_change_replaces_the_helper(watched, process, clock, helpers, tmp_path):
    open_list(watched, process, helpers)
    (tmp_path / "config.yaml").write_text(CONFIG.replace("true}", "false}", 1))
    tick(watched, clock, 10)
    assert (len(helpers), helpers[0].stopped, helpers[1].asked) == (2, "after signing out", 1)
    helpers[1].answer()
    (tmp_path / "config.yaml").write_text("credential_store: file" + CONFIG.replace("true}", "false}", 1))
    tick(watched, clock, 10)
    assert (len(helpers), helpers[1].stopped, helpers[2].asked) == (3, "after signing out", 1)
    helpers[2].answer()
    (tmp_path / "config.yaml").write_text(CONFIG.replace("true}", "false}"))
    tick(watched, clock, 10)
    assert (len(helpers), helpers[2].stopped) == (3, "after signing out")


@pytest.mark.parametrize("failure", ["ends", "stays silent", "cannot be asked"])
def test_a_failing_helper_is_replaced_later_and_spares_the_schedule(watched, process, clock, helpers, failure):
    open_list(watched, process, helpers)
    scheduled = watched.snapshot()["next_run"]

    def fail():
        if failure == "ends":
            helpers[-1].end()
        elif failure == "stays silent":
            for _ in range(2):
                watched.keep_checking()
                tick(watched, clock, 31)

    if failure == "cannot be asked":
        helpers[0].ask = Mock(side_effect=OSError)
    tick(watched, clock, 10)
    fail()
    assert helpers[0].stopped
    for wait in (60, 120):
        started = len(helpers)
        watched.keep_checking()
        tick(watched, clock, wait - 1)
        assert len(helpers) == started
        watched.keep_checking()
        tick(watched, clock, 1)
        assert len(helpers) == started + 1
        helpers[-1].end()
    assert watched.snapshot()["next_run"] == scheduled
    assert launched() == [None]


def test_success_of_one_source_does_not_hide_the_failure_of_another(watched, process, clock, helpers):
    open_list(watched, process, helpers)
    for source, returncode, state in (("work", 1, "failed"), ("home", 0, "failed"), ("work", 0, "succeeded")):
        watched.keep_checking()
        tick(watched, clock, 10)
        helpers[0].answer(source)
        tick(watched, clock)
        finish(process, watched, returncode)
        assert watched.snapshot()["state"] == state


def test_spawn_failure_is_reported_and_next_attempt_is_scheduled(manager, clock):
    manager.set_interval(15)
    downloads.subprocess.Popen.side_effect = OSError("cannot start process")
    assert not manager.start_download()
    status = manager.snapshot()
    assert not status["running"]
    assert status["state"] == "failed"
    assert status["finished_at"] == clock.current.isoformat()
    assert status["next_run"] == (clock.current + timedelta(minutes=15)).isoformat()
    assert "Could not start the downloader" in status["failure_reason"]
    progress_path = Path(downloads.subprocess.Popen.call_args.args[0][-1])
    assert not progress_path.parent.exists()


@pytest.mark.parametrize("value", [-1, True, 1.5, "15"])
def test_invalid_interval_is_rejected(manager, value):
    with pytest.raises(ValueError, match="nonnegative integer"):
        manager.set_interval(value)
    assert manager.snapshot()["interval_minutes"] == 0


def test_interval_changes_preserve_active_download(manager, process, clock):
    manager.start_download()
    manager.set_interval(30)
    assert manager.snapshot()["next_run"] is None
    manager.set_interval(0)
    assert manager.snapshot()["running"]
    process.send_signal.assert_not_called()
    process.returncode = 0
    assert manager.snapshot()["next_run"] is None
    manager.set_interval(15)
    assert manager.snapshot()["next_run"] == (clock.current + timedelta(minutes=15)).isoformat()


def test_scheduler_runs_without_requests_and_waits_after_completion(manager, process, clock, monkeypatch):
    waiting = watch_waits(manager, monkeypatch)
    manager.set_interval(1)
    manager.start_scheduler()
    thread = manager._thread
    manager.start_scheduler()
    assert manager._thread is thread
    assert waiting.wait(timeout=2)
    downloads.subprocess.Popen.assert_not_called()

    clock.current += timedelta(minutes=1)
    wake_and_wait(manager, waiting)
    downloads.subprocess.Popen.assert_called_once()

    clock.current += timedelta(hours=2)
    wake_and_wait(manager, waiting)
    downloads.subprocess.Popen.assert_called_once()

    process.returncode = 0
    wake_and_wait(manager, waiting)
    assert manager.snapshot()["next_run"] == (clock.current + timedelta(minutes=1)).isoformat()
    downloads.subprocess.Popen.assert_called_once()

    clock.current += timedelta(minutes=1)
    wake_and_wait(manager, waiting)
    assert downloads.subprocess.Popen.call_count == 2


def test_disabling_schedule_wakes_scheduler_and_prevents_run(manager, clock, monkeypatch):
    waiting = watch_waits(manager, monkeypatch)
    manager.set_interval(1)
    manager.start_scheduler()
    assert waiting.wait(timeout=2)
    manager.set_interval(0)
    clock.current += timedelta(days=1)
    wake_and_wait(manager, waiting)
    downloads.subprocess.Popen.assert_not_called()
    assert manager.snapshot()["next_run"] is None


@pytest.mark.parametrize("requires_terminate, requires_kill", [(False, False), (True, False), (True, True)])
def test_stop_interrupts_and_escalates_with_bounded_waits(manager, process, requires_terminate, requires_kill):
    manager.set_interval(15)
    manager.start_download()
    if requires_terminate:
        process.send_signal.side_effect = None
    if requires_kill:
        process.terminate.side_effect = None
    manager.stop()
    process.send_signal.assert_called_once_with(signal.SIGINT)
    assert process.terminate.call_count == int(requires_terminate)
    assert process.kill.call_count == int(requires_kill)
    assert all(call.kwargs["timeout"] <= 5 for call in process.wait.call_args_list)
    assert not manager.snapshot()["running"]
    assert manager.snapshot()["next_run"] is None
    assert not manager._thread.is_alive()
    assert not manager.start_download()
    manager.start_scheduler()
    assert not manager._thread.is_alive()


@pytest.mark.parametrize("error", [ProcessLookupError(), ValueError("unsupported signal")])
def test_stop_falls_back_when_interrupt_is_unavailable(manager, process, error):
    manager.start_download()
    process.send_signal.side_effect = error
    manager.stop()
    process.terminate.assert_called_once()
    assert not manager.snapshot()["running"]


def test_stop_can_retry_when_child_does_not_exit(manager, process):
    manager.start_download()
    progress_path = manager._progress_path
    write_progress(manager, downloaded=3)
    process.send_signal.side_effect = None
    process.terminate.side_effect = None
    process.kill.side_effect = None
    manager.stop()
    assert manager.snapshot()["running"]
    assert manager.snapshot()["next_run"] is None
    assert progress_path.exists()
    process.send_signal.side_effect = lambda sig: setattr(process, "returncode", -sig)
    manager.stop()
    assert not manager.snapshot()["running"]
    assert manager.snapshot()["downloaded"] == 3
    assert not progress_path.parent.exists()


def test_live_reports_update_phases_and_cumulative_counts(manager):
    manager.start_download()
    write_progress(manager, phase="checking")
    first = manager.snapshot()
    assert first["has_progress"]
    assert first["phase"] == "checking"
    assert first["downloaded"] == 0
    write_progress(manager, downloaded=2, skipped=3, errors=1, source="personal")
    latest = manager.snapshot()
    assert latest["phase"] == "downloading"
    assert latest["source"] == "personal"
    assert latest["downloaded"] == 2
    assert latest["skipped"] == 3
    assert latest["errors"] == 1


def test_final_report_is_read_before_cleanup_and_retained(manager, process):
    manager.start_download()
    progress_path = manager._progress_path
    write_progress(manager, phase="finished", downloaded=8, skipped=2, errors=1, failure_reason="Could not connect.")
    process.returncode = 1
    final = manager.snapshot()
    assert final["state"] == "failed"
    assert final["downloaded"] == 8
    assert final["skipped"] == 2
    assert final["errors"] == 1
    assert final["failure_reason"] == "Could not connect."
    assert final["has_progress"]
    assert not progress_path.parent.exists()
    assert manager.snapshot() == final


def test_new_run_resets_previous_counts_and_failure(manager, process):
    manager.start_download()
    previous_path = manager._progress_path
    write_progress(manager, downloaded=5, skipped=4, errors=3, failure_reason="Could not connect.")
    process.returncode = 1
    assert manager.snapshot()["errors"] == 3
    process.returncode = None
    assert manager.start_download()
    latest = manager.snapshot()
    assert latest["phase"] == "starting"
    assert latest["source"] is None
    assert latest["downloaded"] == latest["skipped"] == latest["errors"] == 0
    assert latest["failure_reason"] is None
    assert not latest["has_progress"]
    assert manager._progress_path != previous_path
    assert not previous_path.parent.exists()


@pytest.mark.parametrize(
    "body",
    [
        b"{unfinished",
        b"\xff",
        b"[]",
        b"{}",
        b"[" * 2000 + b"]" * 2000,
        b'{"phase":"checking","downloaded":0,"skipped":0,"errors":0}' + b" " * 65536,
    ],
)
def test_missing_or_malformed_report_keeps_last_valid_progress(manager, body):
    manager.start_download()
    assert not manager.snapshot()["has_progress"]
    manager._progress_path.write_bytes(body)
    assert not manager.snapshot()["has_progress"]
    write_progress(manager, downloaded=7)
    previous = manager.snapshot()
    manager._progress_path.write_bytes(body)
    assert manager.snapshot() == previous
    manager._progress_path.unlink()
    assert manager.snapshot() == previous


@pytest.mark.parametrize(
    "updates",
    [
        {"phase": []},
        {"phase": "unknown"},
        {"downloaded": True},
        {"downloaded": -1},
        {"skipped": "1"},
        {"errors": None},
        {"source": 42},
        {"failure_reason": []},
    ],
)
def test_invalid_progress_fields_do_not_replace_reported_values(manager, updates):
    manager.start_download()
    write_progress(manager, downloaded=5)
    previous = manager.snapshot()
    write_progress(manager, **updates)
    assert manager.snapshot() == previous


def test_unknown_report_fields_cannot_change_manager_status(manager):
    manager.start_download()
    write_progress(manager, state="succeeded", running=False, stdout="unreported output", has_progress=False)
    status = manager.snapshot()
    assert status["state"] == "running"
    assert status["running"]
    assert status["has_progress"]
    assert "stdout" not in status


def test_temp_directory_failure_reports_safe_reason(manager, monkeypatch):
    def fail(**kwargs):
        raise OSError("private path")

    monkeypatch.setattr(downloads.tempfile, "TemporaryDirectory", fail)
    assert not manager.start_download()
    status = manager.snapshot()
    assert status["state"] == "failed"
    assert "Could not start the downloader" in status["failure_reason"]
    assert "private path" not in str(status)
    downloads.subprocess.Popen.assert_not_called()


def test_shutdown_collects_the_final_progress_flush(manager, process):
    manager.start_download()
    progress_path = manager._progress_path

    def finish(sig):
        write_progress(manager, phase="finished", downloaded=4, failure_reason="Download interrupted.")
        process.returncode = -sig

    process.send_signal.side_effect = finish
    manager.stop()
    status = manager.snapshot()
    assert status["downloaded"] == 4
    assert status["failure_reason"] == "Download interrupted."
    assert not progress_path.parent.exists()
