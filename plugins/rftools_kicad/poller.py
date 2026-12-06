"""Polls the open project's running simulations without blocking the window
(openspec kicad-simulations, design D4).

A timer calls :meth:`Poller.tick` every second. When a poll is due (every 2 s for
a run's first 30 s, then every 5 s: ``DialogState.sim_poll_interval``) and none is
in flight, the reads (``GET /jobs/{id}``, never metered, 8 s timeout, no retries;
then a finished run's result) run on a worker thread, and their answers come back
to the UI thread through *call_after*, where ``DialogState.sim_apply`` updates the
state and *on_changed* redraws only the run panels that changed. A stalled network
costs a poll, never the window.

No wx here: the window passes ``wx.CallAfter`` and a thread starter, so the tests
drive it with plain functions.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

TICK_MS = 1000


def start_daemon(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="rftools-poll", daemon=True).start()


class Poller:
    def __init__(
        self,
        state: Any,
        on_changed: Callable[[list], None],
        *,
        call_after: Callable[..., None],
        start_thread: Callable[[Callable[[], None]], None] = start_daemon,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.state = state
        self.on_changed = on_changed
        self.call_after = call_after
        self.start_thread = start_thread
        self.clock = clock
        self.busy = False
        self.closed = False
        self._last = float("-inf")

    def tick(self, *_: Any) -> None:
        """One timer tick: start a poll if one is due and none is running."""
        if self.busy or self.closed:
            return
        interval = self.state.sim_poll_interval()
        if interval <= 0 or self.clock() - self._last < interval:
            return
        targets = self.state.sim_poll_targets()
        if not targets:
            return
        self.busy, self._last = True, self.clock()

        def work() -> None:
            try:
                reads = self.state.sim_read(targets)
            except Exception as exc:  # a read that fails is retried at the next poll
                log.info("A simulation status read failed (%s).", type(exc).__name__)
                reads = []
            self.call_after(self._done, reads)

        self.start_thread(work)

    def _done(self, reads: list) -> None:
        self.busy = False
        if self.closed:
            return
        changed = self.state.sim_apply(reads)
        if changed:
            self.on_changed(changed)

    def close(self) -> None:
        """The window is closing: an answer still in flight is dropped."""
        self.closed = True
