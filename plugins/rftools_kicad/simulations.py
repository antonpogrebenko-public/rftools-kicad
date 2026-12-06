"""The simulations the board check offers, as job parameters and readable results
(openspec kicad-simulations; spec ``kicad-plugin/simulations``, design D2, D3).

- :func:`field_solver_params`: a class's cross-section on its layer, from the
  neutral stackup and the layer model, for ``impedance_field_solver`` in
  ``solve`` mode with ``solveFor``. Lengths are metres.
- :func:`read_field_solver`: the solved width or gap, the impedance reached,
  εeff, loss and the solver's uncertainty.
- :func:`pdn_params` and :func:`read_pdn`: the plane pair, the outline, the
  load and the target for ``pdn_impedance``, and what it recommends.

Only numbers and the tools' own enumerations go into a job: no net, class,
layer or footprint name (spec ``kicad-plugin/board-calculations``).
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

NM = 1e-9  # metres per nanometre
FIELD_SOLVER = "impedance_field_solver"
PDN = "pdn_impedance"

DEFAULT_FREQUENCY_HZ = 1e9
MIN_FREQUENCY_HZ, MAX_FREQUENCY_HZ = 1e6, 1e11
#: A loss tangent the stackup does not give (D2).
DEFAULT_TAN_D = 0.02
#: A coplanar line's grounds: max(5 × width, 1 mm) wide (D2).
CPW_GROUND_FACTOR, CPW_GROUND_MIN_M = 5.0, 1e-3


class SimulationError(ValueError):
    """The board cannot be put into this simulation; the message says why."""


@dataclass(frozen=True)
class Ply:
    thickness_m: float
    er: float
    tan_d: float | None
    kind: str | None  # "core", "prepreg" or None

    def layer(self) -> dict:
        return {"thickness": self.thickness_m, "er": self.er,
                "tanD": self.tan_d if self.tan_d is not None else DEFAULT_TAN_D}


@dataclass(frozen=True)
class FieldSolverJob:
    params: dict
    notes: tuple = ()
    solve_for: str = "width"  # "width" or "spacing"
    frequency_hz: float = DEFAULT_FREQUENCY_HZ


# ── The stack between a trace and its planes ─────────────────────────────────


def _rows(stackup: Mapping) -> list:
    """``(kind, entry)`` for each copper and dielectric row, top to bottom."""
    return [(e.get("type"), e) for e in stackup.get("layers") or ()
            if e.get("type") in ("copper", "dielectric")]


def _ply_kind(entry: Mapping, sub: Mapping) -> str | None:
    """KiCad's own core/prepreg type, else the material's name ("7628 prepreg", "FR4 core")."""
    kind = entry.get("kind")
    if kind in ("core", "prepreg"):
        return kind
    material = str(sub.get("material") or "").lower()
    if "prepreg" in material or "pp" in material.split():
        return "prepreg"
    if "core" in material:
        return "core"
    return None


def _plies(entry: Mapping) -> list:
    out = []
    for sub in entry.get("sublayers") or ():
        kind = _ply_kind(entry, sub)
        thickness, er = sub.get("thicknessNm"), sub.get("epsilonR")
        if not thickness or not er:
            raise SimulationError(f"{entry.get('name', 'A dielectric')} has no thickness or "
                                  "εr, so its cross-section cannot be built.")
        tan = sub.get("lossTangent")
        out.append(Ply(float(thickness) * NM, float(er),
                       float(tan) if tan not in (None, 0) else None, kind))
    return out


def _between(stackup: Mapping, top: str, bottom: str) -> tuple:
    """Plies between copper *top* and copper *bottom* (top to bottom), and the
    thicknesses of the copper layers in between (not planes, not the ends)."""
    rows = _rows(stackup)
    names = [e.get("name") for _, e in rows]
    i, j = names.index(top), names.index(bottom)
    plies: list = []
    inner_copper: list = []
    for kind, entry in rows[i + 1:j]:
        if kind == "dielectric":
            plies.append(_plies(entry))
        else:
            inner_copper.append((len(plies), float(entry.get("thicknessNm") or 0) * NM))
    return plies, inner_copper


def _flat(groups: Sequence) -> list:
    return [p for g in groups for p in g]


def _press(plies: list, index_side: Sequence, thickness_m: float) -> None:
    """Add *thickness_m* of copper to the ply it is pressed into: the prepreg among
    the candidate indexes, else the thinner one (D2)."""
    candidates = [i for i in index_side if 0 <= i < len(plies)]
    if not candidates or thickness_m <= 0:
        return
    prepreg = [i for i in candidates if plies[i].kind == "prepreg"]
    pick = (prepreg or sorted(candidates, key=lambda i: plies[i].thickness_m))[0]
    p = plies[pick]
    plies[pick] = Ply(p.thickness_m + thickness_m, p.er, p.tan_d, p.kind)


def _fill_inner_copper(groups: list, inner_copper: list) -> list:
    """Plies flattened, with the copper of signal layers between pressed in."""
    plies = []
    boundaries = []  # flat index where each group starts
    for g in groups:
        boundaries.append(len(plies))
        plies.extend(g)
    for group_index, thickness in inner_copper:
        # copper sits between group (group_index - 1) and group group_index
        before = boundaries[group_index] - 1 if group_index > 0 else -1
        after = boundaries[group_index] if group_index < len(groups) else -1
        _press(plies, [before, after], thickness)
    return plies


def _mask(stackup: Mapping, outer_layer: str) -> dict | None:
    rows = stackup.get("layers") or []
    names = [e.get("name") for e in rows]
    if outer_layer not in names:
        return None
    i = names.index(outer_layer)
    neighbours = rows[i - 1:i] + rows[i + 1:i + 2]
    for entry in neighbours:
        if entry.get("type") == "soldermask" and entry.get("thicknessNm") and entry.get("epsilonR"):
            t = float(entry["thicknessNm"]) * NM
            return {"er": float(entry["epsilonR"]), "tanD": DEFAULT_TAN_D,
                    "overTrace": t, "overSubstrate": t, "betweenTraces": t}
    return None


# ── The field solver (D2) ────────────────────────────────────────────────────


def design_frequency(rise_ns: float | None) -> float:
    """1 GHz, or 0.35 / the rise time, held to 1 MHz–100 GHz."""
    if not rise_ns or rise_ns <= 0:
        return DEFAULT_FREQUENCY_HZ
    return min(max(0.35 / (rise_ns * 1e-9), MIN_FREQUENCY_HZ), MAX_FREQUENCY_HZ)


def field_solver_params(
    model: Any,
    layer: str,
    *,
    width_mm: float,
    target_ohm: float,
    gap_mm: float | None = None,  # a pair's gap: solve the spacing for a differential target
    cpw_gap_mm: float | None = None,
    mask: bool = False,
    rise_ns: float | None = None,
) -> FieldSolverJob:
    """The job for a class's cross-section on *layer* (D2)."""
    structure = model.structure(layer)
    if structure is None:
        raise SimulationError(f"{layer} is not computed in the layer model.")
    stackup = model.stackup
    trace = model.copper_layer(layer)
    t = float(structure.copper_thickness_nm) * NM
    w = width_mm * 1e-3
    notes: list = []
    pair = gap_mm is not None

    if structure.kind == "microstrip":
        plane = structure.plane_below or structure.plane_above
        top, bottom = (layer, plane) if structure.plane_below else (plane, layer)
        groups, inner = _between(stackup, top, bottom)
        plies = _fill_inner_copper(groups, inner)
        if structure.plane_below is not None:
            plies = list(reversed(plies))  # bottom up: from the plane to the trace
        # else a bottom-side trace, turned over: top to bottom is already plane to trace
        layers = [p.layer() for p in plies]
        boundary = len(layers)
        planes = "bottom"
        mask_spec = _mask(stackup, layer) if mask and trace.outer else None
        if mask and mask_spec is None:
            notes.append("The stackup gives no solder mask over this layer, so none was used.")
    else:
        above, below = structure.plane_above, structure.plane_below
        g_above, in_above = _between(stackup, above, layer)
        g_below, in_below = _between(stackup, layer, below)
        plies_above = _fill_inner_copper(g_above, in_above)   # top to bottom
        plies_below = _fill_inner_copper(g_below, in_below)   # top to bottom
        # The trace's copper goes into the prepreg beside it, else the thinner side.
        near_above = plies_above[-1] if plies_above else None
        near_below = plies_below[0] if plies_below else None
        up = _copper_goes_up(near_above, near_below, notes)
        if up:
            stack_below = list(reversed(plies_below))           # bottom up
            stack_above = list(reversed(plies_above))
            stack_above[0] = _thicker(stack_above[0], t)
        else:  # solved turned over: what was below is now above the trace
            stack_below = list(plies_above)                       # bottom up, mirrored
            stack_above = list(plies_below)
            stack_above[0] = _thicker(stack_above[0], t)
        layers = [p.layer() for p in stack_below + stack_above]
        boundary = len(stack_below)
        planes = "both"
        mask_spec = None

    if any(p.get("tanD") == DEFAULT_TAN_D for p in layers):
        notes.append(f"A loss tangent the stackup does not give was taken as {DEFAULT_TAN_D}.")

    conductors = [{"role": "signal", "boundary": boundary, "x": 0.0, "width": w, "thickness": t}]
    right_edge = w
    if pair:
        s = gap_mm * 1e-3
        conductors.append({"role": "signal", "boundary": boundary, "x": w + s, "width": w,
                           "thickness": t})
        right_edge = 2 * w + s
    if cpw_gap_mm is not None and structure.kind == "microstrip":
        g = cpw_gap_mm * 1e-3
        ground = max(CPW_GROUND_FACTOR * w, CPW_GROUND_MIN_M)
        conductors.insert(0, {"role": "ground", "boundary": boundary, "x": -g - ground,
                              "width": ground, "thickness": t})
        conductors.append({"role": "ground", "boundary": boundary, "x": right_edge + g,
                           "width": ground, "thickness": t})
    elif cpw_gap_mm is not None:
        notes.append("A coplanar gap applies to outer layers only, so it was not used here.")

    frequency = design_frequency(rise_ns)
    params: dict = {
        "solveMode": "solve",
        "planes": planes,
        "layers": layers,
        "conductors": conductors,
        "frequencies": [frequency],
        "designFrequency": frequency,
        "solveFor": {"parameter": "spacing" if pair else "width", "target": float(target_ohm)},
    }
    if mask_spec is not None:
        params["mask"] = mask_spec
    return FieldSolverJob(params, tuple(notes), "spacing" if pair else "width", frequency)


