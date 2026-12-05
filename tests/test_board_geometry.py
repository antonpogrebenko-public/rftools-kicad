"""What the board check reads from tracks and vias (openspec kicad-board-check, D4)."""
from __future__ import annotations

import pytest

from rftools_kicad import board_geometry as G

MM = G.NM_PER_MM


def seg(net, layer, x1, y1, x2, y2, width=0.2, item=None):
    return G.Seg(net, layer, x1 * MM, y1 * MM, x2 * MM, y2 * MM, width * MM,
                 item or f"{net}@{x1},{y1}")


def board(segments=(), vias=(), zones=(), classes=None):
    nets = {s.net for s in segments} | {v.net for v in vias} | set(zones)
    return G.Board(tuple(segments), tuple(vias), frozenset(zones),
                   classes or {n: n.rstrip("0123456789_PN+-") or n for n in nets})


HEIGHTS = {"F.Cu": 0.2 * MM, "B.Cu": 0.2 * MM}


# ── Parallel runs ────────────────────────────────────────────────────────────

def test_two_parallel_tracks_give_their_edge_spacing_and_length() -> None:
    b = board([seg("CLK", "F.Cu", 0, 0, 38, 0), seg("SDA", "F.Cu", 0, 0.35, 38, 0.35)],
              classes={"CLK": "Clock", "SDA": "I2C"})
    net_runs, finished = G.parallel_runs(b, HEIGHTS)
    runs = G.runs_by_class(net_runs, b.net_class)
    run = runs[("Clock", "I2C")]
    assert finished
    assert run.spacing_nm == pytest.approx(0.15 * MM)
    assert run.length_nm == pytest.approx(38 * MM)
    assert run.layer == "F.Cu" and run.width_nm == pytest.approx(0.2 * MM)
    assert set(run.items) == {"CLK@0,0", "SDA@0,0.35"}


def test_tracks_at_an_angle_are_not_a_run() -> None:
    b = board([seg("A", "F.Cu", 0, 0, 20, 0), seg("B", "F.Cu", 0, 0.4, 20, 3)],
              classes={"A": "a", "B": "b"})
    assert G.runs_by_class(G.parallel_runs(b, HEIGHTS)[0], b.net_class) == {}


def test_inner_layers_are_not_scanned() -> None:
    b = board([seg("A", "In1.Cu", 0, 0, 20, 0), seg("B", "In1.Cu", 0, 0.35, 20, 0.35)],
              classes={"A": "a", "B": "b"})
    assert G.runs_by_class(G.parallel_runs(b, HEIGHTS)[0], b.net_class) == {}


def test_tracks_beyond_three_heights_are_not_a_run() -> None:
    b = board([seg("A", "F.Cu", 0, 0, 20, 0), seg("B", "F.Cu", 0, 1.0, 20, 1.0)],
              classes={"A": "a", "B": "b"})
    assert G.runs_by_class(G.parallel_runs(b, HEIGHTS)[0], b.net_class) == {}


def test_a_diff_pairs_own_halves_are_never_paired() -> None:
    b = board([seg("USB_P", "F.Cu", 0, 0, 20, 0), seg("USB_N", "F.Cu", 0, 0.3, 20, 0.3)],
              classes={"USB_P": "USB", "USB_N": "USB"})
    assert G.runs_by_class(G.parallel_runs(b, HEIGHTS)[0], b.net_class) == {}


def test_two_nets_of_one_class_are_paired_with_the_class_itself() -> None:
    b = board([seg("D0", "F.Cu", 0, 0, 20, 0), seg("D1", "F.Cu", 0, 0.3, 20, 0.3)],
              classes={"D0": "Bus", "D1": "Bus"})
    runs = G.runs_by_class(G.parallel_runs(b, HEIGHTS)[0], b.net_class)
    assert ("Bus", "Bus") in runs


