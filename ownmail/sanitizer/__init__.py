"""HTML sanitizer using DOMPurify via a Node.js sidecar process.

Provides server-side HTML/CSS sanitization for email content before
rendering in the browser. Communicates with a long-lived Node.js child
process over stdin/stdout using newline-delimited JSON.

`ownmail setup` installs the worker's npm dependencies. Serving never runs
npm, and the web server refuses to start while the sanitizer is unavailable.
"""

from __future__ import annotations

import html as html_module
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path
from queue import Empty, Queue

from ownmail.credential_file import helper_environment
from ownmail.download_lock import LockHeld, ProcessLock
from ownmail.terminal import printable

logger = logging.getLogger(__name__)

# Directory containing this module (and worker.js, package.json)
_SANITIZER_DIR = os.path.dirname(os.path.abspath(__file__))

# The worker is normally ready in under a second, but a busy computer can need
# much longer. No HTML message can be shown without it, so allow plenty of time.
_READY_TIMEOUT = 60  # seconds

# A last resort: the network limits below end most failed installs sooner.
_NPM_TIMEOUT = 300  # seconds
# npm waits up to 5 minutes for a stalled download and about 70 seconds for
# retries by default. Failing sooner lets npm roll back and report its own error.
_NPM_NETWORK_ARGS = ["--fetch-timeout=30000", "--fetch-retries=1", "--fetch-retry-mintimeout=2000"]
_NPM_ERROR_CODE = re.compile(r"^npm (?:error|ERR!) code (\S+)", re.MULTILINE)
_NPM_NETWORK_CODES = {
    "ECONNABORTED",
    "ECONNREFUSED",
    "ECONNRESET",
    "EAI_AGAIN",
    "EAI_FAIL",
    "EHOSTUNREACH",
    "ENETDOWN",
    "ENETUNREACH",
    "ENOTFOUND",
    "ETIMEDOUT",
}
# npm runs here, and node_modules is replaced only once it succeeds: npm ci deletes
# the packages it finds before it downloads the new ones.
_STAGING = ".install"
# The versions and hashes that ownmail ships, and npm's record of what it installed.
_LOCKFILE = "package-lock.json"
_INSTALLED_LOCKFILE = ".package-lock.json"
# The only range form _satisfies understands; a test keeps package.json to it.
_CARET_RANGE = re.compile(r"\^([1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
# npm ignores build metadata; a prerelease version does not match.
_RELEASE_VERSION = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)

# The step that installs the dependencies; ownmail serve only checks them.
SETUP_COMMAND = "ownmail setup --web"

_INSTALL_NODE = f"Install a Node.js LTS release with npm from https://nodejs.org, then run {SETUP_COMMAND}."
_NODE_MISSING = f"Node.js was not found.\n{_INSTALL_NODE}"
# worker.js checks the same versions; README.md and docs/setup.md state them.
_NODE_VERSIONS = "Node.js 22.22.2 or later in the 22 line, 24.15 or later in the 24 line, or 26 or later"

# Node may print a source location and excerpt before the actual error summary.
_STARTUP_ERROR = re.compile(r"^[A-Za-z]*Error(?: \[[A-Z0-9_]+\])?:")
_STDERR_CHUNK_SIZE = 1024
_STARTUP_STDERR_LINES = 32
_STARTUP_ERROR_LENGTH = 512


def _caret_floor(spec: object) -> tuple[int, ...] | None:
    """The lowest version a range such as ^3.4.16 allows, or None for any other range."""
    match = _CARET_RANGE.fullmatch(spec) if isinstance(spec, str) else None
    return tuple(int(part) for part in match.groups()) if match else None


def _satisfies(version: object, spec: object) -> bool:
    """Whether an installed version is within a package.json range, as far as _caret_floor understands it."""
    floor = _caret_floor(spec)
    match = _RELEASE_VERSION.fullmatch(version) if isinstance(version, str) else None
    if not floor or not match:
        return False
    installed = tuple(int(part) for part in match.groups())
    return installed >= floor and installed[0] == floor[0]


