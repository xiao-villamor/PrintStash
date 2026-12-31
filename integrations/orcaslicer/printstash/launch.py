"""Start other programs: the user's browser, and OrcaSlicer to open a file.

Starting a program needs a permission that Orca can only ask for on its window thread.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

SECOND_WINDOW_AFTER = 12.0
"""Seconds. A copy of Orca that only hands a file over is gone long before."""


def in_background(work: Callable[[], object]) -> None:
    threading.Thread(target=work, name="printstash-task", daemon=True).start()


def open_in_browser(url: str) -> bool:
    """False without a browser, or when the user did not allow it."""
    environment = {k: v for k, v in os.environ.items() if k != "LD_LIBRARY_PATH"}
    try:
        browser = subprocess.Popen(
            ("xdg-open", url),
            env=environment,
            start_new_session=True,
        )
    except OSError:
        return False
    in_background(browser.wait)
    return True


def own_program() -> str:
    """``sys.executable`` is the Python inside Orca, not Orca."""
    if sys.platform == "win32":
        import ctypes

        name = ctypes.create_unicode_buffer(32768)
        ctypes.windll.kernel32.GetModuleFileNameW(None, name, len(name))
        return name.value
    if sys.platform == "darwin":
        inside = Path(sys.executable).resolve()
        bundle = next((p for p in inside.parents if p.suffix == ".app"), None)
        return str(bundle or "OrcaSlicer")
    return os.readlink("/proc/self/exe")


def open_in_orca(file: Path, second_window: Callable[[], object]) -> None:
    """Open a file as a double click on it would.

    Plugins cannot add a part themselves. Orca started again with a file hands it to
    the window that is open. ``--single-instance`` asks for that whatever the user's
    preference; Orca only accepts it after ``--``.
    """
    program = own_program()
    command = (
        ("open", "-a", program, str(file))
        if sys.platform == "darwin"
        else (program, str(file), "--", "--single-instance")
    )
    started = subprocess.Popen(command, start_new_session=True)

    def watch() -> None:
        try:
            started.wait(SECOND_WINDOW_AFTER)
        except subprocess.TimeoutExpired:
            second_window()
            started.wait()

    in_background(watch)
