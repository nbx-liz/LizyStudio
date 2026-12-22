"""The training child's ``python -m`` entry: it ends with its server (P-0126).

With ``--exit-with-parent`` the child's stdin is a pipe whose write end only
the server holds, and to which nothing is written. However the server ends,
the OS closes that end and the child reads EOF. The watch starts before the
heavy imports, so this module imports nothing but the standard library until
then.
"""

from __future__ import annotations

import os
import select
import sys
import threading

MODULE = "lizystudio.services._child_entry"
EXIT_WITH_PARENT = "--exit-with-parent"
#: Not 0, so that no such end is taken for a finished run.
_PARENT_GONE = 1
_STDIN = 0


def _exit_at_eof() -> None:
    """Block until EOF on stdin, then end the process at once.

    It logs nothing: a held log lock or a stuck write would keep the child
    alive. The raw fd is read, because a daemon thread that holds the lock of
    ``sys.stdin`` can abort the interpreter's normal shutdown.
    """
    try:
        while os.read(_STDIN, 4096):
            pass
    finally:
        # A stdin that cannot be read cannot be watched either.
        os._exit(_PARENT_GONE)


def _watch_parent() -> None:
    # ``select`` takes only sockets on Windows; there the thread sees the EOF.
    if sys.platform != "win32":
        ready, _, _ = select.select([_STDIN], [], [], 0)
        if ready and not os.read(_STDIN, 4096):
            os._exit(_PARENT_GONE)
    threading.Thread(target=_exit_at_eof, name="parent-watch", daemon=True).start()


def main(argv: list[str]) -> None:
    if argv[:1] == [EXIT_WITH_PARENT]:
        _watch_parent()
        argv = argv[1:]
    if len(argv) != 2:  # noqa: PLR2004
        print(
            f"Usage: {MODULE} [{EXIT_WITH_PARENT}] <args.json> <progress.jsonl>",
            file=sys.stderr,
        )
        sys.exit(1)
    from lizystudio.services.subprocess_runner import _child_main

    _child_main(*argv)


if __name__ == "__main__":
    main(sys.argv[1:])
