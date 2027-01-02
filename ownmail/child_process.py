"""Start parts of ownmail in processes of their own."""

import os
import sys


def module_command(module: str) -> list[str]:
    """Return the command that runs a module as python -m does, on the import path of this process.

    python -m would put the working folder first on that path, so a folder there
    named ownmail would replace the program. Python 3.10 has no option against that.
    """
    path = [os.path.abspath(entry) for entry in sys.path]
    code = (
        f"import sys; sys.path[:] = {path!r}; "
        f"import runpy; runpy.run_module({module!r}, run_name='__main__', alter_sys=True)"
    )
    return [sys.executable, "-c", code]
