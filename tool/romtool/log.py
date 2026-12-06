"""Console + file logging. File log is the support artifact users attach to bug reports."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from .progress import clear_line

_configured = False


def prepare_streams() -> None:
    """Pin stdout/stderr to UTF-8: our messages are Chinese and argparse prints early."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass


class _ConsoleHandler(logging.StreamHandler):
    """Wipes a live progress line first, so messages never ride on top of it."""

    def emit(self, record: logging.LogRecord) -> None:
        clear_line()
        super().emit(record)


def setup(log_dir: Path | None = None, verbose: bool = False) -> logging.Logger:
    global _configured
    log = logging.getLogger("romtool")
    if _configured:
        return log
    log.setLevel(logging.DEBUG)
    log.propagate = False
    prepare_streams()

    console = _ConsoleHandler(sys.stdout)
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(console)

    if log_dir is not None:
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            from datetime import datetime

            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            fh = logging.FileHandler(log_dir / f"{stamp}.log", encoding="utf-8")
            fh.setLevel(logging.DEBUG)
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            log.addHandler(fh)
        except OSError:
            pass
    _configured = True
    return log


def get() -> logging.Logger:
    return setup()
