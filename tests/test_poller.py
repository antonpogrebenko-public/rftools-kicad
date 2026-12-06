"""The simulation poller: due polls only, off the UI thread, one at a time, never blocking
(openspec kicad-simulations, D4)."""
from __future__ import annotations

from rftools_kicad.poller import Poller


class FakeState:
    def __init__(self, interval=2.0, targets=(("k", "j"),), reads=None, stall=False):
        self.interval, self.targets = interval, list(targets)
        self.reads = reads if reads is not None else [("k", {"status": "processing"}, None,
                                                       None)]
        self.applied, self.read_calls, self.stall = [], 0, stall

    def sim_poll_interval(self):
        return self.interval

    def sim_poll_targets(self):
        return self.targets

    def sim_read(self, targets):
        self.read_calls += 1
        if self.stall:
            raise TimeoutError("network stalled")
        return self.reads

    def sim_apply(self, reads):
        self.applied.append(reads)
        return [r[0] for r in reads]


def make(state, now):
    threads, posted, redrawn = [], [], []
    poller = Poller(state, redrawn.append, call_after=lambda f, *a: posted.append((f, a)),
                    start_thread=threads.append, clock=lambda: now[0])
    return poller, threads, posted, redrawn


def test_a_poll_runs_off_the_ui_thread_and_redraws_what_changed():
    now = [100.0]
    state = FakeState()
    poller, threads, posted, redrawn = make(state, now)
    poller.tick()
    assert len(threads) == 1 and state.read_calls == 0  # nothing read on the UI thread
    threads[0]()  # the worker
    assert state.read_calls == 1 and redrawn == []
    f, args = posted[0]
    f(*args)  # back on the UI thread
    assert redrawn == [["k"]]


def test_one_poll_at_a_time_and_only_when_due():
    now = [100.0]
    state = FakeState()
    poller, threads, posted, _ = make(state, now)
    poller.tick()
    poller.tick()  # in flight: skipped
    assert len(threads) == 1
    threads[0]()
    posted[0][0](*posted[0][1])
    now[0] += 1.0
    poller.tick()  # not yet due (2 s)
    assert len(threads) == 1
    now[0] += 1.5
    poller.tick()
    assert len(threads) == 2


def test_a_stalled_network_costs_a_poll_not_the_window():
    now = [0.0]
    state = FakeState(stall=True)
    poller, threads, posted, redrawn = make(state, now)
    poller.tick()
    threads[0]()
    posted[0][0](*posted[0][1])
    assert redrawn == [] and not poller.busy


def test_nothing_runs_without_a_running_simulation_or_after_close():
    now = [0.0]
    poller, threads, _, _ = make(FakeState(interval=0.0), now)
    poller.tick()
    assert threads == []
    state = FakeState()
    poller, threads, posted, redrawn = make(state, now)
    poller.tick()
    poller.close()
    threads[0]()
    posted[0][0](*posted[0][1])
    assert redrawn == [] and state.applied == []