def _thicker(p: Ply, t: float) -> Ply:
    return Ply(p.thickness_m + t, p.er, p.tan_d, p.kind)


def _copper_goes_up(above: Ply | None, below: Ply | None, notes: list) -> bool:
    """Whether the trace's copper is pressed into the ply above it (D2)."""
    if above is None:
        return False
    if below is None:
        return True
    if above.kind == "prepreg" and below.kind != "prepreg":
        return True
    if below.kind == "prepreg" and above.kind != "prepreg":
        return False
    up = above.thickness_m <= below.thickness_m
    notes.append("The stackup does not say which ply beside the trace is prepreg, so its copper "
                 f"was taken as pressed into the thinner one ({'above' if up else 'below'}).")
    return up


@dataclass(frozen=True)
class FieldSolverResult:
    reachable: bool
    value_mm: float | None  # the solved width or gap
    achieved_ohm: float | None
    eps_eff: float | None
    loss_db_per_m: float | None
    uncertainty: float | None
    frequency_hz: float | None
    cpw_gap_mm: float | None = None  # the gap a coplanar solve ended with
    notes: tuple = field(default_factory=tuple)


#: Nepers to decibels.
NP_TO_DB = 20 / math.log(10)


def read_field_solver(result: Mapping, job: FieldSolverJob) -> FieldSolverResult:
    solve = result.get("solveFor") or {}
    pair_rows = result.get("pair") or []
    rows = pair_rows or result.get("single") or []
    row = rows[0] if rows else {}
    value = solve.get("value")
    # A pair's figures are its odd (differential) mode's.
    alpha = row.get("alphaTotalOdd") if pair_rows else row.get("alphaTotal")
    eps = row.get("epsEffOdd") if pair_rows else row.get("epsEff")
    cpw = None
    grounds = [c for c in job.params["conductors"] if c["role"] == "ground"]
    if grounds and value is not None and job.solve_for == "width":
        old_w = job.params["conductors"][1]["width"]
        old_gap = job.params["conductors"][-1]["x"] - old_w
        cpw = (old_gap - (float(value) - old_w) / 2) * 1e3
    notes = list(job.notes)
    if not solve.get("reachable", 1):
        notes.append("No value within the cross-section's limits reaches the target; the "
                     "nearest is shown.")
    return FieldSolverResult(
        reachable=bool(solve.get("reachable", 1)),
        value_mm=float(value) * 1e3 if value is not None else None,
        achieved_ohm=_f(solve.get("achieved")),
        eps_eff=_f(eps),
        loss_db_per_m=_f(alpha) * NP_TO_DB if _f(alpha) is not None else None,
        uncertainty=_f(result.get("uncertainty")),
        frequency_hz=_f(row.get("freqHz")) or job.frequency_hz,
        cpw_gap_mm=cpw,
        notes=tuple(notes),
    )


