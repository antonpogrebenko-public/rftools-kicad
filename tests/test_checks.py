"""The board check in the plugin: what is sent, how findings read, what is kept, and the
window's behaviour (openspec kicad-board-check; spec kicad-plugin/board-check)."""
from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

from rftools_kicad import checks as C
from rftools_kicad import dialog_logic as D
from rftools_kicad.api import Refusal
from rftools_kicad.client import QuotaError
from rftools_kicad.mapping import NetClassValues
from rftools_kicad.stackup import layer_model
from tests.support import (
    FakeClient,
    FakeKiCad,
    FakeProject,
    FakeServices,
    netclass_proto,
    two_layer,
)

MM = 1_000_000

Z50 = NetClassValues("Z50", track_width_nm=200_000, clearance_nm=200_000)
POWER = NetClassValues("Power2A", track_width_nm=500_000, clearance_nm=200_000)
CLK = NetClassValues("Clock", track_width_nm=200_000, clearance_nm=150_000)
CLASSES = [Z50, POWER, CLK]


def _layer(name):
    from kipy.proto.board.board_types_pb2 import BoardLayer

    return getattr(BoardLayer, "BL_" + name.replace(".", "_"))


class TrackBoard:
    """kicad-python's Board for the check: nets per class, tracks, vias, zones, selection."""

    def __init__(self, nets: dict, tracks=(), vias=(), zones=()):
        self.nets = nets  # class -> [net names]
        self.tracks = list(tracks)
        self.vias = list(vias)
        self.zones = list(zones)
        self.selected: list = []

    def get_nets(self, netclass_filter=None):
        return [NS(name=n) for n in self.nets.get(netclass_filter, [])]

    def get_tracks(self):
        return self.tracks

    def get_vias(self):
        return self.vias

    def get_zones(self):
        return self.zones

    def clear_selection(self):
        self.selected = []

    def add_to_selection(self, items):
        self.selected.extend(items)


def track(net, layer, x1, y1, x2, y2, width=0.2):
    return NS(net=NS(name=net), layer=_layer(layer), start=NS(x=x1 * MM, y=y1 * MM),
              end=NS(x=x2 * MM, y=y2 * MM), width=width * MM, tag=f"{net}:{x1},{y1}")


def board_with_problems() -> TrackBoard:
    """A narrow 2 A track, a clock beside an RF line at 0.15 mm for 38 mm."""
    return TrackBoard(
        {"Z50": ["RF1"], "Power2A": ["PWR"], "Clock": ["CLK"]},
        tracks=[
            track("RF1", "F.Cu", 10, 10, 48, 10),
            track("CLK", "F.Cu", 10, 10.35, 48, 10.35),
            track("PWR", "F.Cu", 10, 30, 70, 30, width=0.5),
        ],
    )


def state_for(tmp_path, board=None, client=None, classes=CLASSES, project=None):
    services = FakeServices(tmp_path, client=client or FakeClient(), board=board,
                            project=project)
    return D.DialogState(layer_model(two_layer()), classes, services)


# ── What is sent ─────────────────────────────────────────────────────────────

def test_the_check_list_follows_the_answers_and_the_board(tmp_path) -> None:
    state = state_for(tmp_path, board_with_problems())
    state.set_form("Z50", impedance_target="50")
    state.set_form("Power2A", current="2")
    state.set_answer("Power2A", voltage="5")
    plan = state.check_plan()
    kinds = sorted(c["kind"] for c in plan.checks)
    assert kinds == ["clearance", "crosstalk", "current", "impedance", "voltage-drop"]
    current = next(c for c in plan.checks if c["kind"] == "current")
    assert current["inputs"]["presentWidth"] == pytest.approx(0.5)
    crosstalk = next(c for c in plan.checks if c["kind"] == "crosstalk")
    assert crosstalk["inputs"]["spacing"] == pytest.approx(0.15)
    assert crosstalk["inputs"]["length"] == pytest.approx(38)
    assert crosstalk["inputs"]["riseNs"] == 1.0