def test_the_closest_net_pair_is_kept_per_class_pair() -> None:
    b = board([
        seg("A1", "F.Cu", 0, 0, 20, 0), seg("B1", "F.Cu", 0, 0.5, 20, 0.5),
        seg("A2", "F.Cu", 0, 10, 20, 10), seg("B2", "F.Cu", 0, 10.3, 20, 10.3),
    ], classes={"A1": "a", "A2": "a", "B1": "b", "B2": "b"})
    run = G.runs_by_class(G.parallel_runs(b, HEIGHTS)[0], b.net_class)[("a", "b")]
    assert run.nets == ("A2", "B2")
    assert run.spacing_nm == pytest.approx(0.1 * MM)


def test_a_run_split_into_segments_adds_up() -> None:
    b = board([seg("A", "F.Cu", 0, 0, 10, 0), seg("A", "F.Cu", 10, 0, 30, 0),
               seg("B", "F.Cu", 0, 0.35, 30, 0.35)], classes={"A": "a", "B": "b"})
    run = G.runs_by_class(G.parallel_runs(b, HEIGHTS)[0], b.net_class)[("a", "b")]
    assert run.length_nm == pytest.approx(30 * MM)


def test_the_scan_stops_at_its_budget() -> None:
    b = board([seg("A", "F.Cu", 0, 0, 20, 0), seg("B", "F.Cu", 0, 0.35, 20, 0.35)],
              classes={"A": "a", "B": "b"})
    ticks = iter(range(100))
    _, finished = G.parallel_runs(b, HEIGHTS, budget_s=0.5, clock=lambda: next(ticks))
    assert not finished


@pytest.mark.parametrize("a, b, paired", [
    ("USB_P", "USB_N", True), ("D+", "D-", True), ("CLKP", "CLKN", True),
    ("USB_P", "USB_P", False), ("USB_P", "ETH_N", False), ("P", "N", False),
])
def test_pairs_follow_kicads_suffix_rule(a, b, paired) -> None:
    assert G.is_pair(a, b) is paired


# ── Narrowest width ──────────────────────────────────────────────────────────

def test_the_narrowest_routed_track_of_a_class_and_its_items() -> None:
    b = board([seg("PWR", "F.Cu", 0, 0, 20, 0, width=0.5, item="wide"),
               seg("PWR", "F.Cu", 20, 0, 25, 0, width=0.3, item="neck"),
               seg("PWR", "F.Cu", 25, 0, 25.5, 0, width=0.1, item="stub")],
              classes={"PWR": "Power"})
    width, items = G.narrowest_widths(b)["Power"]
    assert width == pytest.approx(0.3 * MM)  # the 0.5 mm stub is under 1 mm long
    assert items == ("neck",)


# ── Via stubs ────────────────────────────────────────────────────────────────

SIX = {"layers": [
    {"type": "copper", "name": "F.Cu", "thicknessNm": 35_000},
    {"type": "dielectric", "sublayers": [{"thicknessNm": 200_000}]},
    {"type": "copper", "name": "In1.Cu", "thicknessNm": 35_000},
    {"type": "dielectric", "sublayers": [{"thicknessNm": 300_000}]},
    {"type": "copper", "name": "In2.Cu", "thicknessNm": 35_000},
    {"type": "dielectric", "sublayers": [{"thicknessNm": 400_000}]},
    {"type": "copper", "name": "In3.Cu", "thicknessNm": 35_000},
    {"type": "dielectric", "sublayers": [{"thicknessNm": 300_000}]},
    {"type": "copper", "name": "In4.Cu", "thicknessNm": 35_000},
    {"type": "dielectric", "sublayers": [{"thicknessNm": 200_000}]},
    {"type": "copper", "name": "B.Cu", "thicknessNm": 35_000},
]}


def test_copper_positions_come_from_the_real_thicknesses() -> None:
    z = G.copper_z(SIX)
    assert z["In2.Cu"] == (35_000 + 200_000 + 35_000 + 300_000, 35_000)
    assert z["B.Cu"][0] + z["B.Cu"][1] == 6 * 35_000 + 1_400_000


