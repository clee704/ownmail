"""Quick checks for changes in Inbox while a message list is open.

One helper process stays signed in to every source with Active downloads. Each line
of its input asks for one check of all of them, and each line of its output is the
JSON list of the sources whose Inbox changed. The helper reads no message, changes
and saves nothing, and never opens a consent page. It ends when its input closes,
so it does not outlive the web server.
"""

import contextlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

from ownmail.child_process import module_command
from ownmail.config import get_sources, validate_config
from ownmail.yaml_util import load_yaml

INTERVAL = 10  # Seconds between checks
RETRY_DELAY = 60  # Seconds before the first retry; each later one waits twice as long
MAX_DELAY = 15 * 60  # Seconds between tries that keep failing
TIMEOUT = 10  # Seconds without any data from a mail server, and for signing out at the end
ANSWER_WAIT = 5  # Seconds before an answer leaves out the sources that are still being checked


def retry_delay(failures: int) -> int:
    """Seconds to wait after this many failures in a row."""
    return min(RETRY_DELAY * 2 ** (failures - 1), MAX_DELAY)


def checked_sources(config: dict) -> list[dict]:
    """List the sources to check. A config that downloads would refuse has none."""
    if validate_config(config):
        return []
    return [source for source in get_sources(config) if source.get("active_downloads")]


class InboxHelper:
    """The helper as the web server sees it."""

    def __init__(self, config_path: Path, report: Callable[["InboxHelper", list[str] | None], None]):
        """Start the helper. A thread passes each answer to report, and None when the helper has ended."""
        self._report = report
        self._process = subprocess.Popen(
            [*module_command("ownmail.inbox_checks"), str(config_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            # Ctrl-C is for the server, which then closes the input.
            start_new_session=os.name != "nt",
        )
        threading.Thread(target=self._listen, name="ownmail-inbox-checks", daemon=True).start()

    def ask(self) -> None:
        """Ask for a check. Raises OSError if the helper has ended."""
        self._process.stdin.write("\n")
        self._process.stdin.flush()

    def stop(self, *, at_once: bool) -> None:
        """Let the helper sign out and end, or end it at once in the middle of a check."""
        if at_once:
            self._process.kill()
        with contextlib.suppress(OSError):
            self._process.stdin.close()

    def _listen(self) -> None:
        with self._process.stdout as answers:
            for line in answers:
                self._report(self, json.loads(line))
        self._process.wait()
        self._report(self, None)


class _Source:
    """A signed-in source and what its Inbox was like at the last check."""

    def __init__(self, name: str, provider):
        self.name = name
        self._provider = provider
        self._signed_in = False
        self._position = None
        self._failures = 0
        self._retry_at = 0.0

    def changed(self) -> bool:
        """Check once, unless an earlier failure asks for a longer wait."""
        if time.monotonic() < self._retry_at:
            return False
        try:
            if not self._signed_in:
                self._provider.authenticate_saved()
                self._signed_in = True
            changed, self._position = self._provider.check_inbox(self._position)
        except Exception as error:
            self.close()
            self._failures += 1
            delay = retry_delay(self._failures)
            self._retry_at = time.monotonic() + delay
            # The message of the error could hold account details
            print(
                f"Quick check of '{self.name}' failed ({type(error).__name__}). Next try in {delay} seconds.",
                file=sys.stderr,
                flush=True,
            )
            return False
        self._failures = 0
        return changed

    def close(self) -> None:
        self._signed_in = False
        with contextlib.suppress(Exception):
            self._provider.close()


def _provider(source: dict, keychain):
    if source["type"] == "gmail_api":
        from ownmail.providers.gmail import GmailProvider

        return GmailProvider(source["account"], keychain, source_name=source["name"])
    from ownmail.providers.imap import DEFAULT_PORT, GMAIL_IMAP_HOST, ImapProvider

    return ImapProvider(
        source["account"],
        keychain,
        host=source.get("host", GMAIL_IMAP_HOST),
        port=source.get("port", DEFAULT_PORT),
        source_name=source["name"],
    )


def answer_requests(sources: list[_Source], requests, answers) -> None:
    """Check all sources side by side for each request line.

    The next answer carries the result of a source that takes too long for this one.
    """
    checks = {}

    def finished() -> set[_Source]:
        done = [source for source in checks if checks[source].done()]
        return {source for source in done if checks.pop(source).result()}

    with ThreadPoolExecutor(max_workers=len(sources) or 1) as pool:
        for _ in requests:
            changed = finished()
            for source in sources:
                if source not in checks:
                    checks[source] = pool.submit(source.changed)
            wait(checks.values(), timeout=ANSWER_WAIT)
            changed |= finished()
            print(json.dumps([source.name for source in sources if source in changed]), file=answers, flush=True)
        wait(checks.values())  # A sign-out must not share the connection with a check
        list(pool.map(_Source.close, sources))


def _requests():
    """Read the requests, then let no mail server hold up the end of the process for long."""
    yield from sys.stdin
    limit = threading.Timer(TIMEOUT, os._exit, (0,))
    limit.daemon = True
    limit.start()


def main() -> None:
    from ownmail.credential_file import use_credential_file
    from ownmail.keychain import KeychainStorage

    config = load_yaml(sys.argv[1])
    if config.get("credential_store") == "file":
        use_credential_file()
    socket.setdefaulttimeout(TIMEOUT)
    keychain = KeychainStorage()
    sources = [_Source(source["name"], _provider(source, keychain)) for source in checked_sources(config)]
    # The output carries answers only; signing in prints to it otherwise
    with open(os.devnull, "w", encoding="utf-8") as nothing, contextlib.redirect_stdout(nothing):
        answer_requests(sources, _requests(), sys.__stdout__)


if __name__ == "__main__":
    main()