def test_no_name_from_the_design_is_in_the_request(tmp_path) -> None:
    state = state_for(tmp_path, board_with_problems())
    state.set_form("Z50", impedance_target="50")
    state.set_form("Power2A", current="2")
    state.set_answer("Power2A", voltage="5")
    body = json.dumps(list(state.check_plan().checks))
    for name in ("Z50", "Power2A", "Clock", "RF1", "PWR", "CLK", "F.Cu", "rf-board"):
        assert name not in body
    assert all(c["id"].startswith("c") for c in state.check_plan().checks)


def test_a_class_with_a_current_but_no_voltage_asks_for_it(tmp_path) -> None:
    state = state_for(tmp_path, board_with_problems())
    state.set_form("Power2A", current="2")
    plan = state.check_plan()
    assert "current" in [c["kind"] for c in plan.checks]
    needs = {(m.netclass, m.kind, m.need) for m in plan.missing}
    assert ("Power2A", "clearance", "the supply voltage") in needs
    assert ("Power2A", "voltage-drop", "the supply voltage") in needs
    assert state.check_questions() == [("Power2A", "voltage", "Power2A: supply voltage (V)")]


def test_a_net_with_a_pour_is_not_given_a_voltage_drop(tmp_path) -> None:
    board = board_with_problems()
    board.zones.append(NS(net=NS(name="PWR")))
    state = state_for(tmp_path, board)
    state.set_form("Power2A", current="2")
    state.set_answer("Power2A", voltage="5")
    plan = state.check_plan()
    assert "voltage-drop" not in [c["kind"] for c in plan.checks]
    assert any("copper pour" in n for n in plan.notes)


