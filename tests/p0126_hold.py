"""The child side of the P-0126 tests: hold a training child at a named point.

Installed in every Python process below a test by the ``sitecustomize.py``
that :func:`child_environment` writes, and active only in a training child. It
imports nothing but the standard library, so the child's own imports happen in
their own order. All control is by files in ``P0126_DIR``:

- ``children``: one line per child, ``<pid> <start time>``;
- ``events``: ``<pid> <what>`` for each heavy import, training call and hold;
- ``hold``: ``<point> <n> [stubborn]``: the n-th time a child reaches the
  point it writes ``<point>.reached`` and waits for ``<point>.release``. A
  stubborn hold also outlasts the first SIGTERM of a cancel;
- ``fail_from``: the n-th training call of a child and later ones raise.

The points are ``startup`` (before the launched module runs), ``pandas`` and
``lizyml`` (when the child begins to import them) and ``train`` (a
``lightgbm.train`` call).
"""

from __future__ import annotations

import os
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

DIR = "P0126_DIR"
CHILD_MODULES = (
    "lizystudio.services._child_entry",
    "lizystudio.services.subprocess_runner",
)
_MAX_HOLD = 120.0
_IMPORT_POINTS = ("pandas", "lizyml")

_SITECUSTOMIZE = """\
import importlib.util
spec = importlib.util.spec_from_file_location("p0126_hold", {path!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.install()
"""

_reached: Counter[str] = Counter()


def child_environment(tmp_path: Path) -> str:
    """A ``PYTHONPATH`` entry that installs this module in every child."""
    site_dir = tmp_path / "p0126_site"
    site_dir.mkdir(exist_ok=True)
    text = _SITECUSTOMIZE.format(path=str(Path(__file__).resolve()))
    (site_dir / "sitecustomize.py").write_text(text)
    return str(site_dir)


def start_time(pid: int) -> str:
    """The start time of *pid*: with the pid it names one process for good."""
    stat = Path(f"/proc/{pid}/stat").read_text()
    return stat.rpartition(")")[2].split()[19]


def install() -> None:
    if DIR not in os.environ or not any(m in sys.orig_argv for m in CHILD_MODULES):
        return
    _append("children", f"{os.getpid()} {start_time(os.getpid())}")
    point("startup")
    sys.meta_path.insert(0, _Finder())


def point(name: str) -> None:
    """Record that this child reached *name*, and hold it there if asked."""
    root = Path(os.environ[DIR])
    _reached[name] += 1
    _append("events", f"{os.getpid()} {name}")
    hold = root / "hold"
    asked = hold.read_text().split() if hold.exists() else []
    if asked[:2] != [name, str(_reached[name])]:
        return
    (root / f"{name}.reached").write_text(f"{os.getpid()} {start_time(os.getpid())}")
    deadline = time.monotonic() + _MAX_HOLD
    while not (root / f"{name}.release").exists():
        if time.monotonic() > deadline:
            msg = f"the test never released {name}"
            raise TimeoutError(msg)
        try:
            threading.Event().wait(0.02)  # releases the GIL
        except KeyboardInterrupt:
            if "stubborn" not in asked:
                raise


def _append(name: str, line: str) -> None:
    with open(Path(os.environ[DIR]) / name, "a", encoding="utf-8") as f:
        f.write(line + "\n")


class _Finder:
    """Reports the start of the heavy imports and wraps ``lightgbm.train``."""

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        if name in _IMPORT_POINTS:
            point(name)
        if name != "lightgbm":
            return None
        others = [f for f in sys.meta_path if f is not self]
        found = (f.find_spec(name, path, target) for f in others)
        spec = next(s for s in found if s is not None)
        loader: Any = spec.loader
        run_module = loader.exec_module

        def exec_module(module: Any) -> None:
            run_module(module)
            module.train = _spied(module.train)

        loader.exec_module = exec_module
        return spec


def _spied(real_train: Any) -> Any:
    def train(*args: Any, **kwargs: Any) -> Any:
        point("train")
        fail_from = Path(os.environ[DIR]) / "fail_from"
        if fail_from.exists() and _reached["train"] >= int(fail_from.read_text()):
            msg = "p0126 training failure"
            raise RuntimeError(msg)
        return real_train(*args, **kwargs)

    return train
