"""Simulation job parameters and results (openspec kicad-simulations, D2, D3)."""
from __future__ import annotations

import json

import pytest

from rftools_kicad import simulations as S
from rftools_kicad.stackup import layer_model
from tests.support import golden_case

MM = 1e-3


def g1():
    return layer_model(golden_case("G1")["stackup"])


def g2():
    case = golden_case("G2")
    return layer_model(case["stackup"]).with_planes(case["planes"])


# ── The field solver's cross-section ─────────────────────────────────────────

def test_a_microstrip_is_the_plies_to_its_plane_with_the_trace_on_top():
    job = S.field_solver_params(g1(), "F.Cu", width_mm=2.797, target_ohm=50)
    p = job.params
    assert p["solveMode"] == "solve" and p["planes"] == "bottom"
    assert p["solveFor"] == {"parameter": "width", "target": 50.0}
    [signal] = p["conductors"]
    assert signal["boundary"] == len(p["layers"]) and signal["width"] == pytest.approx(2.797 * MM)
    assert p["frequencies"] == [1e9] and p["designFrequency"] == 1e9
    assert "mask" not in p


def test_the_mask_is_the_stackups_when_outer_layers_are_under_it():
    job = S.field_solver_params(g1(), "F.Cu", width_mm=2.797, target_ohm=50, mask=True)
    mask = job.params.get("mask")
    if mask is None:
        assert any("no solder mask" in n for n in job.notes)
    else:
        assert mask["overTrace"] == mask["overSubstrate"] > 0 and mask["er"] > 1


def test_a_stripline_presses_its_copper_into_the_prepreg_beside_it():
    job = S.field_solver_params(g2(), "In2.Cu", width_mm=0.15, target_ohm=57.3)
    p = job.params
    assert p["planes"] == "both"
    layers, boundary = p["layers"], p["conductors"][0]["boundary"]
    # In2.Cu has the core above and the prepregs below: solved turned over, the
    # 2116 prepreg (115 µm) gains the trace's 17.5 µm of copper.
    assert layers[boundary]["thickness"] == pytest.approx((115 + 17.5) * 1e-6)
    assert layers[0]["er"] == 4.6
    assert not any("prepreg" in n for n in job.notes)


def test_without_ply_types_the_copper_goes_into_the_thinner_ply_and_says_so():
    stackup = json.loads(json.dumps(golden_case("G2")["stackup"]))
    for entry in stackup["layers"]:
        for sub in entry.get("sublayers") or ():
            sub["material"] = "FR4"
    model = layer_model(stackup).with_planes(golden_case("G2")["planes"])
    job = S.field_solver_params(model, "In2.Cu", width_mm=0.15, target_ohm=57.3)
    assert any("thinner one" in n for n in job.notes)


def test_a_pair_solves_its_spacing_with_two_traces():
    job = S.field_solver_params(g1(), "F.Cu", width_mm=1.5, target_ohm=100, gap_mm=0.5)
    signals = [c for c in job.params["conductors"] if c["role"] == "signal"]
    assert len(signals) == 2 and signals[1]["x"] == pytest.approx(2.0 * MM)
    assert job.params["solveFor"] == {"parameter": "spacing", "target": 100.0}


def test_a_coplanar_gap_adds_grounds_on_an_outer_layer():
    job = S.field_solver_params(g1(), "F.Cu", width_mm=0.3, target_ohm=50, cpw_gap_mm=0.2)
    left, signal, right = job.params["conductors"]
    assert (left["role"], right["role"]) == ("ground", "ground")
    assert right["x"] - (signal["x"] + signal["width"]) == pytest.approx(0.2 * MM)
    assert left["width"] == pytest.approx(1.5 * MM)  # max(5 × 0.3 mm, 1 mm)


def test_the_rise_time_sets_the_design_frequency():
    assert S.design_frequency(None) == 1e9
    assert S.design_frequency(0.1) == pytest.approx(3.5e9)
    assert S.design_frequency(1e-6) == 1e11


def test_no_name_goes_into_the_job():
    job = S.field_solver_params(g2(), "In2.Cu", width_mm=0.15, target_ohm=57.3)
    text = json.dumps(job.params)
    for name in ("In2.Cu", "In1.Cu", "F.Cu", "prepreg", "core", "FR4", "dielectric"):
        assert name not in text


# ── Reading the field solver ─────────────────────────────────────────────────

