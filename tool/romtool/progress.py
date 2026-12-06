"""A single rewriting progress line for the operations that take a while.

The line repaints itself from a daemon thread, so an operation that prints nothing
for minutes (lpmake on a 9 GiB super, mke2fs over a large tree) still shows the
elapsed time. Everything here is silent when stdout is not a TTY (pipes,
redirected logs, pytest), so a captured run keeps its plain text output.
"""

from __future__ import annotations

import sys
import threading
import time

BAR_WIDTH = 24
DETAIL_WIDTH = 34
MIN_INTERVAL = 0.1
TICK = 0.5
LOCK = threading.Lock()
ACTIVE: "Progress | None" = None  # the bar that owns the console line, if any


def live() -> bool:
    """True when we own a console that can be rewritten in place."""
    try:
        return sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def clear_line() -> None:
    """Blank the live bar so a log message starts on a line of its own."""
    with LOCK:
        bar = ACTIVE
        if bar is None or not bar.live or not bar.painted:
            return
        sys.stdout.write("\r" + " " * bar.painted + "\r")
        sys.stdout.flush()
        bar.painted = 0


class Progress:
    """label [####----]  42% 17/41 个镜像 detail 12s

    total may be 0 for operations of unknown length; the bar then shows no
    percentage, but the elapsed seconds keep counting.
    """

    def __init__(self, label: str, total: float = 0, unit: str = "") -> None:
        self.label = label
        self.total = float(total)
        self.unit = unit
        self.done = 0.0
        self.detail = ""
        self.live = live()
        self.started = time.monotonic()
        self.painted = 0  # columns currently occupied on the console line
        self._next_at = 0.0
        self._stop = threading.Event()
        self._ticker: threading.Thread | None = None
        if self.live:
            self._ticker = threading.Thread(target=self._tick, name="romtool-progress", daemon=True)
            self._ticker.start()

    def _tick(self) -> None:
        while not self._stop.wait(TICK):
            self.update(force=True)

    def update(self, done: float | None = None, detail: str = "", force: bool = False) -> None:
        global ACTIVE
        if done is not None:
            self.done = float(done)
        if detail:
            self.detail = detail
        if not self.live:
            return
        now = time.monotonic()
        finished = self.total > 0 and self.done >= self.total
        if not force and not finished and now < self._next_at:
            return
        self._next_at = now + MIN_INTERVAL
        if self.total > 0:
            ratio = min(self.done / self.total, 1.0)
            filled = int(ratio * BAR_WIDTH)
            text = f"\r{self.label} [{'#' * filled}{'-' * (BAR_WIDTH - filled)}] {ratio * 100:3.0f}%"
        else:
            text = f"\r{self.label} ..."
        if self.unit:
            text += f" {self.done:g}/{self.total:g} {self.unit}"
        if self.detail:
            short = self.detail if len(self.detail) <= DETAIL_WIDTH else self.detail[: DETAIL_WIDTH - 3] + "..."
            text += f" {short}"
        elapsed = now - self.started
        if elapsed >= 1.0:
            text += f" {elapsed:.0f}s"
        with LOCK:
            sys.stdout.write(text + "  " + " " * max(0, self.painted - len(text) - 2))
            sys.stdout.flush()
            self.painted = len(text) + 2
            ACTIVE = self

    def step(self, detail: str = "") -> None:
        self.done += 1
        self.update(detail=detail)

    def close(self, detail: str = "") -> None:
        """Stop repainting, paint the state we reached, and move to the next line."""
        global ACTIVE
        self._stop.set()
        if self._ticker is not None:
            self._ticker.join(timeout=1.0)
            self._ticker = None
        self.update(detail=detail, force=True)
        with LOCK:
            if ACTIVE is self:
                ACTIVE = None
            if self.live and self.painted:
                sys.stdout.write("\n")
                sys.stdout.flush()
            self.painted = 0
