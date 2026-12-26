"""Additional child-side P-0137 barriers, using P-0126's stubborn holds."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any


def install(hold: Any) -> None:
    if hold.DIR not in os.environ or not any(
        m in sys.orig_argv for m in hold.CHILD_MODULES
    ):
        return
    import optuna

    from lizystudio.services import _job_outcome_file

    original = _job_outcome_file.write_outcome

    def write(*args: Any, **kwargs: Any) -> None:
        hold.point("outcome-before")
        original(*args, **kwargs)
        hold.point("outcome-after")

    _job_outcome_file.write_outcome = write
    ask = optuna.Study.ask

    def held_ask(study: Any, *args: Any, **kwargs: Any) -> Any:
        storage = getattr(study._storage, "_backend", study._storage)
        (Path(os.environ[hold.DIR]) / "ask-storage").write_text(storage.url)
        hold.point("ask")
        return ask(study, *args, **kwargs)

    optuna.Study.ask = held_ask
