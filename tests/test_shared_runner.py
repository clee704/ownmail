"""An opt-in test runner must never hide a failed gate or divert focused tests."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(os.name != "posix" or not shutil.which("git"), reason="POSIX runner with a local Git checkout")
def test_full_gate_forwards_arguments_and_exit_code(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTEST_", "OWNMAIL_", "COV_"))}
    env.update(
        HOME=str(tmp_path), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1"
    )

    def run(*args):
        return subprocess.run(args, cwd=tmp_path, env=env, capture_output=True, text=True)

    shutil.copyfile(Path(__file__).with_name("conftest.py"), tmp_path / "conftest.py")
    (tmp_path / "test_item.py").write_text("def test_item(): pass\n")
    run("git", "init", "-q").check_returncode()
    command = [sys.executable, "-m", "pytest", "-q"]
    run(*command).check_returncode()
    runner = tmp_path / "test runner"
    runner.write_text('#!/bin/sh\necho "forwarded $OWNMAIL_TEST_RUNNER_ACTIVE $*"\nexit 7\n')
    runner.chmod(0o700)
    run("git", "config", "--local", "ownmail.testRunner", str(runner)).check_returncode()
    gate = run(*command)
    assert gate.returncode == 7
    assert "forwarded 1 -q" in gate.stdout
    run(*command, "test_item.py").check_returncode()