def _f(value: Any) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


# ── Power delivery (D3) ──────────────────────────────────────────────────────

#: The tool's bounds (backend/src/schemas/jobs/pdn_impedance.json), checked here so
#: the user reads which board figure is out, not a field name.
PDN_SIZE_MM = (10.0, 500.0)
PDN_SEPARATION_MM = (0.05, 5.0)
PDN_TARGET_MOHM = (0.1, 1000.0)
PDN_PORT_MM = 1.0
DEFAULT_RIPPLE_PCT = 5.0


@dataclass(frozen=True)
class PdnJob:
    params: dict
    target_mohm: float
    pair: tuple  # (upper plane, lower plane): names, never sent
    notes: tuple = ()


def _separation(model: Any, upper: str, lower: str) -> tuple:
    """``(separation m, εr, tanδ)`` between two copper layers, from the stackup."""
    groups, inner = _between(model.stackup, upper, lower)
    plies = _fill_inner_copper(groups, inner)
    if not plies:
        raise SimulationError(f"No dielectric lies between {upper} and {lower}.")
    total = sum(p.thickness_m for p in plies)
    er = sum(p.er * p.thickness_m for p in plies) / total
    tans = [p for p in plies if p.tan_d is not None]
    tan = (sum(p.tan_d * p.thickness_m for p in tans) / sum(p.thickness_m for p in tans)
           if tans else None)
    return total, er, tan


