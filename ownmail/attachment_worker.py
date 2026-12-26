"""The process in which attachment_text.py reads attachments.

A request is a line of JSON and the attachment's bytes. The answer is lines of
JSON: a mark that reading starts, pieces of text as they are found, so that they
survive if this process dies, and then the reason why text is missing, if any.
"""

import io
import json
import os
import signal
import sys
import threading
import time
import zipfile

from lxml import etree

from ownmail.attachment_text import (
    DAMAGED,
    ENCRYPTED,
    HTML,
    MEMORY_EXIT,
    OFFICE,
    PACKAGE,
    TEXT,
    TOO_LARGE,
    TOO_SLOW,
)
from ownmail.parser import EmailParser, _decode_body, replace_surrogates

MAX_MEMORY = 1024 * 1024 * 1024
MAX_UNPACKED_BYTES = 128 * 1024 * 1024  # All XML of one Office file
MAX_MEMBERS = 10_000  # Files in one Office file
MAX_PAGES = 2_000
MAX_WALL_SECONDS = 60  # For a worker that waits instead of working
CHUNK = 64 * 1024

OFFICE_FOLDERS = ("word/", "xl/", "ppt/")
# Placeholder text of templates, which the document does not show
OFFICE_TEMPLATES = (
    "word/glossary/",
    "ppt/slideMasters/",
    "ppt/slideLayouts/",
    "ppt/notesMasters/",
    "ppt/handoutMasters/",
)


class Incomplete(Exception):
    """Reading stopped early. The text found so far counts."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Output:
    """Send text on in pieces, within the limits of a request."""

    def __init__(self, send, characters: int, seconds: float):
        self._send = send
        self._left = characters
        self._deadline = time.process_time() + seconds
        self._pieces = []
        self._size = 0

    def add(self, text: str) -> None:
        room = self._left - self._size
        self._pieces.append(text[:room])
        self._size += min(len(text), room)
        if len(text) > room:
            raise Incomplete(TOO_LARGE)
        if self._size > CHUNK:
            self.flush()

    def flush(self) -> None:
        if self._pieces:
            self._send({"text": replace_surrogates("".join(self._pieces))})
            self._left -= self._size
            self._pieces, self._size = [], 0

    def check_time(self) -> None:
        if time.process_time() > self._deadline:
            raise Incomplete(TOO_SLOW)


class _OfficeText:
    """Collect the text of one XML file while lxml reads it, without building a tree.

    Word, Excel and PowerPoint all keep text in elements named t.
    """

    # The second copy of a drawing for old programs, and Japanese reading aids
    SKIPPED = {"Fallback", "rPh"}
    BREAKS = {"p", "tab", "br", "cr", "si", "is"}

    def __init__(self, output: Output):
        self._output = output
        self._skipped_depth = 0
        self._in_text = False
        self._in_formula_text = False
        self._separate = True  # Before the next text, so that cells left out add nothing

    def doctype(self, *_declaration) -> None:
        raise Incomplete(DAMAGED)  # Office files have none, and it can define entities that expand

    def start(self, tag: str, attributes) -> None:
        name = tag.rpartition("}")[2]
        if self._skipped_depth or name in self.SKIPPED:
            self._skipped_depth += 1
        elif name in self.BREAKS:
            self._separate = True
        elif name == "c":  # Other cells hold numbers or point to shared text
            self._in_formula_text = attributes.get("t") == "str"
        elif name == "t" or (name == "v" and self._in_formula_text):
            self._in_text = True

    def end(self, tag: str) -> None:
        if self._skipped_depth:
            self._skipped_depth -= 1
            return
        name = tag.rpartition("}")[2]
        if name in ("t", "v"):
            self._in_text = False
        elif name == "c":
            self._in_formula_text = False
        if name in ("p", "v"):
            self._separate = True

    def data(self, text: str) -> None:
        if self._in_text and not self._skipped_depth:
            self._output.add(f"\n{text}" if self._separate else text)
            self._separate = False

    def close(self) -> None:
        pass


def is_office(data: bytes) -> bool:
    """Tell an Office file from other zip files with the same kind of table of contents, or with an Office file inside."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return any(name.startswith(OFFICE_FOLDERS) for name in archive.namelist())
    except (zipfile.BadZipFile, NotImplementedError, ValueError):
        return False


