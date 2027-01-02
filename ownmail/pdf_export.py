"""Optional, offline PDF export using already installed Playwright/Chromium."""

import os
import shutil
import signal
import subprocess
import threading
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from flask import Flask

from ownmail.credential_file import helper_environment
from ownmail.export import _export_rows, _publish_file, _read_source
from ownmail.message_render import SanitizerUnavailable, render_message_document
from ownmail.sanitizer import HtmlSanitizer

_RENDERER = Path(__file__).with_name("pdf_renderer.js")
_RENDER_SECONDS = 60
# Seconds a renderer group gets to exit after each SIGTERM before escalation.
_TERM_GRACE_SECONDS = (5, 1)


def _run_renderer(node: str, *args: str, timeout: float) -> None:
    """Run the optional renderer, bounding failure and cancellation cleanup."""
    # A descendant may inherit diagnostics after its leader exits. A regular
    # temporary file never makes completion depend on those descriptors closing.
    with TemporaryFile() as diagnostics:
        interrupted = False

        def defer_interrupt(signum, frame):
            nonlocal interrupted
            interrupted = True

        # Keep ownership until Popen returns, including signals delivered inside
        # its constructor. Workers cannot install handlers and do not receive SIGINT.
        defer = (
            threading.current_thread() is threading.main_thread()
            and signal.getsignal(signal.SIGINT) == signal.default_int_handler
        )
        process = None
        try:
            try:
                if defer:
                    signal.signal(signal.SIGINT, defer_interrupt)
                process = subprocess.Popen(
                    [node, str(_RENDERER), *args],
                    stdout=subprocess.DEVNULL,
                    stderr=diagnostics,
                    env=helper_environment(),
                    start_new_session=os.name == "posix",
                )
            finally:
                if defer:
                    signal.signal(signal.SIGINT, signal.default_int_handler)
            if interrupted:
                raise KeyboardInterrupt
            process.wait(timeout=timeout)
        except BaseException as error:
            if process is None:
                raise
            if os.name == "posix":

                def signal_group(sig):
                    try:
                        os.killpg(process.pid, sig)
                    except ProcessLookupError:
                        pass

                # Playwright's first SIGTERM closes its browser gracefully; a
                # second forces its own detached browser group closed. Always
                # kill remaining members of our group, even if the leader exited.
                signal_group(signal.SIGTERM)
                try:
                    process.wait(timeout=_TERM_GRACE_SECONDS[0])
                except subprocess.TimeoutExpired:
                    signal_group(signal.SIGTERM)
                    try:
                        process.wait(timeout=_TERM_GRACE_SECONDS[1])
                    except subprocess.TimeoutExpired:
                        pass
                finally:
                    signal_group(signal.SIGKILL)
            else:
                # Windows has no POSIX process groups. taskkill targets only the
                # still-running renderer PID and its descendant tree.
                if process.poll() is None:
                    try:
                        subprocess.run(
                            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=5,
                        )
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                    process.kill()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            if isinstance(error, subprocess.TimeoutExpired):
                raise OSError("PDF renderer timed out") from error
            raise
        if process.returncode:
            # Chromium's fatal line can precede a long register dump.
            diagnostics.seek(0)
            sandbox_errors = (
                b"No usable sandbox!",
                b"Chromium sandboxing failed!",
                b"Failed to move to new namespace:",
                b"Running as root without --no-sandbox is not supported",
            )
            if any(marker in line for line in diagnostics for marker in sandbox_errors):
                raise OSError(
                    "PDF renderer could not start the Chromium sandbox. "
                    "Run as a non-root user and allow Chromium to create unprivileged user namespaces. "
                    "On Ubuntu, configure an AppArmor profile for the Chromium executable; "
                    "see README: PDF export on Linux. The sandbox remains enabled."
                )
            diagnostics.seek(0, os.SEEK_END)
            diagnostics.seek(max(0, diagnostics.tell() - 4000))
            reason = (
                diagnostics.read().decode("utf-8", errors="replace").strip()[-1000:] or f"exit {process.returncode}"
            )
            raise OSError(f"PDF renderer unavailable or failed: {reason}")


def export_pdf(archive, output: Path, query: str = "") -> tuple[int, list[tuple[str, str]], int]:
    """Export matching archived messages as numbered PDFs in a new directory.

    Return count, skipped files and undated count, as export_mbox does.

    Requires existing Node, Playwright, Chromium and sanitizer installations;
    never installs or downloads them. Messages that cannot be read or rendered are
    skipped. Renderer and output failures or Ctrl-C remove this invocation's incomplete output.
    """
    rows, undated = _export_rows(archive, output, query)
    node = shutil.which("node")
    if not node:
        raise OSError("PDF renderer unavailable: Node.js is not installed")
    _run_renderer(node, "--check", timeout=15)
    root = archive.archive_dir.resolve()
    template = Flask(__name__).jinja_env.get_template("pdf.html")
    exported = 0
    skipped = []
    sanitizer = HtmlSanitizer()
    try:
        with TemporaryDirectory(prefix=".ownmail-export-", dir=output.parent) as directory:
            temporary = Path(directory)
            for email_id, filename, *_ in rows:
                try:
                    raw = _read_source(root, filename)
                except (OSError, RuntimeError) as error:
                    skipped.append((email_id, str(error)))
                    continue
                try:
                    document = render_message_document(raw, sanitizer, template).encode("utf-8")
                except SanitizerUnavailable:
                    raise
                except Exception as error:
                    skipped.append((email_id, str(error) or type(error).__name__))
                    continue
                exported += 1
                (temporary / f"{exported:06d}.html").write_bytes(document)
            if exported:
                _run_renderer(node, str(temporary), str(exported), timeout=_RENDER_SECONDS * (exported + 1))
            files = [temporary / f"{index:06d}.pdf" for index in range(1, exported + 1)]
            for path in files:
                with path.open("rb") as source:
                    if source.read(5) != b"%PDF-":
                        raise OSError("PDF renderer returned an invalid document")
            # mkdir is exclusive, including against an output appearing mid-export.
            output.mkdir(mode=0o700)
            published = []
            try:
                for path in files:
                    destination = output / path.name
                    _publish_file(path, destination)
                    published.append(destination)
            except BaseException:
                for path in published:
                    path.unlink()
                # Do not recursively remove unrelated files another writer added.
                try:
                    output.rmdir()
                except OSError:
                    pass
                raise
    finally:
        sanitizer.stop()
    return exported, skipped, undated
