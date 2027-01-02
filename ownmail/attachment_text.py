"""Read the text of attachments for the search index.

Attachments are hostile input: a small file can keep a parser busy for hours or
fill the memory. A worker process therefore reads them (attachment_worker.py).
It limits itself, and its death costs only text of the attachment that caused it.
"""

import importlib.util
import json
import os
import signal
import subprocess
import sys
from collections import Counter
from contextlib import nullcontext
from pathlib import Path, PurePath

from ownmail.terminal import printable

TEXT, HTML, OFFICE, PDF = "text", "html", "office", "pdf"
PACKAGE = "package"  # A zip file that can be an Office file, although nothing declares it as one

DAMAGED, ENCRYPTED, TOO_LARGE, TOO_SLOW = "damaged", "encrypted", "too large", "too slow"
NOT_READ = "the attachment reader did not run"

MAX_BYTES = 32 * 1024 * 1024  # One attachment, decoded from the message
MAX_CHARACTERS = 500_000  # Text kept from one attachment
MAX_MESSAGE_CHARACTERS = 2_000_000
MAX_MESSAGE_SECONDS = 10  # Processor time for all attachments of one message
# The worker stops between pages or blocks of XML when that time is up. The system
# ends it if one page or block takes this much longer.
EXTRA_SECONDS = 5
NEW_WORKER_SECONDS = 0.5  # Charged at least for a file that ends the worker, or many could start one each
MAX_WORKER_READS = 500  # A new worker then frees what the libraries still hold
MAX_LISTED = 10
MEMORY_EXIT = 3  # Exit status of a worker that used too much memory