def plane_pairs(model: Any) -> list:
    """Adjacent plane pairs of the layer model, top to bottom: ``(upper, lower, separation m)``.

    While the planes are only the adjacency proposal (KiCad gives no layer types, so
    every copper layer is a plane to its neighbours), the outer layers carry the
    parts and are left out when at least two inner layers remain: a top signal layer
    is no rail's plane (the founder's board, 2026-12-06, defaulted to F.Cu / In1.Cu)."""
    from rftools_kicad.stackup import PLANES_FROM_ADJACENCY

    order = [c.name for c in model.copper if c.name in model.planes]
    if model.plane_source == PLANES_FROM_ADJACENCY:
        inner = [c.name for c in model.copper if c.name in model.planes and not c.outer]
        if len(inner) >= 2:
            order = inner
    pairs = []
    for upper, lower in zip(order, order[1:]):
        try:
            pairs.append((upper, lower, _separation(model, upper, lower)[0]))
        except SimulationError:
            continue
    return pairs


def default_plane_pair(model: Any, pour_layers: Sequence = ()) -> tuple | None:
    """The plane carrying the class's own pour with its nearest other plane, else the
    closest adjacent pair (D3). None when the board has fewer than two planes."""
    pairs = plane_pairs(model)
    if not pairs:
        return None
    carrying = [p for p in pairs if p[0] in pour_layers or p[1] in pour_layers]
    chosen = min(carrying or pairs, key=lambda p: p[2])
    return chosen[0], chosen[1]


def pdn_params(
    model: Any,
    *,
    outline_nm: tuple,  # (xmin, ymin, xmax, ymax)
    load_nm: tuple,     # (x, y)
    pair: tuple,
    voltage_v: float,
    current_a: float,
    ripple_pct: float = DEFAULT_RIPPLE_PCT,
    rectangular: bool = True,
) -> PdnJob:
    """The ``pdn_impedance`` job for one power class (D3)."""
    xmin, ymin, xmax, ymax = (float(v) for v in outline_nm)
    width, length = (xmax - xmin) / 1e6, (ymax - ymin) / 1e6
    for name, value in (("width", width), ("length", length)):
        if not PDN_SIZE_MM[0] <= value <= PDN_SIZE_MM[1]:
            raise SimulationError(f"The board's {name} ({value:.1f} mm) is outside the "
                                  f"{PDN_SIZE_MM[0]:g}–{PDN_SIZE_MM[1]:g} mm the model takes.")
    x, y = (float(load_nm[0]) - xmin) / 1e6, (float(load_nm[1]) - ymin) / 1e6
    if not (0 <= x <= width and 0 <= y <= length):
        raise SimulationError("The load lies outside the board's outline.")
    if not (voltage_v > 0 and current_a > 0 and ripple_pct > 0):
        raise SimulationError("Power delivery needs a supply voltage, a current and a ripple.")
    separation, er, tan = _separation(model, pair[0], pair[1])
    sep_mm = separation * 1e3
    if not PDN_SEPARATION_MM[0] <= sep_mm <= PDN_SEPARATION_MM[1]:
        raise SimulationError(f"{pair[0]} and {pair[1]} are {sep_mm:.3f} mm apart, outside the "
                              f"{PDN_SEPARATION_MM[0]:g}–{PDN_SEPARATION_MM[1]:g} mm the model "
                              "takes.")
    target = voltage_v * ripple_pct / 100 / current_a * 1000
    if not PDN_TARGET_MOHM[0] <= target <= PDN_TARGET_MOHM[1]:
        raise SimulationError(f"The target impedance ({target:.3g} mΩ) is outside the "
                              f"{PDN_TARGET_MOHM[0]:g}–{PDN_TARGET_MOHM[1]:g} mΩ the model takes.")
    notes = []
    if tan is None:
        notes.append(f"The stackup gives no loss tangent between the planes; {DEFAULT_TAN_D} "
                     "was used.")
    if not rectangular:
        notes.append("The outline is not a rectangle: its bounding rectangle was simulated.")
    params = {
        "boardWidth_mm": round(width, 4),
        "boardLength_mm": round(length, 4),
        "dielectricEr": round(er, 4),
        "lossTangent": round(min(max(tan if tan is not None else DEFAULT_TAN_D, 0.001), 0.1), 5),
        "boardThickness_mm": round(sep_mm, 5),
        "portX_mm": round(x, 4),
        "portY_mm": round(y, 4),
        "portSize_mm": PDN_PORT_MM,
        "targetImpedance_mohm": round(target, 4),
    }
    return PdnJob(params, target, tuple(pair), tuple(notes))