def test_a_through_via_leaving_on_in2_has_the_stub_down_to_b_cu() -> None:
    z = G.copper_z(SIX)
    via = G.Via("HS", 10 * MM, 0, 0.6 * MM, "F.Cu", "B.Cu", "via1")
    b = board([seg("HS", "F.Cu", 0, 0, 10, 0), seg("HS", "In2.Cu", 10, 0, 30, 0)], [via],
              classes={"HS": "Fast"})
    stub = G.via_stubs(b, z)["Fast"]
    bottom = z["B.Cu"][0] + z["B.Cu"][1]
    assert stub.stub_nm == pytest.approx(bottom - (z["In2.Cu"][0] + 35_000))
    assert stub.items == ("via1",)


def test_a_blind_via_measures_its_own_span() -> None:
    z = G.copper_z(SIX)
    via = G.Via("HS", 10 * MM, 0, 0.3 * MM, "F.Cu", "In2.Cu", "blind")
    b = board([seg("HS", "F.Cu", 0, 0, 10, 0), seg("HS", "In2.Cu", 10, 0, 30, 0)], [via],
              classes={"HS": "Fast"})
    assert G.via_stubs(b, z)["Fast"].stub_nm == 0


def test_a_via_with_no_track_is_skipped() -> None:
    z = G.copper_z(SIX)
    via = G.Via("HS", 50 * MM, 50 * MM, 0.6 * MM, "F.Cu", "B.Cu", "lonely")
    b = board([seg("HS", "F.Cu", 0, 0, 10, 0)], [via], classes={"HS": "Fast"})
    assert G.via_stubs(b, z) == {}


def test_vias_with_about_the_longest_stub_are_grouped() -> None:
    z = G.copper_z(SIX)
    v1 = G.Via("HS", 10 * MM, 0, 0.6 * MM, "F.Cu", "B.Cu", "v1")
    v2 = G.Via("HS", 30 * MM, 0, 0.6 * MM, "F.Cu", "B.Cu", "v2")
    b = board([seg("HS", "F.Cu", 0, 0, 10, 0), seg("HS", "In1.Cu", 10, 0, 30, 0),
               seg("HS", "F.Cu", 30, 0, 40, 0)], [v1, v2], classes={"HS": "Fast"})
    assert set(G.via_stubs(b, z)["Fast"].items) == {"v1", "v2"}


# ── Power nets ───────────────────────────────────────────────────────────────

def test_a_power_nets_effective_width_gives_its_series_resistance() -> None:
    b = board([seg("VBUS", "F.Cu", 0, 0, 30, 0, width=0.5),
               seg("VBUS", "F.Cu", 30, 0, 40, 0, width=0.25)], classes={"VBUS": "Power"})
    net = G.power_nets(b, ["Power"], {"F.Cu": 35_000})["VBUS"]
    assert net.length_nm == pytest.approx(40 * MM)
    # 30/0.5 + 10/0.25 = 100 squares·mm; 40 mm / 100 = 0.4 mm.
    assert net.effective_width_nm == pytest.approx(0.4 * MM)
    assert not net.pour


def test_a_net_with_a_zone_is_a_pour() -> None:
    b = board([seg("GNDA", "F.Cu", 0, 0, 10, 0)], zones=["GNDA", "VCC"],
              classes={"GNDA": "Power", "VCC": "Power"})
    nets = G.power_nets(b, ["Power"], {"F.Cu": 35_000})
    assert nets["GNDA"].pour and nets["VCC"].pour


def test_thinner_copper_on_another_layer_counts_as_narrower() -> None:
    b = board([seg("V", "F.Cu", 0, 0, 20, 0, width=0.4),
               seg("V", "B.Cu", 0, 0, 20, 0, width=0.4)], classes={"V": "Power"})
    net = G.power_nets(b, ["Power"], {"F.Cu": 35_000, "B.Cu": 17_500})["V"]
    # 20/0.4 + 20·2/0.4 = 150; 40/150 mm.
    assert net.effective_width_nm == pytest.approx(40 / 150 * MM)