def test_more_than_the_limit_says_how_many_were_left_out(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(C, "LIMIT", 2)
    state = state_for(tmp_path, board_with_problems())
    state.set_form("Z50", impedance_target="50")
    state.set_form("Power2A", current="2")
    state.set_answer("Power2A", voltage="5")
    plan = state.check_plan()
    assert len(plan.checks) == 2 and plan.left_out == 3


# ── The window ───────────────────────────────────────────────────────────────

def test_opening_the_plugin_makes_no_board_check(tmp_path) -> None:
    state = state_for(tmp_path, board_with_problems())
    assert [c for c in state.services.client.calls if c[0] == "board_check"] == []


def test_one_press_sends_one_request_and_keeps_its_findings(tmp_path) -> None:
    state = state_for(tmp_path, board_with_problems())
    state.set_form("Power2A", current="2")
    message = state.run_board_check()
    sent = [c for c in state.services.client.calls if c[0] == "board_check"]
    assert len(sent) == 1
    assert "nothing to fix" in message
    assert state.check_findings and not state.check_stale and state.check_date


def test_findings_come_worst_first(tmp_path) -> None:
    def answer(checks):
        verdicts = ["pass", "fail", "near", "not-checked", "fail"]
        margins = [0.5, -0.1, 0.05, None, -0.6]
        return [{"id": c["id"], "kind": c["kind"], "verdict": verdicts[i % 5],
                 "margin": margins[i % 5], "figure": {"value": 1}, "limit": {"value": 2},
                 "fix": None, "reason": "why" if verdicts[i % 5] == "not-checked" else None,
                 "notes": [], "results": []} for i, c in enumerate(checks)]
    state = state_for(tmp_path, board_with_problems(), client=FakeClient(board_check=answer))
    state.set_form("Z50", impedance_target="50")
    state.set_form("Power2A", current="2")
    state.set_answer("Power2A", voltage="5")
    state.run_board_check()
    verdicts = [f.verdict for f in state.check_findings]
    assert verdicts == ["fail", "fail", "near", "not-checked", "pass"]


def test_answers_are_kept_per_project(tmp_path) -> None:
    project = FakeProject(FakeKiCad([netclass_proto("Power2A", track=500000)]))
    state = state_for(tmp_path, board_with_problems(), project=project)
    state.set_answer("Power2A", voltage="5", rise_ns="0.5")
    again = state_for(tmp_path, board_with_problems(), project=project)
    assert again.forms["Power2A"].voltage == "5"
    assert again.forms["Power2A"].rise_ns == "0.5"


def test_the_last_check_is_shown_and_marked_when_the_board_changed(tmp_path) -> None:
    project = FakeProject(FakeKiCad([netclass_proto("Power2A", track=500000)]))
    state = state_for(tmp_path, board_with_problems(), project=project)
    state.set_form("Power2A", current="2")
    state.run_board_check()

    same = state_for(tmp_path, board_with_problems(), project=project)
    same.set_form("Power2A", current="2")
    same._load_last_check()
    assert same.check_findings and not same.check_stale

    widened = board_with_problems()
    widened.tracks[2].width = 0.8 * MM
    changed = state_for(tmp_path, widened, project=project)
    changed.set_form("Power2A", current="2")
    changed._load_last_check()
    assert changed.check_findings and changed.check_stale
    assert [c for c in changed.services.client.calls if c[0] == "board_check"] == []


def test_a_refusal_keeps_the_last_findings_and_says_why(tmp_path) -> None:
    client = FakeClient()
    state = state_for(tmp_path, board_with_problems(), client=client)
    state.set_form("Power2A", current="2")
    state.run_board_check()
    before = state.check_findings
    client.errors.append(QuotaError("The monthly allowance is spent.", reset_at="2027-01-01"))
    message = state.run_board_check()
    assert state.check_findings == before
    assert state.check_refusal is not None and message


def test_a_missing_endpoint_spends_nothing_and_says_so(tmp_path) -> None:
    from rftools_kicad.client import NotFound

    client = FakeClient()
    client.errors.append(NotFound("no such route", status_code=404))
    state = state_for(tmp_path, board_with_problems(), client=client)
    state.set_form("Power2A", current="2")
    message = state.run_board_check()
    assert "not available on rftools.io yet" in message


def test_nothing_to_check_says_what_to_enter(tmp_path) -> None:
    state = state_for(tmp_path, TrackBoard({}))
    message = state.run_board_check()
    assert message.startswith("Nothing to check yet")
    assert [c for c in state.services.client.calls if c[0] == "board_check"] == []


def _failing_current(checks):
    out = []
    for c in checks:
        if c["kind"] == "current":
            out.append({"id": c["id"], "kind": "current", "verdict": "fail", "margin": -0.4,
                        "figure": {"value": 0.5, "unit": "mm"},
                        "limit": {"value": 0.82, "unit": "mm", "method": "board"},
                        "fix": {"value": 0.82, "unit": "mm", "input": "trackWidth"},
                        "notes": [], "results": []})
        elif c["kind"] == "crosstalk":
            out.append({"id": c["id"], "kind": "crosstalk", "verdict": "fail", "margin": -0.07,
                        "figure": {"value": -27.8, "unit": "dB", "label": "next_dB"},
                        "limit": {"value": -30, "unit": "dB"},
                        "fix": {"value": 0.204, "unit": "mm", "input": "spacing"},
                        "notes": [], "results": []})
    return out


def test_show_on_board_selects_the_measured_tracks(tmp_path) -> None:
    board = board_with_problems()
    state = state_for(tmp_path, board, client=FakeClient(board_check=_failing_current))
    state.run_board_check()
    crosstalk = next(f for f in state.check_findings if f.kind == "crosstalk")
    message = state.show_on_board(crosstalk.id)
    assert {t.tag for t in board.selected} == {"RF1:10,10", "CLK:10,10.35"}
    assert message == "Selected 2 items in the PCB editor."
    assert crosstalk.write_field is None
    assert "re-route" in crosstalk.fix


def test_a_width_fix_goes_through_the_preview_and_says_tracks_keep_their_width(tmp_path) -> None:
    kicad = FakeKiCad([netclass_proto("Power2A", track=500000, clearance=200000)])
    project = FakeProject(kicad)
    board = board_with_problems()
    state = state_for(tmp_path, board, client=FakeClient(board_check=_failing_current),
                      project=project)
    state.set_form("Power2A", current="2")
    state.run_board_check()
    finding = next(f for f in state.check_findings if f.kind == "current")
    assert finding.write_field == "track_width" and finding.write_mm == pytest.approx(0.82)
    preview, why = state.check_preview(finding.id)
    assert why is None, why
    assert [(c.netclass, c.field, c.proposed_nm) for c in preview.changes] == [
        ("Power2A", "track_width", 820000)]
    assert any("Existing tracks keep their width" in n for n in preview.notes)


def test_a_class_already_wide_enough_points_to_its_narrow_tracks() -> None:
    target = C.Target("current", "Power2A", items=("neck",), present_mm=1.0, note="routed")
    finding = C._finding({"id": "c1", "kind": "current", "verdict": "fail",
                          "figure": {"value": 0.5}, "limit": {"value": 0.82, "method": "board"},
                          "fix": {"value": 0.82, "input": "trackWidth"}}, target)
    assert finding.write_field is None
    assert "Show them on the board" in finding.fix
    assert finding.items == ("neck",)


def test_a_pass_offers_no_fix() -> None:
    target = C.Target("clearance", "Mains", present_mm=1.5)
    finding = C._finding({"id": "c1", "kind": "clearance", "verdict": "pass",
                          "figure": {"value": 1.5}, "limit": {"value": 1.25},
                          "fix": {"value": 1.25, "input": "clearance"}}, target)
    assert finding.write_field is None and finding.fix == ""


def test_a_clearance_fix_writes_the_clearance() -> None:
    target = C.Target("clearance", "Mains", present_mm=0.2)
    finding = C._finding({"id": "c1", "kind": "clearance", "verdict": "fail",
                          "figure": {"value": 0.2}, "limit": {"value": 1.25, "condition": "B2"},
                          "fix": {"value": 1.25, "input": "clearance"}}, target)
    assert finding.write_field == "clearance" and finding.write_mm == 1.25


def test_a_not_checked_finding_says_why() -> None:
    target = C.Target("current", "Power2A")
    finding = C._finding({"id": "c1", "kind": "current", "verdict": "not-checked",
                          "reason": "The present track width must be positive."}, target)
    assert finding.title == ("Current capacity for Power2A not checked: The present track "
                             "width must be positive.")


def test_the_cost_line_states_one_call_and_what_is_left(tmp_path) -> None:
    state = state_for(tmp_path, board_with_problems())
    state.usage = {"remaining": 4, "allowance": 5, "resetAt": "2027-01-01T00:00:00+00:00"}
    assert state.check_cost_line() == "A board check uses 1 API call; 4 left (resets 2027-01-01)."


def test_kept_findings_round_trip_without_items() -> None:
    f = C.Finding("c1", "current", "fail", "Power2A", "title", "why", "fix", "track_width",
                  0.82, "ref", ("note",), ("item",))
    [back] = C.kept_findings({"findings": [f.kept()]})
    assert back.title == "title" and back.items == () and back.notes == ("note",)


def test_refusal_type_is_the_apis(tmp_path) -> None:
    assert Refusal  # the window shows refusals as the calculation step does


def test_the_unconnected_no_net_is_never_read() -> None:
    from rftools_kicad import board_geometry as G

    board = TrackBoard({"Default": ["", "GND"]},
                       tracks=[track("", "F.Cu", 0, 0, 20, 0),
                               track("GND", "F.Cu", 0, 0.3, 20, 0.3)])
    read = G.read_board(board, ["Default"], {"F.Cu": "F.Cu"})
    assert "" not in read.net_class
    assert [s.net for s in read.segments] == ["GND"]