def test_a_single_line_result_reads_width_impedance_eps_and_loss():
    job = S.field_solver_params(g1(), "F.Cu", width_mm=2.797, target_ohm=50)
    result = {"solveFor": {"value": 0.0027945, "achieved": 50.0, "reachable": 1},
              "single": [{"freqHz": 1e9, "epsEff": 3.367, "alphaTotal": 0.38}],
              "uncertainty": 0.0009}
    read = S.read_field_solver(result, job)
    assert read.value_mm == pytest.approx(2.7945) and read.achieved_ohm == 50.0
    assert read.loss_db_per_m == pytest.approx(0.38 * 8.685889638)
    assert read.reachable and read.cpw_gap_mm is None


def test_a_coplanar_solve_reports_the_gap_it_ended_with():
    job = S.field_solver_params(g1(), "F.Cu", width_mm=0.3, target_ohm=50, cpw_gap_mm=0.2)
    read = S.read_field_solver({"solveFor": {"value": 0.00034, "achieved": 50, "reachable": 1},
                                "single": [{}]}, job)
    assert read.cpw_gap_mm == pytest.approx(0.2 - 0.02)


def test_a_pair_reads_its_odd_mode():
    job = S.field_solver_params(g1(), "F.Cu", width_mm=1.5, target_ohm=100, gap_mm=0.5)
    read = S.read_field_solver({"solveFor": {"value": 0.00066, "achieved": 100, "reachable": 1},
                                "pair": [{"epsEffOdd": 2.9, "alphaTotalOdd": 0.5}]}, job)
    assert read.eps_eff == 2.9 and read.value_mm == pytest.approx(0.66)


def test_an_unreachable_target_says_so():
    job = S.field_solver_params(g1(), "F.Cu", width_mm=2.797, target_ohm=5)
    read = S.read_field_solver({"solveFor": {"value": 0.05, "achieved": 9.1, "reachable": 0},
                                "single": [{}]}, job)
    assert not read.reachable and any("nearest" in n for n in read.notes)


def test_the_recorded_g1_figure_is_the_plugins_own_cross_section():
    """golden/field-solver.json was made from these parameters (D7)."""
    from tests.support import ROOT

    recorded = json.loads((ROOT / "golden" / "field-solver.json").read_text())["G1"]
    job = S.field_solver_params(g1(), "F.Cu", width_mm=golden_case("G1")["solve"]["value"],
                                target_ohm=50)
    assert job.params == recorded["params"]


# ── Power delivery (D3) ──────────────────────────────────────────────────────

MMN = 1_000_000  # nm per mm
OUTLINE = (100 * MMN, 100 * MMN, 160 * MMN, 140 * MMN)


def four():
    from tests.support import four_layer

    return layer_model(four_layer())


def test_the_plane_pair_defaults_to_the_closest_and_follows_the_pour():
    model = layer_model(golden_case("G2")["stackup"])
    model = model.with_planes(model.copper_names)  # every copper layer a plane, chosen
    pairs = S.plane_pairs(model)
    assert len(pairs) == 5
    closest = min(pairs, key=lambda p: p[2])
    assert S.default_plane_pair(model) == closest[:2]
    # A pour on In4.Cu picks In4.Cu and its nearest neighbour.
    upper, lower = S.default_plane_pair(model, pour_layers=["In4.Cu"])
    assert "In4.Cu" in (upper, lower)


def test_two_planes_are_needed():
    model = layer_model(golden_case("G1")["stackup"]).with_planes(["B.Cu"])
    assert S.default_plane_pair(model) is None


def test_a_3v3_rail_gives_the_jobs_size_pair_port_and_target():
    model = four()
    job = S.pdn_params(model, outline_nm=OUTLINE, load_nm=(130 * MMN, 120 * MMN),
                       pair=("In1.Cu", "In2.Cu"), voltage_v=3.3, current_a=2, ripple_pct=5)
    p = job.params
    assert (p["boardWidth_mm"], p["boardLength_mm"]) == (60, 40)
    assert (p["portX_mm"], p["portY_mm"]) == (30, 20)
    assert p["targetImpedance_mohm"] == pytest.approx(82.5)
    assert p["boardThickness_mm"] == pytest.approx(1.04)  # the core between the planes
    assert p["dielectricEr"] == pytest.approx(4.6)
    text = json.dumps(p)
    assert "In1" not in text and "U1" not in text