@dataclass(frozen=True)
class PdnResult:
    passes: bool
    caps: tuple  # ("26 × 1nF/0402", ...)
    worst_hz: float | None
    worst_violation_db: float | None
    target_mohm: float
    freq_hz: tuple = ()
    z_db: tuple = ()
    target_db: tuple = ()
    notes: tuple = ()


def read_pdn(result: Mapping, job: PdnJob) -> PdnResult:
    summary = result.get("summary") or {}
    caps = tuple(f"{int(c.get('count', 0))} × {c.get('type', '?')}"
                 for c in result.get("optimizedCaps") or () if c.get("count"))
    notes = list(job.notes)
    for gap in summary.get("unreachable") or ():
        lo, hi = (gap.get("loHz"), gap.get("hiHz")) if isinstance(gap, Mapping) else (None, None)
        if lo and hi:
            notes.append(f"No decoupling within the count reaches the target from "
                         f"{_hz(lo)} to {_hz(hi)}.")
    return PdnResult(
        passes=bool(summary.get("passes")),
        caps=caps,
        worst_hz=_f(summary.get("worstHz")),
        worst_violation_db=_f(summary.get("worstViolationDb")),
        target_mohm=job.target_mohm,
        freq_hz=tuple(result.get("freqHz") or ()),
        z_db=tuple(result.get("zPdnDb") or ()),
        target_db=tuple(result.get("zTargetDb") or ()),
        notes=tuple(notes),
    )


def _hz(value: float) -> str:
    for unit, scale in (("GHz", 1e9), ("MHz", 1e6), ("kHz", 1e3)):
        if value >= scale:
            return f"{value / scale:.3g} {unit}"
    return f"{value:.3g} Hz"


def hz_text(value: float | None) -> str:
    return "–" if value is None else _hz(value)


def impedance_svg(r: PdnResult, width: int = 520, height: int = 200) -> str:
    """|Z| against the target, log frequency: two polylines in the page's colours (D3)."""
    points = [(f, z) for f, z in zip(r.freq_hz, r.z_db) if f and f > 0 and z is not None]
    target = [(f, z) for f, z in zip(r.freq_hz, r.target_db) if f and f > 0 and z is not None]
    if len(points) < 2:
        return ""
    xs = [math.log10(f) for f, _ in points]
    ys = [z for _, z in points] + [z for _, z in target]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys) - 3, max(ys) + 3
    pad = 28

    def at(f: float, z: float) -> str:
        x = pad + (math.log10(f) - x0) / ((x1 - x0) or 1) * (width - 2 * pad)
        y = height - pad - (z - y0) / ((y1 - y0) or 1) * (height - 2 * pad)
        return f"{x:.1f},{y:.1f}"

    def line(series: list, cls: str) -> str:
        step = max(1, len(series) // 240)
        pts = " ".join(at(f, z) for f, z in series[::step])
        return f'<polyline class="{cls}" fill="none" points="{pts}"/>'

    return (
        f'<svg class="pdn-plot" viewBox="0 0 {width} {height}" role="img" '
        'aria-label="Power delivery impedance against the target">'
        f'<text x="{pad}" y="14" class="ax">|Z| dB(Ω)</text>'
        f'<text x="{width - pad}" y="{height - 6}" text-anchor="end" class="ax">'
        f"{_hz(10 ** x0)} – {_hz(10 ** x1)}</text>"
        + line(target, "target") + line(points, "z") + "</svg>"
    )
