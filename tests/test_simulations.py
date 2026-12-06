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