@pytest.mark.parametrize("kwargs, words", [
    ({"load_nm": (200 * MMN, 120 * MMN)}, "outside the board"),
    ({"current_a": 0}, "needs a supply voltage"),
    ({"current_a": 5000}, "target impedance"),
    ({"outline_nm": (0, 0, 5 * MMN, 5 * MMN), "load_nm": (1 * MMN, 1 * MMN)}, "width"),
])
def test_a_board_the_model_cannot_take_is_named(kwargs, words):
    args = {"outline_nm": OUTLINE, "load_nm": (130 * MMN, 120 * MMN),
            "pair": ("In1.Cu", "In2.Cu"), "voltage_v": 3.3, "current_a": 2}
    args.update(kwargs)
    with pytest.raises(S.SimulationError, match=words):
        S.pdn_params(four(), **args)


def test_a_pdn_result_reads_the_capacitors_verdict_and_plot():
    job = S.pdn_params(four(), outline_nm=OUTLINE, load_nm=(130 * MMN, 120 * MMN),
                       pair=("In1.Cu", "In2.Cu"), voltage_v=3.3, current_a=2)
    result = {"optimizedCaps": [{"type": "1nF/0402", "count": 26}, {"type": "10nF/0402",
                                                                    "count": 0}],
              "summary": {"passes": False, "worstHz": 1.16e6, "worstViolationDb": 8.77,
                          "unreachable": [{"loHz": 1e6, "hiHz": 2e6}]},
              "freqHz": [1e3, 1e6, 1e9], "zPdnDb": [-40, -12.9, -20],
              "zTargetDb": [-21.7, -21.7, -21.7]}
    read = S.read_pdn(result, job)
    assert read.caps == ("26 × 1nF/0402",) and not read.passes
    assert read.worst_hz == 1.16e6 and S.hz_text(read.worst_hz) == "1.16 MHz"
    assert any("1 MHz to 2 MHz" in n for n in read.notes)
    svg = S.impedance_svg(read)
    assert svg.startswith("<svg") and 'class="z"' in svg and 'class="target"' in svg


# ── Reading the board for power delivery ─────────────────────────────────────

def test_footprints_put_ics_first_and_the_selection_is_read():
    from types import SimpleNamespace as NS

    from rftools_kicad import board_geometry as G

    def fp(ref, x, y):
        return NS(reference_field=NS(text=NS(value=ref)), position=NS(x=x, y=y))

    board = NS(get_footprints=lambda: [fp("C10", 1, 1), fp("U10", 2, 2), fp("U2", 3, 3),
                                       fp("R1", 4, 4)],
               get_selection=lambda: [NS(net=None), fp("U2", 3, 3)])
    assert [f.reference for f in G.footprints(board)] == ["U2", "U10", "C10", "R1"]
    assert G.selected_footprint(board) == "U2"


def test_the_outline_is_the_edge_cuts_bounding_box():
    from types import SimpleNamespace as NS

    from kipy.proto.board.board_types_pb2 import BoardLayer

    from rftools_kicad import board_geometry as G

    class BoardSegment(NS):
        pass

    edges = [BoardSegment(layer=BoardLayer.BL_Edge_Cuts) for _ in range(4)]
    silk = BoardSegment(layer=BoardLayer.BL_F_SilkS)
    boxes = [NS(pos=NS(x=100, y=100), size=NS(x=60, y=0)), NS(pos=NS(x=160, y=100),
             size=NS(x=0, y=40)), NS(pos=NS(x=100, y=140), size=NS(x=60, y=0)),
             NS(pos=NS(x=100, y=100), size=NS(x=0, y=40))]
    board = NS(get_shapes=lambda: edges + [silk], get_item_bounding_box=lambda items: boxes)
    assert G.outline(board) == ((100.0, 100.0, 160.0, 140.0), True)


def test_the_adjacency_guess_leaves_the_outer_layers_out_of_plane_pairs():
    stackup = json.loads(json.dumps(golden_case("G2")["stackup"]))
    for entry in stackup["layers"]:
        entry.pop("role", None)  # as KiCad gives it: no layer types
    model = layer_model(stackup)
    pairs = S.plane_pairs(model)
    assert all("F.Cu" not in p[:2] and "B.Cu" not in p[:2] for p in pairs)
    assert S.default_plane_pair(model) == ("In2.Cu", "In3.Cu")


def test_a_two_layer_guess_keeps_its_only_pair():
    model = layer_model(golden_case("G1")["stackup"])
    assert [p[:2] for p in S.plane_pairs(model)] == [("F.Cu", "B.Cu")]
