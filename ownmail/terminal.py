"""Make text from mail and servers safe to print on a terminal."""

import re

# Terminals obey the C0 and C1 control characters, such as ESC, that a subject
# or folder name can hold.
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f]")
_CONTROL_IN_LINES = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def printable(value: object, multiline: bool = False) -> str:
    """The text of value with each control character replaced.

    Newlines and tabs become spaces, so a value cannot add lines of its own.
    With multiline True, for text such as an error message, they stay.
    """
    if multiline:
        return _CONTROL_IN_LINES.sub("\ufffd", str(value))
    return _CONTROL.sub(lambda match: " " if match[0] in "\t\n\r" else "\ufffd", str(value))
