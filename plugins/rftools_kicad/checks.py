"""The board check: what is sent, what comes back, and what is kept (openspec
kicad-board-check; spec ``kicad-plugin/board-check``, design D3–D7).

:func:`build` turns the layer model, the net classes, the form's answers and
the board's tracks and vias (:mod:`rftools_kicad.board_geometry`) into one
board-check request: a list of checks with opaque ids and numbers only. The map
from each id to its class, nets, layer and KiCad items stays here.

:func:`read` turns the API's results into findings, worst first, each saying
what was checked, the figure and its limit, why it matters and the fix.

:class:`Store` keeps per project the answers the board cannot give (voltage
and rise time per class) and the last check, with its date and the digest of
the request it sent, so a later window can show it and say whether the board
changed since.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from rftools_kicad import board_geometry as G
from rftools_kicad.budget import _se_forward
from rftools_kicad.mapping import MappingError, differential, trace_current

NM_PER_MM = 1_000_000
#: Matches the API's cap (``BOARD_CHECK_LIMIT``).
LIMIT = 100
#: A class with no rise time entered is checked at this one, ns.
DEFAULT_RISE_NS = 1.0

FAIL, NEAR, PASS, NOT_CHECKED = "fail", "near", "pass", "not-checked"
_ORDER = {FAIL: 0, NEAR: 1, NOT_CHECKED: 2, PASS: 3}

#: The net-class field each fix writes (``None``: described in words).
WRITE_FIELD = {"trackWidth": "track_width", "clearance": "clearance",
               "traceWidth": "track_width", "traceSpacing": "diff_pair_gap"}

WHY = {
    "impedance": "A track off its target impedance reflects part of every edge back.",
    "current": "A track too narrow for its current heats beyond the rise you allowed.",
    "voltage-drop": "The load sees its supply less this drop.",
    "clearance": "Too little spacing for the voltage risks leakage and arcing (IPC-2221).",
    "crosstalk": "Fast edges on one track couple into its neighbour over the run.",
    "via-stub": "A via's unused stub notches the signal around its resonance.",
}

KIND_LABEL = {
    "impedance": "Impedance", "current": "Current capacity", "voltage-drop": "Voltage drop",
    "clearance": "Clearance for voltage", "crosstalk": "Crosstalk", "via-stub": "Via stub",
}


@dataclass(frozen=True)
class Target:
    """What one check id stands for on this board. Never sent."""

    kind: str
    netclass: str
    other: str = ""  # the second class of a crosstalk pair
    nets: tuple = ()
    layer: str = ""
    items: tuple = ()  # KiCad items, for Show on board
    present_mm: float | None = None  # the class's value a fix would change
    note: str = ""
    length_mm: float | None = None  # a crosstalk run's side-by-side length


@dataclass(frozen=True)
class Missing:
    netclass: str
    kind: str
    need: str  # "the supply voltage", ...


@dataclass(frozen=True)
class Plan:
    checks: tuple = ()  # the request's checks: {id, kind, inputs[, limit]}
    targets: Mapping = field(default_factory=dict)
    missing: tuple = ()
    left_out: int = 0
    notes: tuple = ()

    @property
    def digest(self) -> str:
        """The request's fingerprint: equal digests, equal board inputs."""
        text = json.dumps(list(self.checks), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Finding:
    id: str
    kind: str
    verdict: str
    netclass: str
    title: str
    why: str = ""
    fix: str = ""
    #: The net-class field and value a Write to class would set (mm), or None.
    write_field: str | None = None
    write_mm: float | None = None
    formula: str = ""
    notes: tuple = ()
    items: tuple = ()

    @property
    def can_show(self) -> bool:
        return bool(self.items)

    def kept(self) -> dict:
        """The finding as JSON, without its KiCad items."""
        data = asdict(self)
        data.pop("items")
        data["notes"] = list(self.notes)
        return data


# ── The answers ──────────────────────────────────────────────────────────────


def number(text: Any) -> float | None:
    try:
        value = float(str(text).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


# ── Building the request ─────────────────────────────────────────────────────


def build(
    model: Any,
    netclasses: Iterable,
    forms: Mapping,
    board: G.Board | None,
    options: Any,
    *,
    copper_thickness: Mapping | None = None,
) -> Plan:
    """The checks for the board as it is, and what could not be asked (D5)."""
    netclasses = list(netclasses)
    targets: dict = {}
    checks: list = []
    missing: list = []
    notes: list = []
    trace = [s.layer for s in model.structures]
    rise_c = getattr(options, "temp_rise_c", 10.0)

    def add(kind: str, inputs: dict, target: Target, limit: float | None = None) -> None:
        cid = f"c{len(checks) + 1}"
        check = {"id": cid, "kind": kind, "inputs": inputs}
        if limit is not None:
            check["limit"] = limit
        checks.append(check)
        targets[cid] = target

    widths = G.narrowest_widths(board) if board else {}
    thickness = dict(copper_thickness or {
        c.name: c.thickness_nm for c in model.copper if c.thickness_nm
    })

    for nc in netclasses:
        form = forms.get(nc.name)
        if form is None:
            continue
        layer = form.layer if form.layer in trace else (trace[0] if trace else None)
        if layer is None:
            continue
        target_z, diff_z, current = (number(form.impedance_target), number(form.diff_target),
                                     number(form.current))
        voltage = number(getattr(form, "voltage", ""))
        gap = number(form.cpw_gap)

        # Impedance against a target, at the class's widths.
        if target_z is not None:
            width = nc.mm("track_width_nm")
            if width is None:
                missing.append(Missing(nc.name, "impedance", "a track width in the class"))
            else:
                try:
                    c = _se_forward(model, layer, width, options, gap)
                    add("impedance", {"slug": c.slug, "inputs": c.input_dict,
                                      "solveFor": "traceWidth", "target": target_z},
                        Target("impedance", nc.name, layer=layer, present_mm=width))
                except MappingError as exc:
                    missing.append(Missing(nc.name, "impedance", str(exc)))
        if diff_z is not None:
            width, gap_mm = nc.mm("diff_pair_width_nm"), nc.mm("diff_pair_gap_nm")
            if width is None or gap_mm is None:
                missing.append(Missing(nc.name, "impedance",
                                       "a differential-pair width and gap in the class"))
            else:
                try:
                    c = differential(model, layer, width, gap_mm)
                    add("impedance", {"slug": c.slug, "inputs": c.input_dict,
                                      "solveFor": "traceSpacing", "target": diff_z},
                        Target("impedance", nc.name, layer=layer, present_mm=gap_mm,
                               note="pair"))
                except MappingError as exc:
                    missing.append(Missing(nc.name, "impedance", str(exc)))

        # Current capacity and voltage drop.
        if current is not None:
            routed = widths.get(nc.name)
            class_width = nc.mm("track_width_nm")
            present = routed[0] / NM_PER_MM if routed else class_width
            items = routed[1] if routed else ()
            if present is None:
                missing.append(Missing(nc.name, "current", "a track width in the class"))
            else:
                try:
                    c = trace_current(model, layer, current, options)
                    add("current", {**c.input_dict, "presentWidth": present},
                        Target("current", nc.name, layer=layer, items=items,
                               present_mm=class_width,
                               note="routed" if routed else "class"))
                except MappingError as exc:
                    missing.append(Missing(nc.name, "current", str(exc)))
            if voltage is None:
                missing.append(Missing(nc.name, "voltage-drop", "the supply voltage"))
            elif board is not None:
                for net in sorted(G.power_nets(board, [nc.name], thickness).values(),
                                  key=lambda n: n.net):
                    if net.pour or net.effective_width_nm <= 0:
                        notes.append(f"{net.net} is routed as a copper pour: its voltage "
                                     "drop is not checked.")
                        continue
                    add("voltage-drop", {
                        "width": net.effective_width_nm / NM_PER_MM,
                        "length": net.length_nm / NM_PER_MM,
                        "copperThickness": thickness[net.layer] / 1000,
                        "current": current, "voltage": voltage, "riseC": rise_c,
                    }, Target("voltage-drop", nc.name, nets=(net.net,), layer=net.layer,
                              items=net.items, present_mm=nc.mm("track_width_nm")))

        # Clearance for the voltage.
        if voltage is not None:
            clearance = nc.mm("clearance_nm")
            if clearance is None:
                missing.append(Missing(nc.name, "clearance", "a clearance in the class"))
            else:
                outer = model.copper_layer(layer).outer
                add("clearance", {"voltage": voltage, "outer": 1 if outer else 0,
                                  "presentClearance": clearance},
                    Target("clearance", nc.name, layer=layer, present_mm=clearance))
        elif current is not None:
            missing.append(Missing(nc.name, "clearance", "the supply voltage"))

    # Crosstalk between classes, on outer layers.
    rise = {nc.name: number(getattr(forms.get(nc.name), "rise_ns", "")) or DEFAULT_RISE_NS
            for nc in netclasses if nc.name in forms}
    by_kicad = {s.layer: s for s in model.structures}
    if board is not None:
        heights = {}
        for s in model.structures:
            if s.outer and s.substrate_height_nm:
                heights[s.layer] = s.substrate_height_nm
        net_runs, finished = G.parallel_runs(board, heights)
        if not finished:
            notes.append("The board is too large for the crosstalk scan to finish: crosstalk "
                         "was not checked everywhere.")
        runs = sorted(G.runs_by_class(net_runs, board.net_class).values(),
                      key=lambda r: r.spacing_nm / max(r.length_nm, 1))
        for run in runs:
            if run.classes[0] not in rise:
                continue
            s = by_kicad[run.layer]
            add("crosstalk", {
                "width": run.width_nm / NM_PER_MM, "spacing": run.spacing_nm / NM_PER_MM,
                "height": s.substrate_height_nm / NM_PER_MM, "er": s.epsilon_r,
                "length": run.length_nm / NM_PER_MM,
                "riseNs": min(rise.get(run.classes[0], DEFAULT_RISE_NS),
                              rise.get(run.classes[1], DEFAULT_RISE_NS)),
            }, Target("crosstalk", run.classes[0], other=run.classes[1], nets=run.nets,
                      layer=run.layer, items=run.items, present_mm=run.spacing_nm / NM_PER_MM,
                      length_mm=run.length_nm / NM_PER_MM))
        if any(not s.outer for s in model.structures):
            notes.append("Crosstalk on inner layers is not checked: the calculator models "
                         "outer-layer tracks only.")

        # Via stubs.
        if model.board_thickness_nm and model.board_epsilon_r:
            stubs = sorted(G.via_stubs(board, G.copper_z(model.stackup)).values(),
                           key=lambda s: -s.stub_nm)
            for stub in stubs:
                if stub.netclass not in rise:
                    continue
                add("via-stub", {
                    "pcbThickness": model.board_thickness_nm / NM_PER_MM,
                    "stubLength": stub.stub_nm / NM_PER_MM,
                    "er": model.board_epsilon_r,
                    "riseNs": rise[stub.netclass],
                }, Target("via-stub", stub.netclass, items=stub.items,
                          present_mm=stub.stub_nm / NM_PER_MM))

    left_out = max(0, len(checks) - LIMIT)
    if left_out:
        keep = set(list(targets)[:LIMIT])
        checks = [c for c in checks if c["id"] in keep]
        targets = {k: v for k, v in targets.items() if k in keep}
    return Plan(tuple(checks), targets, tuple(missing), left_out, tuple(notes))


# ── Reading the results ──────────────────────────────────────────────────────


def _mm(value: Any) -> str:
    if value is None:
        return "—"
    return f"{float(value):.3g} mm" if value < 1 else f"{float(value):.2f} mm"


def _q(value: Any, unit: str, digits: int = 3) -> str:
    if value is None:
        return "—"
    return f"{float(value):.{digits}g} {unit}".strip()


def _formula(result: Mapping) -> str:
    refs = []
    for entry in result.get("results") or ():
        ref = ((entry.get("provenance") or {}).get("formulaRef")) or entry.get("slug")
        if ref and ref not in refs:
            refs.append(str(ref))
    return "; ".join(refs)


def read(results: Iterable, plan: Plan) -> list:
    """Findings from the API's results, failures first by margin, then near, then
    not checked, then passes (spec: "Findings SHALL be listed worst first")."""
    findings = []
    for result in results:
        target = plan.targets.get(result.get("id"))
        if target is None:
            continue
        findings.append((result.get("margin"), _finding(result, target)))
    findings.sort(key=lambda mf: (_ORDER.get(mf[1].verdict, 9),
                                  mf[0] if mf[0] is not None else math.inf))
    return [f for _, f in findings]


def _finding(r: Mapping, t: Target) -> Finding:
    kind, verdict = r.get("kind"), r.get("verdict")
    figure, limit, fix = r.get("figure") or {}, r.get("limit") or {}, r.get("fix") or {}
    fv, lv = figure.get("value"), limit.get("value")
    notes = tuple(str(n) for n in r.get("notes") or ())
    common = dict(id=r["id"], kind=kind, verdict=verdict, netclass=t.netclass,
                  why=WHY.get(kind, ""), formula=_formula(r), notes=notes, items=t.items)
    if verdict == NOT_CHECKED:
        return Finding(**common, title=f"{KIND_LABEL.get(kind, kind)} for {t.netclass} "
                       f"not checked: {r.get('reason') or 'no reason given'}")
    write_field = write_mm = None
    fix_text = ""
    if kind == "impedance":
        pair = t.note == "pair"
        title = (f"{t.netclass} {'pair ' if pair else ''}is {_q(fv, 'Ω')} against a "
                 f"{_q(lv, 'Ω')} target (±{limit.get('tolerance', 5):g} %) on {t.layer}")
        if fix.get("value") is not None:
            what = "gap" if pair else "width"
            fix_text = f"A {what} of {_mm(fix['value'])} gives {_q(fix.get('achieved'), 'Ω')}."
            write_field, write_mm = WRITE_FIELD.get(fix.get("input")), fix["value"]
    elif kind == "current":
        method = ("rftools thermal model" if limit.get("method") == "board"
                  else "IPC-2152 Fig. 5-1")
        which = "narrowest track" if t.note == "routed" else "class width"
        title = (f"{t.netclass}: its {which} ({_mm(fv)}) against the {_mm(lv)} the current "
                 f"needs ({method})")
        write_field, write_mm, fix_text = _width_fix(t, fix.get("value"))
    elif kind == "voltage-drop":
        pct = (fv / (lv / limit.get("percent", 3) * 100) * 100) if fv and lv else None
        title = (f"{', '.join(t.nets) or t.netclass} drops up to {_q(fv, 'V')} "
                 f"({_q(pct, '%', 2)} of the supply; limit {limit.get('percent', 3):g} %)")
        write_field, write_mm, fix_text = _width_fix(t, fix.get("value"))
        notes = notes + ("Up to: the drop is over the net's whole routed length.",)
    elif kind == "clearance":
        title = (f"{t.netclass} clearance {_mm(fv)} against IPC-2221's {_mm(lv)} "
                 f"({limit.get('condition', '')}) for its voltage")
        if fix.get("value") is not None and verdict != PASS:
            fix_text = f"Set the class clearance to {_mm(fix['value'])}."
            write_field, write_mm = "clearance", fix["value"]
        notes = notes + ("Taken as the supply voltage against every neighbour.",)
    elif kind == "crosstalk":
        title = (f"{t.netclass} and {t.other} ({' / '.join(t.nets)}) run "
                 f"{_q(t.length_mm or _run_length(r), 'mm')} side by side "
                 f"{_mm(t.present_mm)} apart on {t.layer}: {_q(fv, 'dB')} "
                 f"(limit {_q(lv, 'dB')})")
        if fix.get("value") is not None:
            fix_text = f"Space them {_mm(fix['value'])} apart (re-route)."
    elif kind == "via-stub":
        title = (f"{t.netclass} vias leave a {_mm(t.present_mm)} stub resonating at "
                 f"{_q(fv, 'GHz')} (needs at least {_q(lv, 'GHz')})")
        if fix.get("value") is not None:
            fix_text = (f"Back-drill (the resonance moves to {_q(fix['value'], 'GHz')}), or "
                        "leave the via on a layer nearer its end.")
    else:
        title = f"{kind} for {t.netclass}"
    if verdict == PASS:
        fix_text, write_field, write_mm = "", None, None
    return Finding(**{**common, "notes": notes}, title=title, fix=fix_text,
                   write_field=write_field, write_mm=write_mm)


def _run_length(r: Mapping) -> float | None:
    for entry in r.get("results") or ():
        inputs = (entry.get("provenance") or {}).get("inputs") or {}
        if "traceLength" in inputs:
            return inputs["traceLength"]
    return None


def _width_fix(t: Target, value: float | None) -> tuple:
    """A width fix writes the class only when it is wider than the class (D7)."""
    if value is None:
        return None, None, ""
    if t.present_mm is None or value > t.present_mm + 1e-9:
        return "track_width", value, f"Make the track width {_mm(value)}."
    return (None, None,
            f"The class width already meets {_mm(value)}: the narrower tracks are drawn "
            "below it. Show them on the board and widen them (Edit Track & Via Properties).")


# ── What is kept ─────────────────────────────────────────────────────────────


class Store:
    """``checks.json``: per project, the answers and the last check (D6)."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._data = self._load()

    def _load(self) -> dict:
        if self.path is None:
            return {"version": 1, "projects": {}}
        try:
            data = json.loads(Path(self.path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"version": 1, "projects": {}}
        if not isinstance(data, dict) or not isinstance(data.get("projects"), dict):
            return {"version": 1, "projects": {}}
        return data

    def _project(self, project: str) -> dict:
        return self._data["projects"].setdefault(project, {})

    def answers(self, project: str) -> dict:
        return dict(self._data["projects"].get(project, {}).get("answers") or {})

    def save_answer(self, project: str, netclass: str, field_name: str, value: str) -> None:
        answers = self._project(project).setdefault("answers", {})
        answers.setdefault(netclass, {})[field_name] = value
        self._write()

    # Simulations (openspec kicad-simulations, D5): one entry per finding key, and
    # the power delivery answers per class.

    def simulations(self, project: str) -> dict:
        return dict(self._data["projects"].get(project, {}).get("simulations") or {})

    def save_simulation(self, project: str, key: str, entry: dict | None) -> None:
        sims = self._project(project).setdefault("simulations", {})
        if entry is None:
            sims.pop(key, None)
        else:
            sims[key] = entry
        self._write()

    def loads(self, project: str) -> dict:
        return dict(self._data["projects"].get(project, {}).get("loads") or {})

    def save_load(self, project: str, netclass: str, field_name: str, value: str) -> None:
        loads = self._project(project).setdefault("loads", {})
        loads.setdefault(netclass, {})[field_name] = value
        self._write()

    def last(self, project: str) -> dict | None:
        return self._data["projects"].get(project, {}).get("last")

    def save_last(self, project: str, plan: Plan, results: list, findings: list) -> dict:
        last = {
            "date": time.strftime("%Y-%m-%d %H:%M"),
            "digest": plan.digest,
            "results": results,
            "findings": [f.kept() for f in findings],
        }
        self._project(project)["last"] = last
        self._write()
        return last

    def _write(self) -> None:
        if self.path is None:
            return
        from rftools_kicad.settings import write_private_json

        write_private_json(Path(self.path), self._data)


def kept_findings(last: Mapping) -> list:
    """The last check's findings as kept, without KiCad items (for a changed board)."""
    out = []
    for data in last.get("findings") or ():
        data = dict(data)
        data["notes"] = tuple(data.get("notes") or ())
        out.append(Finding(**{k: v for k, v in data.items()
                              if k in Finding.__dataclass_fields__}))
    return out
