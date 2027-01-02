"""Tell whether someone is at the terminal, and make text from mail and servers safe to print there."""

import os
import re
import sys
import threading

UNATTENDED = "OWNMAIL_UNATTENDED"  # Set in the environment of a process that nobody watches

# Terminals obey the C0 and C1 control characters, such as ESC, that a subject
# or folder name can hold. The direction controls reorder the text around them,
# and U+2028 and U+2029 can break a line.
DIRECTION_CONTROLS = "\u202a-\u202e\u2066-\u2069"
_CONTROL = re.compile(f"[\x00-\x1f\x7f-\x9f\u2028\u2029{DIRECTION_CONTROLS}]")
_CONTROL_IN_LINES = re.compile(f"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029{DIRECTION_CONTROLS}]")


def at_terminal() -> bool:
    """Whether someone can answer a question.

    The server marks the downloads that it starts, because on Windows an empty input can pass for a terminal.
    """
    if UNATTENDED in os.environ:
        return False
    return bool(sys.stdin and sys.stdin.isatty() and threading.current_thread() is threading.main_thread())


def printable(value: object, multiline: bool = False) -> str:
    """The text of value with each control character replaced.

    Newlines, line separators and tabs become spaces, so a value cannot add lines of its own.
    With multiline True, for text such as an error message, newlines and tabs stay.
    """
    if multiline:
        return _CONTROL_IN_LINES.sub("\ufffd", str(value))
    return _CONTROL.sub(lambda match: " " if match[0] in "\t\n\r\u2028\u2029" else "\ufffd", str(value))
