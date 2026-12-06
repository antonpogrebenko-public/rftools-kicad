"""Running simulations from the window state (openspec kicad-simulations, D4, D5)."""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from rftools_kicad import dialog_logic as D
from tests.support import FakeClient, FakeKiCad, FakeProject, netclass_proto
from tests.test_checks import MM, TrackBoard, board_with_problems, state_for

FS_DONE = {"status": "completed", "result": {
    "solveFor": {"value": 0.000318, "achieved": 50.01, "reachable": 1},
    "single": [{"freqHz": 1e9, "epsEff": 3.12, "alphaTotal": 0.47}], "uncertainty": 0.001}}


class PdnBoard(TrackBoard):
    """A board with an outline and footprints, for power delivery."""

    def __init__(self, *args, selected=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._selected = selected

    def get_shapes(self):
        from kipy.proto.board.board_types_pb2 import BoardLayer

        class BoardRectangle(NS):
            pass

        return [BoardRectangle(layer=BoardLayer.BL_Edge_Cuts)]

    def get_item_bounding_box(self, items):
        return [NS(pos=NS(x=0, y=0), size=NS(x=80 * MM, y=60 * MM))]

    def get_footprints(self):
        return [NS(reference_field=NS(text=NS(value="U1")), position=NS(x=40 * MM, y=30 * MM)),
                NS(reference_field=NS(text=NS(value="C3")), position=NS(x=10 * MM, y=10 * MM))]

    def get_selection(self):
        return [self._selected] if self._selected else []


def checked_state(tmp_path, script=None, project=None, board=None):
    client = FakeClient(job_script=script or {"impedance_field_solver": [
        {"status": "queued", "queuePosition": 3, "queueTotal": 5},
        {"status": "processing", "stage": "solving"}, FS_DONE]})
    state = state_for(tmp_path, board or board_with_problems(), client=client, project=project)
    state.set_form("Z50", impedance_target="50")
    state.run_board_check()
    finding = next(f for f in state.check_findings if f.kind == "impedance")
    key, job, field_name, why = state.fs_job(finding.id)
    assert why is None
    return state, client, key


def submits(client):
    return [c for c in client.calls if c[0] == "submit_job"]


def test_the_estimate_is_shown_and_nothing_is_submitted_before_confirming(tmp_path):
    state, client, key = checked_state(tmp_path)
    text, why = state.sim_estimate(key)
    assert why is None and text.startswith("1 API call · about 3 s")
    assert "shared free servers" in text
    assert submits(client) == []


def test_a_paid_plan_states_its_credits(tmp_path):
    state, client, key = checked_state(tmp_path)
    state.usage = {"tier": "pro", "remaining": 90}
    client.estimate_job = lambda t, p: {"turnaroundSeconds": {"estimate": 35}, "credits": 1}
    text, _ = state.sim_estimate(key)
    assert text == "1 API call + 1 credit · about 35 s."


def test_one_run_is_one_submit_and_polling_reads_it_to_its_result(tmp_path):
    state, client, key = checked_state(tmp_path)
    assert state.sim_start(key) == "Submitted."
    assert len(submits(client)) == 1
    body = submits(client)[0][1]
    assert body["jobType"] == "impedance_field_solver"
    assert body["params"]["solveFor"] == {"parameter": "width", "target": 50.0}
    state.sim_apply(state.sim_read(state.sim_poll_targets()))
    assert (state.sims[key]["queuePosition"], state.sims[key]["queueTotal"]) == (3, 5)
    state.sim_apply(state.sim_read(state.sim_poll_targets()))
    assert state.sims[key]["status"] == "processing"
    state.sim_apply(state.sim_read(state.sim_poll_targets()))
    summary = state.sims[key]["summary"]
    assert summary["value_mm"] == pytest.approx(0.318) and summary["achieved"] == 50.01
    assert state.sim_poll_targets() == []
    assert len(submits(client)) == 1


def test_polling_reads_only_unfinished_runs(tmp_path):
    state, client, key = checked_state(tmp_path)
    state.sim_start(key)
    state.sims["fs:Old:F.Cu:se"] = {"key": "fs:Old:F.Cu:se", "jobId": "x", "status": "completed"}
    assert [k for k, _ in state.sim_poll_targets()] == [key]


def test_cancel_keeps_the_run_and_a_reopened_plugin_shows_its_result(tmp_path):
    project = FakeProject(FakeKiCad([netclass_proto("Z50", track=200000)]))
    state, client, key = checked_state(tmp_path, project=project)
    state.sim_start(key)
    message = state.sim_cancel(key)
    assert "continues on rftools.io" in message and "spent" in message
    again = state_for(tmp_path, board_with_problems(), client=client, project=project)
    assert [k for k, _ in again.sim_poll_targets()] == [key]
    for _ in range(3):
        again.sim_apply(again.sim_read(again.sim_poll_targets()))
    assert again.sims[key]["summary"]["value_mm"] == pytest.approx(0.318)
    assert len(submits(client)) == 1


def test_a_changed_board_marks_the_result_old(tmp_path):
    project = FakeProject(FakeKiCad([netclass_proto("Z50", track=200000)]))
    state, client, key = checked_state(tmp_path, project=project)
    state.sim_start(key)
    assert not state.sim_stale(key)
    state.set_form("Z50", impedance_target="55")
    state.check_plan()
    assert state.sim_stale(key)


def test_an_expired_run_is_dropped_with_a_note(tmp_path):
    state, client, key = checked_state(tmp_path)
    state.sims[key] = {"key": key, "jobId": "gone", "status": "queued", "started": 0}
    state.sim_apply(state.sim_read(state.sim_poll_targets()))
    assert state.sims[key]["status"] == "expired" and "30 days" in state.sims[key]["error"]


def test_the_poll_interval_is_two_seconds_then_five(tmp_path, monkeypatch):
    state, client, key = checked_state(tmp_path)
    assert state.sim_poll_interval() == 0.0
    monkeypatch.setattr(D, "_clock", lambda: 1000.0)
    state.sim_start(key)
    assert state.sim_poll_interval() == 2.0
    monkeypatch.setattr(D, "_clock", lambda: 1031.0)
    assert state.sim_poll_interval() == 5.0


def test_a_refused_run_says_why(tmp_path):
    from rftools_kicad.client import RateLimitError

    state, client, key = checked_state(tmp_path)
    client.errors.append(RateLimitError("rftools.io answered HTTP 429: x", status_code=429,
                                        pending=3, limit=3))
    message = state.sim_start(key)
    assert "at most 3" in message and state.sims[key]["status"] == "refused"


def test_a_solved_width_is_written_through_the_preview(tmp_path):
    kicad = FakeKiCad([netclass_proto("Z50", track=200000)])
    state, client, key = checked_state(tmp_path, project=FakeProject(kicad))
    state.sim_start(key)
    for _ in range(3):
        state.sim_apply(state.sim_read(state.sim_poll_targets()))
    preview, why = state.sim_preview(key)
    assert why is None
    assert [(c.netclass, c.field, c.proposed_nm) for c in preview.changes] == [
        ("Z50", "track_width", 318000)]


# ── Power delivery ───────────────────────────────────────────────────────────

def pdn_state(tmp_path, selected=None):
    board = PdnBoard({"Z50": ["RF1"], "Power2A": ["PWR"], "Clock": ["CLK"]},
                     tracks=board_with_problems().tracks, selected=selected)
    client = FakeClient(job_script={"pdn_impedance": [{"status": "completed", "result": {
        "optimizedCaps": [{"type": "100nF/0402", "count": 4}],
        "summary": {"passes": True}, "freqHz": [1e3, 1e9], "zPdnDb": [-40, -30],
        "zTargetDb": [-25, -25]}}]})
    state = state_for(tmp_path, board, client=client)
    state.set_answer("Power2A", voltage="3.3")
    return state, client


def test_power_delivery_is_offered_for_rails_with_a_voltage(tmp_path):
    state, _ = pdn_state(tmp_path)
    assert state.pdn_classes() == [("Power2A", "")]


def test_power_delivery_asks_for_its_load_and_current(tmp_path):
    state, _ = pdn_state(tmp_path)
    assert "Choose Power2A's load" in state.pdn_job("Power2A")[2]
    state.set_load("Power2A", load="U1")
    assert "transient current" in state.pdn_job("Power2A")[2]
    state.set_load("Power2A", current="2")
    key, job, why = state.pdn_job("Power2A")
    assert why is None and key == "pdn:Power2A"
    assert (job.params["portX_mm"], job.params["portY_mm"]) == (40, 30)
    assert job.params["targetImpedance_mohm"] == pytest.approx(82.5)


def test_use_selection_takes_the_selected_footprint(tmp_path):
    selected = NS(reference_field=NS(text=NS(value="U1")))
    state, _ = pdn_state(tmp_path, selected=selected)
    assert state.use_selection("Power2A") == "U1 is Power2A's load."
    assert state.load_answer("Power2A", "load") == "U1"


def test_a_power_delivery_run_keeps_its_capacitors_and_plot(tmp_path):
    state, client = pdn_state(tmp_path)
    state.set_load("Power2A", load="U1", current="2")
    assert state.sim_start("pdn:Power2A") == "Submitted."
    state.sim_apply(state.sim_read(state.sim_poll_targets()))
    summary = state.sims["pdn:Power2A"]["summary"]
    assert summary["passes"] and summary["caps"] == ["4 × 100nF/0402"]
    assert summary["plot"].startswith("<svg")
    body = [c for c in client.calls if c[0] == "submit_job"][0][1]
    assert "U1" not in str(body) and "Power2A" not in str(body)
