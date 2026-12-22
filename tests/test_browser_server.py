"""The shared test browser must not outlive its server on an overloaded machine."""

import os
import select
import shlex
import signal
import subprocess
import time

import pytest

from tests.conftest import start_browser_server, stop_browser_server

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")

REAL_BROWSER = "console.log(require('playwright')[process.env.OWNMAIL_BROWSER_ENGINE || 'chromium'].executablePath())"


def wait_until(condition, seconds):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


def group_ended(group):
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return True
    except PermissionError:  # macOS, while an exited process waits to be reaped
        pass
    return False


@pytest.mark.parametrize("case", ["slow-close", "slow-start", "server-stopped"])
def test_browser_does_not_outlive_its_server(browser_node, tmp_path, monkeypatch, case):
    sanitizer = os.path.join(os.path.dirname(__file__), "..", "ownmail", "sanitizer")
    real = os.environ.get("OWNMAIL_BROWSER_EXECUTABLE") or subprocess.check_output(
        [browser_node, "-e", REAL_BROWSER], cwd=sanitizer, text=True, timeout=30
    )
    # The wrapper leads the browser's process group and outlasts every deadline.
    marker = tmp_path / "group"
    run = "" if case == "slow-start" else f'{shlex.quote(real.strip())} "$@"\n'
    wrapper = tmp_path / "browser"
    wrapper.write_text(f"#!/bin/sh\necho $$ > {shlex.quote(str(marker))}\n{run}exec sleep 120\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("OWNMAIL_BROWSER_EXECUTABLE", str(wrapper))

    server = start_browser_server(browser_node, subprocess.DEVNULL)
    group = None
    try:
        assert wait_until(lambda: marker.exists() and marker.read_text().strip(), 30)
        group = int(marker.read_text())
        if case != "slow-start":
            assert select.select([server.stdout], [], [], 30)[0] and server.stdout.readline().strip()
        if case == "server-stopped":
            server.send_signal(signal.SIGSTOP)
        stop_browser_server(server, grace_seconds=(0.5, 0.5, 0.5) if case == "server-stopped" else (0.5, 0.5, 20))

        assert wait_until(lambda: group_ended(group), 5), "The browser outlived its server"
        # Only a server that never reacts is killed; Playwright stops the browser in the other cases.
        assert (server.returncode == -signal.SIGKILL) == (case == "server-stopped")
    finally:
        if group and not group_ended(group):
            os.killpg(group, signal.SIGKILL)
        server.kill()
        server.wait()
        server.stdout.close()