_KINDS = {
    "text/plain": TEXT,
    "text/csv": TEXT,
    "text/tab-separated-values": TEXT,
    "text/markdown": TEXT,
    "text/html": HTML,
    "application/xhtml+xml": HTML,
    "application/pdf": PDF,
    ".txt": TEXT,
    ".log": TEXT,
    ".csv": TEXT,
    ".tsv": TEXT,
    ".md": TEXT,
    ".htm": HTML,
    ".html": HTML,
    ".xhtml": HTML,
    ".pdf": PDF,
    **dict.fromkeys((".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".pptm"), OFFICE),
}
_OFFICE_TYPE = "application/vnd.openxmlformats-officedocument."
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# Skips the imports of the ownmail package itself, which take over a second
_START = """
import signal, sys, types
signal.alarm(60)
package = types.ModuleType("ownmail")
package.__path__ = [sys.argv[1]]
sys.modules["ownmail"] = package
sys.path[:] = sys.argv[2:]
from ownmail.attachment_worker import main
main()
"""


def kind_of(data: bytes, content_type: str, filename: str) -> str | None:
    """Return the supported format of an attachment, or None.

    The contents decide where they can, because a sender's type is often
    application/octet-stream or wrong.
    """
    if not data:
        return None
    kind = _KINDS.get(content_type) or _KINDS.get(PurePath(filename).suffix.lower())
    if content_type.startswith(_OFFICE_TYPE):
        kind = OFFICE
    # A PDF can have other bytes before its header, but a text can also mention one
    if data.startswith(b"%PDF-") or (b"%PDF-" in data[:1024] and kind not in (TEXT, HTML)):
        return PDF
    if data.startswith(_OLE):  # An older Office file, or the wrapper of an encrypted new one
        return OFFICE if "EncryptedPackage".encode("utf-16-le") in data else None
    if data.startswith(b"PK\x03\x04"):
        return OFFICE if kind == OFFICE else PACKAGE if b"[Content_Types].xml" in data else None
    return kind


class CommitFailed(BaseException):
    """Earlier messages of a batch could not be committed while a later one was parsed. The cause is the error.

    Not an Exception, because parsing and indexing skip a bad message, and this
    must end the batch: the earlier messages already count as done.
    """


class AttachmentReader:
    """Read attachment text for one operation, and report what was left out at its end.

    The worker starts with the first attachment that needs it.
    """

    def __init__(self, list_all: bool = False):
        self._list_all = list_all
        self._process = None
        self._interrupted = False
        self._reads = 0
        self._reasons = Counter()
        self._listed = []
        self._without_pdf_support = 0

    def __enter__(self) -> "AttachmentReader":
        return self

    def __exit__(self, *_error) -> None:
        self.finish()

    def interrupt(self) -> None:
        """Give up the message being read. A batch loop calls this from its Ctrl-C handler.

        The read then raises KeyboardInterrupt, so the message is not indexed
        without its contents and the next run takes it again.
        """
        self._interrupted = True
        if process := self._process:
            process.kill()

    def for_message(self, name: object, commit=None):
        """Return a function that parse_file calls with each supported attachment of one message.

        Args:
            name: Names the message in the report
            commit: Called before the first read, which can take long. Raises CommitFailed if it fails.
        """
        seconds, characters = MAX_MESSAGE_SECONDS, MAX_MESSAGE_CHARACTERS
        worker_starts = True

        def read(kind: str, data: bytes, filename: str, charset: str | None = None) -> str:
            nonlocal seconds, characters, commit, worker_starts
            if kind == PDF and importlib.util.find_spec("pypdf") is None:
                self._without_pdf_support += 1
                return ""
            text = ""
            if len(data) > MAX_BYTES or not characters:
                reason = TOO_LARGE
            elif not worker_starts:
                reason = NOT_READ
            elif seconds <= 0:
                reason = TOO_SLOW
            else:
                if commit:
                    try:
                        commit()
                    except Exception as error:
                        raise CommitFailed from error
                    commit = None
                request = {
                    "kind": kind,
                    "size": len(data),
                    "charset": charset,
                    "characters": min(characters, MAX_CHARACTERS),
                    "seconds": seconds,
                    "extra_seconds": EXTRA_SECONDS,
                }
                text, reason, used = self._ask(request, data)
                characters -= len(text)
                seconds -= used
                worker_starts = reason != NOT_READ
            if reason:
                self._reasons[reason] += 1
                if self._list_all or len(self._listed) < MAX_LISTED:
                    self._listed.append(f"{printable(name)}: {printable(filename)} ({reason})")
            return text

        return read

    def _ask(self, request: dict, data: bytes) -> tuple[str, str | None, float]:
        """Return the text the worker read, why it is incomplete, and the seconds it took."""
        pieces, started = [], None
        for _ in range(2):  # An old worker can die just before it takes the request
            try:
                process = self._worker()
                if self._interrupted:  # Ctrl-C came before there was a process to stop
                    raise KeyboardInterrupt
                process.stdin.write(json.dumps(request).encode() + b"\n")
                process.stdin.write(data)
                process.stdin.flush()
                for line in process.stdout:
                    reply = json.loads(line)
                    if "started" in reply:
                        started = reply["started"]
                    elif "text" in reply:
                        pieces.append(reply["text"])
                    elif self._interrupted:
                        raise KeyboardInterrupt
                    else:
                        return "".join(pieces), reply["reason"], reply["seconds"]
            except (OSError, ValueError):  # The worker died before the request or within a line
                pass
            reason, seconds = self._stop()
            if self._interrupted:
                raise KeyboardInterrupt
            if started is not None:
                used = MAX_MESSAGE_SECONDS if reason == TOO_SLOW else max(seconds - started, NEW_WORKER_SECONDS)
                return "".join(pieces), reason, used
        return "", NOT_READ, 0

    def _worker(self) -> subprocess.Popen:
        if self._reads == MAX_WORKER_READS or (self._process and self._process.poll() is not None):
            self._stop()
        self._reads += 1
        if self._process is None:
            if not hasattr(signal, "setitimer"):
                raise OSError("Attachments need process timers")  # Windows has none
            # Imported here because the worker imports this module and needs no credential libraries
            from ownmail.credential_file import helper_environment

            paths = [os.path.abspath(path) for path in sys.path]
            self._process = subprocess.Popen(
                [sys.executable, "-I", "-c", _START, str(Path(__file__).parent), *paths],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=helper_environment(),
                start_new_session=True,  # Ctrl-C reaches only the command, which decides what to do
            )
        return self._process

    def _stop(self) -> tuple[str, float]:
        """End the worker. Return what its death says about the attachment it was reading, and its processor time."""
        process, self._process, self._reads = self._process, None, 0
        if process is None:
            return NOT_READ, 0
        before = os.times()
        try:
            process.stdin.close()  # An idle worker ends here
        except OSError:
            pass
        try:
            status = process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            status = process.wait()
        process.stdout.close()
        after = os.times()  # The time of a process joins that of its parent's children when it is waited for
        seconds = after.children_user + after.children_system - before.children_user - before.children_system
        if status in (-signal.SIGPROF, -signal.SIGALRM):
            return TOO_SLOW, seconds
        if status in (MEMORY_EXIT, -signal.SIGKILL):  # Linux kills a process when memory runs out
            return TOO_LARGE, seconds
        return DAMAGED, seconds

    def finish(self) -> None:
        """Stop the worker and print which attachments search does not fully cover."""
        if self._process:
            self._stop()
        if self._reasons:
            counts = ", ".join(f"{count} {reason}" for reason, count in self._reasons.most_common())
            print(f"\n  Attachments that search covers only in part or not at all: {counts}")
            for line in self._listed:
                print(f"    {line}")
            if more := self._reasons.total() - len(self._listed):
                print(f"    ... and {more} more")
        if self._without_pdf_support:
            print(f"\n  Text of PDF attachments left out of search: {self._without_pdf_support}")
            print("  To include it, run: pip install 'ownmail[pdf-search]'")
        self._reasons, self._listed, self._without_pdf_support = Counter(), [], 0


def reader_or_new(reader: AttachmentReader | None):
    """Return a context with the caller's reader, or with a new one that reports when it ends."""
    return nullcontext(reader) if reader else AttachmentReader()