def read_office(data: bytes, output: Output) -> None:
    """Read the text of a Word, Excel or PowerPoint file. Macros and links are never followed."""
    if not data.startswith(b"PK"):
        raise Incomplete(ENCRYPTED if "EncryptedPackage".encode("utf-16-le") in data else DAMAGED)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        if len(members) > MAX_MEMBERS:
            raise Incomplete(TOO_LARGE)
        parts = [
            member
            for member in members
            if member.filename.startswith(OFFICE_FOLDERS)
            and member.filename.endswith(".xml")
            and not member.filename.startswith(OFFICE_TEMPLATES)
        ]
        damaged = not parts
        unpacked = 0
        for member in parts:
            if member.flag_bits & 1:
                raise Incomplete(ENCRYPTED)
            if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise Incomplete(DAMAGED)  # Office uses no other method, and Python unpacks others without a limit
            try:
                parser = etree.XMLParser(target=_OfficeText(output), no_network=True, huge_tree=False)
                with archive.open(member) as stream:
                    while chunk := stream.read(CHUNK):
                        unpacked += len(chunk)
                        if unpacked > MAX_UNPACKED_BYTES:
                            raise Incomplete(TOO_LARGE)
                        parser.feed(chunk)
                        output.check_time()
                parser.close()
            except (Incomplete, MemoryError):
                raise
            except Exception:
                damaged = True  # The other files can still be whole
    if damaged:
        raise Incomplete(DAMAGED)


def read_pdf(data: bytes, output: Output) -> None:
    """Read the text of a PDF. One without a password, or with an empty one, opens."""
    from pypdf import PdfReader

    document = PdfReader(io.BytesIO(data))
    if document.is_encrypted and not document.decrypt(""):
        raise Incomplete(ENCRYPTED)
    damaged = False
    for number, page in enumerate(document.pages):
        if number == MAX_PAGES:
            raise Incomplete(TOO_LARGE)
        try:
            text = page.extract_text()
        except MemoryError:
            raise
        except Exception:
            damaged = True
        else:
            output.add(text + "\n")
        output.flush()  # The next page can end this process
        output.check_time()
    if damaged:
        raise Incomplete(DAMAGED)


def read_text(data: bytes, output: Output, charset: str | None, is_html: bool) -> None:
    """Read a text or HTML file with the charset rules of message bodies."""
    text = _decode_body(data, charset, is_html=is_html)
    if "\0" in text[:1024]:  # Not a text file
        raise Incomplete(DAMAGED)
    output.add(EmailParser._extract_html_text(text)[1] if is_html else text)


def answer(request: dict, data: bytes, send) -> None:
    """Read one attachment, sending its text and then the reason if some is missing."""
    started = time.process_time()
    output = Output(send, request["characters"], request["seconds"])
    kind, reason = request["kind"], None
    try:
        if kind == OFFICE:
            read_office(data, output)
        elif kind == PACKAGE:
            if is_office(data):
                read_office(data, output)
        elif kind in (TEXT, HTML):
            read_text(data, output, request["charset"], kind == HTML)
        else:
            read_pdf(data, output)
    except Incomplete as error:
        reason = error.reason
    except MemoryError:
        raise
    except Exception:
        reason = DAMAGED
    output.flush()
    send({"reason": reason, "seconds": time.process_time() - started})


def _watch():  # pragma: no cover - ends the process it runs in
    """End this process when it takes too much memory or the command that started it is gone.

    Returns a function that checks the memory at once.
    """
    import resource

    parent = os.getppid()

    # macOS ignores the memory limits of setrlimit, so a thread watches the size
    def used() -> int:
        if sys.platform == "linux":  # Its ru_maxrss starts at the size of the parent
            with open("/proc/self/statm") as sizes:
                return int(sizes.read().split()[1]) * resource.getpagesize()
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss

    def check() -> None:
        if used() >= MAX_MEMORY or os.getppid() != parent:
            os._exit(MEMORY_EXIT)

    def watch() -> None:
        while True:
            check()
            time.sleep(0.05)

    threading.Thread(target=watch, daemon=True).start()
    return check


def main() -> None:  # pragma: no cover - runs in a process of its own
    """Answer requests until the other side closes the pipe."""
    source, sink = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr  # Only answers may reach the pipe

    def send(reply: dict) -> None:
        sink.write(json.dumps(reply).encode() + b"\n")
        sink.flush()

    # The default action of both signals ends the process, even inside a library
    timers = {signal.SIGPROF: signal.ITIMER_PROF, signal.SIGALRM: signal.ITIMER_REAL}
    for number in timers:
        signal.signal(number, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, timers)
    check = _watch()
    signal.alarm(0)  # The time limit for starting
    while line := source.readline():
        request = json.loads(line)
        data = source.read(request["size"])
        if len(data) < request["size"]:
            return
        check()  # What an earlier attachment did must not count against this one
        send({"started": time.process_time()})
        signal.setitimer(signal.ITIMER_PROF, request["seconds"] + request["extra_seconds"])
        signal.setitimer(signal.ITIMER_REAL, MAX_WALL_SECONDS)
        try:
            answer(request, data, send)
        except MemoryError:
            os._exit(MEMORY_EXIT)
        for timer in timers.values():
            signal.setitimer(timer, 0)