def _installed_version(name: str, root: str | None = None) -> object:
    """The version in an installed package's package.json, or None if it cannot be read."""
    try:
        path = os.path.join(root or _SANITIZER_DIR, "node_modules", name, "package.json")
        with open(path, encoding="utf-8") as f:
            return json.load(f)["version"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _unmet(dependencies: dict, root: str | None = None) -> list[str]:
    """Name each dependency whose installed version is outside its package.json range."""
    return [name for name, spec in dependencies.items() if not _satisfies(_installed_version(name, root), spec)]


def _locked_packages(path: str) -> dict[str, dict]:
    """The packages an npm lock file lists, by their path below the package directory."""
    with open(path, encoding="utf-8") as f:
        return {name: package for name, package in json.load(f)["packages"].items() if name}


def _matches_lockfile() -> bool:
    """Whether npm installed the versions that package-lock.json pins, and nothing else."""
    try:
        pinned = _locked_packages(os.path.join(_SANITIZER_DIR, _LOCKFILE))
        installed = _locked_packages(os.path.join(_SANITIZER_DIR, "node_modules", _INSTALLED_LOCKFILE))
        required = {name for name, package in pinned.items() if not package.get("dev") and not package.get("optional")}
        return required <= installed.keys() and all(
            name in pinned and package.get("integrity") == pinned[name].get("integrity")
            for name, package in installed.items()
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def _readline(process: subprocess.Popen, timeout: float) -> str:
    """Read one worker line within a deadline, including on Windows pipes."""
    result: Queue[str | Exception] = Queue(maxsize=1)

    def read() -> None:
        try:
            result.put(process.stdout.readline())
        except Exception as error:
            result.put(error)

    # A timed-out read belongs only to this pipe and queue; it cannot consume
    # a replacement's output. The reader exits when its pipe closes.
    threading.Thread(target=read, daemon=True).start()
    line = result.get(timeout=timeout)
    if isinstance(line, Exception):
        raise line
    return line


class HtmlSanitizer:
    """HTML sanitizer backed by DOMPurify running in a Node.js sidecar.

    Usage:
        sanitizer = HtmlSanitizer()
        sanitizer.start()
        try:
            clean_html, needs_padding, supports_dark = sanitizer.sanitize(dirty_html)
        finally:
            sanitizer.stop()

    If Node.js or the worker's dependencies are unavailable, start() leaves
    the sanitizer unavailable with the reason in error, and sanitize()
    returns the HTML escaped.
    """

    def __init__(self, timeout: float = 5.0, verbose: bool = False):
        """Initialize sanitizer.

        Args:
            timeout: Seconds to wait for a sanitization response.
            verbose: Print detailed timing and activity logs.
        """
        self._process: subprocess.Popen | None = None
        self._timeout = timeout
        self._verbose = verbose
        self._lock = threading.Lock()
        self._request_id = 0
        self._available = False
        self._error: str | None = None

    @staticmethod
    def is_node_available() -> bool:
        """Check if Node.js is installed and accessible."""
        return shutil.which("node") is not None

    def _ensure_deps(self, install: bool = False) -> bool:
        """Check that the installed npm dependencies meet package.json.

        With install True, npm runs unless the versions that package-lock.json
        pins are installed. Otherwise a dependency that is missing or outside
        its range is reported, naming the setup step that installs them.

        Returns True if deps are ready. On failure, sets error.
        """
        try:
            with open(os.path.join(_SANITIZER_DIR, "package.json"), encoding="utf-8") as f:
                manifest = json.load(f)
            if not isinstance(manifest, dict):
                raise ValueError("expected an object")
            dependencies = manifest.get("dependencies")
            if not isinstance(dependencies, dict) or not dependencies:
                raise ValueError("dependencies must be a nonempty object")
        except (OSError, ValueError) as e:
            self._error = f"The sanitizer's package.json could not be read ({e}).\nReinstall ownmail."
            return False
        unmet = _unmet(dependencies)
        if not unmet and (not install or _matches_lockfile()):
            return True

        names = ", ".join(unmet or dependencies)
        if not install:
            self._error = (
                f"The sanitizer dependencies ({names}) are missing or outside the package.json ranges.\n"
                f"Run {SETUP_COMMAND} to install them, then restart ownmail serve."
            )
            return False

        npm = shutil.which("npm")
        if not npm:
            self._error = (
                f"npm was not found, so the sanitizer dependencies ({names}) could not be installed.\n"
                f"Install Node.js with npm from https://nodejs.org, then run {SETUP_COMMAND} again."
            )
            return False

        try:
            with ProcessLock(Path(_SANITIZER_DIR, ".install.lock")):
                return self._install(npm, manifest)
        except LockHeld:
            self._error = (
                "Another ownmail process is installing the sanitizer dependencies.\n"
                f"Wait for it to finish, then run {SETUP_COMMAND} again."
            )
        except OSError as e:
            self._error = (
                f"The sanitizer dependencies ({names}) could not be installed ({e}).\n"
                f"Check that {_SANITIZER_DIR} is writable, then run {SETUP_COMMAND} again."
            )
        return False

    def _install(self, npm: str, manifest: dict) -> bool:
        """Install the pinned dependencies while holding the install lock. Returns True if deps are ready."""
        dependencies = manifest.get("dependencies", {})
        node_modules = os.path.join(_SANITIZER_DIR, "node_modules")
        # Checked again under the lock, in case another process just finished.
        unmet = _unmet(dependencies)
        if not unmet and _matches_lockfile():
            return True

        names = ", ".join(unmet or dependencies)
        # --omit=dev would remove the test dependencies of a development tree.
        dev = any(os.path.isdir(os.path.join(node_modules, name)) for name in manifest.get("devDependencies", {}))
        scope = "--include=dev" if dev else "--omit=dev"
        if os.path.isdir(node_modules):
            print(f"📦 Updating HTML sanitizer dependencies ({names}) from npm...", flush=True)
        else:
            print("📦 Installing HTML sanitizer dependencies from npm (one-time setup)...", flush=True)

        staging = os.path.join(_SANITIZER_DIR, _STAGING)
        if os.path.lexists(staging):
            shutil.rmtree(staging)  # Left by an install that was stopped
        os.mkdir(staging)
        try:
            for name in ("package.json", _LOCKFILE):
                shutil.copyfile(os.path.join(_SANITIZER_DIR, name), os.path.join(staging, name))
            return self._install_in(staging, npm, dependencies, names, scope)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _install_in(self, staging: str, npm: str, dependencies: dict, names: str, scope: str) -> bool:
        """Run npm ci in staging, then put its node_modules in place. Returns True if deps are ready."""
        try:
            result = subprocess.run(
                # No dependency needs its install script, so none gets to run code here.
                [npm, "ci", "--ignore-scripts", scope, "--no-fund", "--no-audit", "--no-update-notifier"]
                + _NPM_NETWORK_ARGS,
                cwd=staging,
                env=helper_environment(),
                capture_output=True,
                text=True,
                timeout=_NPM_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            reason = f"npm ci did not finish within {_NPM_TIMEOUT} seconds"
            return self._install_failed(names, reason, "Check the internet connection", scope)
        except Exception as e:
            return self._install_failed(names, f"npm could not run ({e})", "Check the npm installation", scope)

        if result.returncode != 0:
            stderr = printable(result.stderr.strip(), multiline=True)
            logger.warning("npm ci failed (exit %d): %s", result.returncode, stderr)
            hint = "Check the internet connection and the npm output above"
            if code := _NPM_ERROR_CODE.search(result.stderr):
                network = code[1] in _NPM_NETWORK_CODES or code[1].endswith("TIMEOUT")
                hint = "Check the internet connection" if network else "Fix the npm error shown above"
                reason = f"npm ci failed with {code[1]}"
            elif result.returncode < 0:
                reason = f"npm ci was stopped by signal {-result.returncode}"
            else:
                reason = f"npm ci exited with code {result.returncode}"
            return self._install_failed(names, reason, hint, scope)
        unmet = _unmet(dependencies, staging)
        if unmet:
            reason = f"npm ci finished but left {', '.join(unmet)} outside the package.json ranges"
            return self._install_failed(names, reason, "Check the npm configuration", scope)

        node_modules = os.path.join(_SANITIZER_DIR, "node_modules")
        previous = os.path.join(staging, "previous")
        replaces = os.path.lexists(node_modules)
        if replaces:
            os.rename(node_modules, previous)
        try:
            os.rename(os.path.join(staging, "node_modules"), node_modules)
        except OSError:
            if replaces:
                os.rename(previous, node_modules)
            raise
        print("✓ HTML sanitizer dependencies installed")
        return True

    def _install_failed(self, names: str, reason: str, hint: str, scope: str) -> bool:
        """Record why an install failed, with the command that installs by hand. Returns False."""
        command = ["npm", "--prefix", _SANITIZER_DIR, "ci", "--ignore-scripts", scope]
        command = subprocess.list2cmdline(command) if os.name == "nt" else shlex.join(command)
        self._error = (
            f"The sanitizer dependencies ({names}) could not be installed: {reason}.\n"
            f"{hint}, then run {SETUP_COMMAND} again, or install them with:\n"
            f"  {command}"
        )
        return False

    def _drain_stderr(self, process: subprocess.Popen, diagnostic: list[str], capturing: threading.Event) -> None:
        """Drain this worker's stderr, retaining only a bounded startup summary."""
        remaining = _STARTUP_STDERR_LINES
        continuation = False
        try:
            assert process.stderr is not None
            while chunk := process.stderr.readline(_STDERR_CHUNK_SIZE):
                if not continuation and capturing.is_set() and remaining:
                    remaining -= 1
                    line = chunk.strip()
                    if not diagnostic and _STARTUP_ERROR.match(line):
                        line = "".join(char for char in line if char.isprintable())
                        if len(line) > _STARTUP_ERROR_LENGTH:
                            line = line[: _STARTUP_ERROR_LENGTH - 3] + "..."
                        diagnostic.append(line)
                        logger.debug("[sanitizer] %s", line)
                # Keep draining, but never treat an overlong line's tail as a new error.
                continuation = not chunk.endswith("\n")
        except (ValueError, OSError):
            # Process closed
            pass

    def start(self, install: bool = False) -> None:
        """Start the DOMPurify sidecar process.

        Only setup passes install True to install or update its npm
        dependencies first; every other caller just checks them. If Node.js
        is not available or a check or install fails, error says why and
        what to do, and sanitize() returns HTML escaped.
        """
        self._error = None
        if not self.is_node_available():
            self._error = _NODE_MISSING
            return

        if not self._ensure_deps(install):
            return

        worker_path = os.path.join(_SANITIZER_DIR, "worker.js")
        diagnostic: list[str] = []
        capturing = threading.Event()
        capturing.set()
        try:
            if self._verbose:
                print(f"[verbose] Starting sanitizer: node {worker_path}", flush=True)
            self._process = process = subprocess.Popen(
                ["node", worker_path],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=_SANITIZER_DIR,
                env=helper_environment(),
                text=True,
                bufsize=1,  # Line-buffered
            )

            # Start stderr drain thread
            stderr_thread = threading.Thread(
                target=self._drain_stderr, args=(process, diagnostic, capturing), daemon=True
            )
            stderr_thread.start()

            # Wait for ready signal
            ready_line = _readline(process, _READY_TIMEOUT)
            unsupported_node = None
            if ready_line:
                try:
                    msg = json.loads(ready_line)
                    if msg.get("ready"):
                        capturing.clear()
                        self._available = True
                        if self._verbose:
                            print("[verbose] HTML sanitizer sidecar ready (DOMPurify + jsdom)", flush=True)
                        logger.info("HTML sanitizer started (DOMPurify sidecar)")
                        return
                    unsupported_node = msg.get("unsupportedNode")
                except json.JSONDecodeError:
                    pass

            # If we get here, the worker didn't signal ready
            exited = process.poll() is not None
            if not ready_line and not exited:
                # EOF can precede poll's exit report; the normal cleanup confirms it.
                self._kill_process()
                exited = process.poll() is not None
            if exited:
                # Its pipe may outlive it through a descendant; never join indefinitely.
                stderr_thread.join(timeout=1)
            capturing.clear()
            self._kill_process()
            self._error = (
                "The sanitizer worker did not start. Check that Node.js is a supported LTS release (node --version).\n"
                f"If it is, delete {os.path.join(_SANITIZER_DIR, 'node_modules')} and run {SETUP_COMMAND} "
                "to reinstall the sanitizer dependencies."
            )
            if unsupported_node:
                self._error = (
                    f"Node.js {unsupported_node} cannot run the HTML sanitizer, which needs {_NODE_VERSIONS}.\n"
                    f"{_INSTALL_NODE}"
                )
            elif diagnostic:
                self._error = diagnostic[0] + "\n" + self._error

        except Empty:
            self._error = f"The sanitizer worker did not become ready within {_READY_TIMEOUT} seconds."
            self._kill_process()
        except FileNotFoundError:
            self._error = _NODE_MISSING
        except Exception as e:
            self._error = f"The sanitizer worker could not start ({e})."
            self._kill_process()
        finally:
            capturing.clear()

    def sanitize(self, html: str) -> tuple[str, bool, bool]:
        """Sanitize HTML content using DOMPurify.

        Args:
            html: Raw HTML string to sanitize.

        Returns:
            Tuple of (sanitized HTML, needs_padding, supports_dark_mode).
            Returns (escaped HTML, True, False) if sanitizer is unavailable or on error.
        """
        if not self._available or self._process is None:
            return html_module.escape(html), True, False

        with self._lock:
            self._request_id += 1
            req_id = self._request_id
            input_len = len(html)
            _t0 = time.monotonic() if self._verbose else None

            try:
                request = json.dumps({"id": req_id, "html": html}) + "\n"
                self._process.stdin.write(request)
                self._process.stdin.flush()

                # Read response with timeout
                start = time.monotonic()
                while True:
                    elapsed = time.monotonic() - start
                    if elapsed >= self._timeout:
                        raise Empty

                    line = _readline(self._process, self._timeout - elapsed)
                    if not line:
                        # Process died
                        logger.warning("HTML sanitizer process died unexpectedly")
                        self._restart()
                        return html_module.escape(html), True, False

                    try:
                        response = json.loads(line)
                    except json.JSONDecodeError:
                        logger.warning("Invalid JSON from sanitizer: %s", printable(line[:100]))
                        continue

                    if response.get("id") == req_id:
                        if response.get("error"):
                            logger.warning("DOMPurify error: %s", printable(response["error"], multiline=True))
                            return html_module.escape(html), True, False
                        result_html = response.get("html")
                        if not isinstance(result_html, str):
                            logger.warning("HTML sanitizer reply has no HTML")
                            return html_module.escape(html), True, False
                        needs_padding = response.get("needsPadding", True)
                        supports_dark = response.get("supportsDarkMode", False)
                        if self._verbose:
                            elapsed_ms = (time.monotonic() - _t0) * 1000
                            print(
                                f"[verbose] Sanitized {input_len:,} chars → {len(result_html):,} chars in {elapsed_ms:.1f}ms",
                                flush=True,
                            )
                        return result_html, needs_padding, supports_dark

            except Empty:
                logger.warning("HTML sanitization timed out after %.1fs", self._timeout)
                self._restart()
                return html_module.escape(html), True, False
            except (BrokenPipeError, OSError) as e:
                logger.warning("Sanitizer communication error: %s", e)
                self._restart()
                return html_module.escape(html), True, False

    def _restart(self) -> None:
        """Restart the worker process after a failure.

        Never runs npm: an install would hold the lock that every render waits on.
        """
        self._kill_process()
        self._available = False
        try:
            self.start(install=False)
        except Exception as e:
            self._error = str(e)
        if self._error:
            logger.warning("Failed to restart HTML sanitizer: %s", self._error)

    def _kill_process(self) -> None:
        """Terminate the worker process."""
        if self._process is not None:
            try:
                self._process.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            try:
                self._process.terminate()
                self._process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=1)
            except Exception:
                pass
            self._process = None

    def stop(self) -> None:
        """Stop the DOMPurify sidecar process."""
        self._available = False
        self._kill_process()
        logger.info("HTML sanitizer stopped")

    @property
    def available(self) -> bool:
        """Whether the sanitizer is running and available."""
        return self._available

    @property
    def error(self) -> str | None:
        """Why the last start() left the sanitizer unavailable and what to do, or None."""
        return self._error
