"""The plugin's window and report as HTML in rftools.io's design.

kicad-plugin-site-design, spec ``kicad-plugin/presentation``. This module only
renders: every figure, note and decision comes from ``dialog_logic.DialogState``,
exactly as the native dialog (``dialog.py``) shows them. The page is built from
the plugin's own files (``ui/``): the site's tokens and logo (copied by
``scripts/vendor_design.py``), the parts in ``plugin.css``, and the site's fonts,
inlined as data URIs. Nothing is loaded over the network.

Two uses:

- the window (``controls=True``): one step at a time, with the actions the
  page's script (``ui/bridge.js``) posts back to :func:`handle` (task 5.3);
- the browser report (``controls=False``): every section in one document, with
  no script and no control.
"""
from __future__ import annotations

import base64
import html
import json
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from rftools_kicad import __version__
from rftools_kicad.api import bank_calls_left, calls_total, month_calls_left
from rftools_kicad.budget import count
from rftools_kicad.dialog_logic import (
    MANUAL,
    OK,
    PLANS_URL,
    STALE_LAYERS,
    DialogState,
    offers_plans,
)
from rftools_kicad.settings import redact

UI_DIR = Path(__file__).resolve().parent / "ui"
TITLE = "rftools.io board calculations"
PRIVACY_URL = "https://rftools.io/privacy/"

METER_CELLS = 5
STEPS = ("layers", "check", "classes", "results")
STEP_LABELS = {"layers": "Layer model", "check": "Check board", "classes": "Net classes",
               "results": "Results"}
REGIONS = ("header", "main", "footer", "panel")
#: None, or the panel shown over the window.
PANELS = ("key", "confirm_run", "write", "restore", "values", "notice", "confirm_sim")

_FONTS = (
    ("Instrument Sans", "InstrumentSans-latin-wght.woff2", "400 700"),
    ("IBM Plex Mono", "IBMPlexMono-latin-400.woff2", "400"),
    ("IBM Plex Mono", "IBMPlexMono-latin-500.woff2", "500"),
    ("IBM Plex Mono", "IBMPlexMono-latin-600.woff2", "600"),
)


@dataclass
class Session:
    """What the window shows: the state, the step, an open panel and its subject."""

    state: DialogState
    step: str = "layers"
    panel: str | None = None
    #: The text of a notice, or of the run confirmation.
    notice: str = ""
    notice_error: bool = False
    #: The netclasses.Preview a write, restore or values panel shows.
    preview: Any = None
    #: The simulation a confirm_sim panel would start (openspec kicad-simulations).
    sim_key: str = ""


def e(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


# ── Assets ───────────────────────────────────────────────────────────────────


def _read(name: str) -> str:
    return (UI_DIR / name).read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def _styles() -> str:
    faces = []
    for family, name, weight in _FONTS:
        data = base64.b64encode((UI_DIR / "fonts" / name).read_bytes()).decode("ascii")
        faces.append(
            f'@font-face{{font-family:"{family}";font-weight:{weight};font-style:normal;'
            f'font-display:block;src:url(data:font/woff2;base64,{data}) format("woff2")}}'
        )
    return "\n".join(faces) + "\n" + _read("tokens.css") + "\n" + _read("plugin.css")


def _bridge() -> str:
    path = UI_DIR / "bridge.js"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


# ── Page ─────────────────────────────────────────────────────────────────────


def page(
    session: Session,
    *,
    theme: str,
    controls: bool = True,
    notes: Sequence[str] = (),
    budget_line: str | None = None,
    intro: str = "",
) -> str:
    """The whole document: *theme* is "light", "dark" or "auto" (the system's)."""
    regions = render_regions(session, controls=controls, notes=notes, budget_line=budget_line,
                             intro=intro)
    body_class = "" if controls else ' class="doc"'
    parts = [
        "<!doctype html>",
        f'<html lang="en" data-theme="{e(theme)}"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{e(TITLE)}</title><style>{_styles()}</style></head>",
        f"<body{body_class}>{_read('logo.svg')}<div class=\"win\">",
        f'<header class="top" id="r-header">{regions["header"]}</header>',
        f'<main class="main" id="r-main">{regions["main"]}</main>',
        f'<footer class="foot" id="r-footer">{regions["footer"]}</footer>',
        f'<div id="r-panel">{regions["panel"]}</div>',
        "</div>",
    ]
    if controls:
        parts.append(f"<script>{_bridge()}</script>")
    parts.append("</body></html>\n")
    return _redacted(session, "".join(parts))


def render_regions(
    session: Session,
    *,
    controls: bool = True,
    notes: Sequence[str] = (),
    budget_line: str | None = None,
    intro: str = "",
) -> dict[str, str]:
    """The inner HTML of each region in :data:`REGIONS`."""
    state = session.state
    if controls:
        main = {"layers": _layers, "check": _check, "classes": _classes,
                "results": _results}[session.step](
            session, controls=True
        )
    else:
        main = _report_main(session, notes, budget_line, intro)
    regions = {
        "header": _header(session, controls),
        "main": main,
        "footer": _footer(session, budget_line) if controls else _report_footer(),
        "panel": _panel(session) if controls and session.panel else "",
    }
    key = state.services.settings.api_key
    return {name: redact(text, (key,)) if key else text for name, text in regions.items()}


def _redacted(session: Session, text: str) -> str:
    key = session.state.services.settings.api_key
    return redact(text, (key,)) if key else text


# ── Header ───────────────────────────────────────────────────────────────────


def _header(session: Session, controls: bool) -> str:
    state = session.state
    model = state.model
    thickness = (
        f" · {model.board_thickness_nm / 1e6:.3f} mm" if model.board_thickness_nm else ""
    )
    parts = [
        '<div class="brand"><svg class="mark"><use href="#rf-mark"/></svg>'
        '<svg class="words"><use href="#rf-wordmark"/></svg>'
        '<span class="sep">/</span><span class="name">Board calculations</span></div>',
        f'<span class="chip">{len(model.copper)} copper layers{e(thickness)}</span>',
        '<span class="spacer"></span>',
    ]
    if controls:
        steps = []
        for index, step in enumerate(STEPS, start=1):
            on = ' class="on"' if step == session.step else ""
            steps.append(
                f'<button type="button"{on} data-action="step" data-step="{step}">'
                f"<b>{index}</b>{e(STEP_LABELS[step])}</button>"
            )
        parts.append(f'<nav class="seg">{"".join(steps)}</nav><span class="spacer"></span>')
    parts.append(_allowance(state, controls))
    return "".join(parts)


def _allowance(state: DialogState, controls: bool) -> str:
    usage = state.usage or {}
    # The calls left count the welcome calls; while there are any, so does what
    # they are counted against, so a new account reads "30 of 30" (D9).
    remaining, allowance = usage.get("remaining"), calls_total(usage)
    if not state.has_key:
        rows = '<div class="row"><span class="eyebrow">No key yet</span></div>'
    elif remaining is None or not allowance:
        rows = (f'<div class="row"><span class="eyebrow">{e(usage.get("tier") or "Key")}</span>'
                "</div><div class=\"row\">Check the allowance</div>")
    else:
        # Five cells at most, so a 10,000-call key draws the same width as the
        # free tier's five calls and the header keeps one row.
        cells = min(int(allowance), METER_CELLS)
        filled = round(cells * max(0, int(remaining)) / int(allowance))
        meter = "".join('<i class="f"></i>' if i < filled else "<i></i>" for i in range(cells))
        reset = str(usage.get("resetAt") or "")[:10]
        key_id = state.services.settings.key_id
        welcome, month = bank_calls_left(usage), month_calls_left(usage)
        split = (f'<div class="row split">{e(count(month))} this month · '
                 f"{e(count(welcome))} welcome calls</div>"
                 if welcome and month is not None else "")
        rows = (
            f'<div class="row"><span class="eyebrow">{e(usage.get("tier") or "")}</span>'
            + (f'<span class="keyid">{e(key_id)}…</span>' if key_id else "")
            + f'<div class="meter">{meter}</div></div>'
            f'<div class="row"><strong>{e(count(remaining))} of {e(count(allowance))}</strong>'
            " left" + (f" · resets {e(reset)}" if reset else "") + "</div>"
            + split
        )
    if controls:
        return f'<button type="button" class="allow" data-action="key">{rows}</button>'
    return f'<div class="allow">{rows}</div>'


# ── Step 1: the layer model ──────────────────────────────────────────────────


def _layers(session: Session, controls: bool) -> str:
    state = session.state
    rows = []
    for row in state.layer_rows():
        if controls:
            plane = (
                f'<button type="button" class="sw" aria-pressed="{str(row.plane).lower()}" '
                f'aria-label="{e(row.name)} is a reference plane" data-action="plane" '
                f'data-layer="{e(row.name)}" data-plane="{0 if row.plane else 1}"></button>'
            )
        else:
            plane = "yes" if row.plane else "no"
        problems = "".join(f'<small class="warn-text">{e(p)}</small>' for p in row.problems)
        rows.append(
            f"<tr><td>{plane}</td><td class=\"lname\">{e(row.name)}</td>"
            f'<td class="desc">{e(row.text)}{problems}</td></tr>'
        )
    table = (
        '<div class="panel scroll"><table class="tbl"><thead><tr><th>Plane</th>'
        "<th>Copper layer</th><th>Computed as</th></tr></thead><tbody>"
        + "".join(rows) + "</tbody></table></div>"
    )
    other = [p for p in state.problems()
             if not any(p in r.problems for r in state.layer_rows())]
    callout = (
        f'<div class="callout"><span>{e(state.plane_source_text())}</span>'
        '<span class="spacer"></span>'
        + ('<button type="button" class="btn link" data-action="reset_planes">'
           "Reset to the proposal</button>" if controls else "")
        + "</div>"
    )
    warnings = "".join(f'<div class="callout warn">{e(p)}</div>' for p in other)
    head = (
        '<div class="head"><h1>Layer model</h1><p>Check how each copper layer will be '
        "computed. Nothing is sent until you run.</p></div>" if controls
        else '<div class="head"><h2>Layer model</h2></div>'
    )
    return (
        f"{head}<div class=\"layers\"><div class=\"panel stack\">"
        f'<div class="eyebrow">Stackup · from KiCad</div>{stackup_svg(state)}</div>'
        f'<div style="display:flex;flex-direction:column;gap:14px;min-width:0">'
        f"{table}{callout}{warnings}</div></div>"
    )


def stackup_svg(state: DialogState) -> str:
    """The board's stackup as a cross-section, top to bottom, not to scale."""
    layers = list((state.model.stackup or {}).get("layers") or [])
    planes = set(state.model.planes)
    width, left, bar, label_x = 420, 4, 210, 226
    y, out = 6, []
    for layer in layers:
        kind, name = layer.get("type"), str(layer.get("name", ""))
        if kind == "soldermask":
            out.append(f'<rect x="{left}" y="{y}" width="{bar}" height="6" fill="var(--muted)"/>')
            text = f"{name} · {_um(layer.get('thicknessNm'))}"
            out.append(_label(label_x, y + 8, text, "subtle"))
            y += 16
        elif kind == "copper":
            if name in planes:
                out.append(f'<rect x="{left}" y="{y}" width="{bar}" height="6" '
                           'fill="var(--foreground)"/>')
                out.append(_label(label_x, y + 8, name, "foreground", "plane"))
            else:
                for x, w in ((34, 36), (100, 26), (134, 26)):
                    out.append(f'<rect x="{left + x}" y="{y}" width="{w}" height="7" '
                               'fill="none" stroke="var(--trace)" stroke-width="1.5"/>')
                text = f"{name} · {_um(layer.get('thicknessNm'))}"
                out.append(_label(label_x, y + 8, text, "foreground"))
            y += 18
        elif kind == "dielectric":
            plies = layer.get("sublayers") or []
            thick = sum(int(p.get("thicknessNm") or 0) for p in plies)
            height = max(28, min(150, thick / 9000))
            out.append(f'<rect x="{left}" y="{y - 4}" width="{bar}" height="{height:.0f}" '
                       'fill="url(#rf-hatch)" stroke="var(--border)"/>')
            ers = sorted({p.get("epsilonR") for p in plies if p.get("epsilonR") is not None})
            er = "/".join(f"{x:.2f}" for x in ers) or "?"
            text = f"{thick / 1e6:.3f} mm · εr {er}"
            out.append(_label(label_x, y - 4 + height / 2 + 4, text, "subtle"))
            y += height - 2
    y += 8
    out.append(_label(left, y + 10, "not to scale · thicknesses in mm unless stated", "subtle"))
    return (
        f'<svg viewBox="0 0 {width} {y + 16:.0f}" role="img" aria-label="The board\'s stackup">'
        '<defs><pattern id="rf-hatch" width="7" height="7" patternUnits="userSpaceOnUse" '
        'patternTransform="rotate(45)"><line x1="0" y1="0" x2="0" y2="7" '
        'stroke="var(--graticule)" stroke-width="2.4"/></pattern></defs>'
        + "".join(out) + "</svg>"
    )


def _label(x: float, y: float, text: str, colour: str, tag: str = "") -> str:
    extra = (f'<tspan fill="var(--pass)" dx="8">{e(tag)}</tspan>' if tag else "")
    return (f'<text x="{x}" y="{y:.0f}" font-size="11" fill="var(--{colour})">'
            f"{e(text)}{extra}</text>")


def _um(nm: Any) -> str:
    return "?" if nm is None else f"{int(nm) / 1000:g} µm"


# ── Step 2: the net classes ──────────────────────────────────────────────────

_FORM_FIELDS = (
    ("impedance_target", "Ω"), ("diff_target", "Ω"), ("cpw_gap", "mm"), ("current", "A"),
)
#: What a screen reader announces for each field: the unit alone made the two Ω
#: fields indistinguishable (review 2026-12-05).
_FIELD_NAMES = {
    "impedance_target": "Z₀ target, Ω", "diff_target": "Zdiff target, Ω",
    "cpw_gap": "Coplanar gap, mm", "current": "Current, A",
}


# ── Step 2: the board check (openspec kicad-board-check) ─────────────────────

#: The answers asked per class on the check step, beside the values it reads.
_CHECK_FIELDS = (
    ("impedance_target", "Z₀ target Ω", "Single-ended impedance target"),
    ("diff_target", "Zdiff target Ω", "Differential impedance target"),
    ("current", "Current A", "Current the class carries"),
    ("voltage", "Supply V", "Supply voltage, for voltage drop and clearance"),
    ("rise_ns", "Rise ns", "Fastest edge on the class (empty: 1 ns)"),
)
_VERDICT_BADGE = {"fail": ("warn", "to fix"), "near": ("warn", "near the limit"),
                  "not-checked": ("muted", "not checked"), "pass": ("pass", "passed")}


def _check(session: Session, controls: bool) -> str:
    state = session.state
    head = (
        '<div class="head"><h1>Check board</h1><p>One press checks every net class against '
        "rftools.io's calculators: impedance against its target, current capacity, voltage "
        "drop, clearance for the voltage, crosstalk between neighbouring tracks and via stubs. "
        "It reads the board; you add only what the board cannot tell it. Findings come worst "
        "first.</p></div>"
    )
    parts = [head]
    if state.check_refusal is not None:
        parts.append(_refusal_callout(state.check_refusal, controls))
    elif state.check_message:
        parts.append(f'<div class="callout">{e(state.check_message)}</div>')
    if state.check_stale and state.check_findings:
        parts.append(f'<div class="callout warn">The board changed since this check '
                     f'({e(state.check_date)}): check it again before acting on it.</div>')
    questions = state.check_questions()
    if questions:
        asks = "".join(
            f'<label class="check">{e(text)} <input type="text" class="num" data-action="form" '
            f'data-name="{e(name)}" data-field="{e(field)}" '
            f'value="{e(getattr(state.forms[name], field))}" '
            f'aria-label="{e(text)}"></label>'
            for name, field, text in questions
        )
        parts.append(f'<div class="panel form-row asks"><b>Needed:</b>{asks}</div>')
    parts.append(_check_answers(state))
    if state.sim_message:
        parts.append(f'<div class="callout">{e(state.sim_message)}</div>')
    parts.append(_findings(state, controls))
    parts.append(_power_delivery(state, controls))
    plan = state.check_plan_cache
    notes = list(plan.notes) if plan is not None else []
    if notes:
        parts.append("".join(f'<p class="note">{e(n)}</p>' for n in notes))
    return "".join(parts)


def _check_answers(state: DialogState) -> str:
    rows = []
    for nc in state.netclasses:
        form = state.forms[nc.name]
        name = e(nc.name)
        base = f'data-action="form" data-name="{name}"'
        cells = [f"<b>{name}</b>", f'<span class="mono">{e(form.layer or "–")}</span>']
        for field, _head, what in _CHECK_FIELDS:
            label = f"{nc.name}: {what}"
            cells.append(f'<input type="text" class="num" {base} data-field="{field}" '
                         f'value="{e(getattr(form, field))}" aria-label="{e(label)}" '
                         f'title="{e(what)}">')
        cells.append(f'<span class="cv">{e(_class_values(nc))} · clearance '
                     f'{e(_mm(nc.clearance_nm))}</span>')
        rows.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    heads = ["Net class", "Routed on"] + [h for _, h, _ in _CHECK_FIELDS] + ["Class values"]
    return (
        '<details class="panel answers"><summary>What the check uses, per net class</summary>'
        '<div class="scroll"><table class="tbl"><thead><tr>'
        + "".join(f"<th>{e(h)}</th>" for h in heads)
        + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div></details>"
    )


def _findings(state: DialogState, controls: bool) -> str:
    findings = state.check_findings
    if not findings:
        return ('<p class="note">No check yet. Enter a target, a current or a supply voltage '
                "for the classes that need one, then press Check board.</p>")
    date = f'<span class="note">Checked {e(state.check_date)}</span>' if state.check_date else ""
    shown = [f for f in findings if f.verdict != "pass"]
    passed = [f for f in findings if f.verdict == "pass"]
    items = "".join(_finding(f, state, controls) for f in shown)
    if passed:
        inner = "".join(_finding(f, state, controls) for f in passed)
        items += (f'<details class="passed"><summary>{len(passed)} '
                  f'{"check" if len(passed) == 1 else "other checks"} passed</summary>'
                  f"{inner}</details>")
    return f'<div class="findings{" stale" if state.check_stale else ""}">{date}{items}</div>'


def _finding(f: Any, state: DialogState, controls: bool) -> str:
    tone, word = _VERDICT_BADGE.get(f.verdict, ("muted", f.verdict))
    actions = []
    if controls and not state.check_stale:
        if f.can_show:
            actions.append(f'<button type="button" class="btn" data-action="check_show" '
                           f'data-id="{e(f.id)}">Show on board</button>')
        if f.write_field is not None:
            actions.append(f'<button type="button" class="btn primary" data-action="check_write" '
                           f'data-id="{e(f.id)}">Write to {e(f.netclass)}…</button>')
    notes = "".join(f"<li>{e(n)}</li>" for n in f.notes)
    sim = ""
    if f.kind == "impedance" and f.verdict != "not-checked":
        key, _, _, why = state.fs_job(f.id)
        if key and controls and not state.check_stale and not _running(state, key):
            actions.append(f'<button type="button" class="btn" data-action="sim_ask" '
                           f'data-key="{e(key)}">Check with the field solver</button>')
        if key:
            sim = run_panel(state, key, controls, beside=_beside(state, f))
    return (
        f'<article class="panel finding {e(f.verdict)}">'
        f'<div class="what"><span class="eyebrow">{e(f.kind.replace("-", " "))}</span>'
        f'<span class="badge {tone}">{e(word)}</span></div>'
        f'<div class="title">{e(f.title)}</div>'
        + (f'<div class="fix">{e(f.fix)}</div>' if f.fix else "")
        + (f'<div class="why">{e(f.why)}</div>' if f.why and f.verdict != "pass" else "")
        + (f'<ul class="fnotes">{notes}</ul>' if notes else "")
        + (f'<div class="meta">{e(f.formula)}</div>' if f.formula else "")
        + (f'<div class="actions">{"".join(actions)}</div>' if actions else "")
        + sim
        + "</article>"
    )


# ── Simulations (openspec kicad-simulations) ─────────────────────────────────


def _running(state: DialogState, key: str) -> bool:
    """A run of *key* is waiting or running in this window: no second one is offered."""
    return any(k == key for k, _ in state.sim_poll_targets())


def _beside(state: DialogState, finding: Any) -> str:
    """What the solver's value is shown beside: the formula's fix, else the class's value."""
    if finding.write_mm is not None:
        return f"formula {float(finding.write_mm):.3f} mm"
    plan = state.check_plan_cache
    target = plan.targets.get(finding.id) if plan is not None else None
    if target is not None and target.present_mm is not None:
        return f"class now {float(target.present_mm):.3f} mm"
    return ""


def run_panel(state: DialogState, key: str, controls: bool, beside: str = "") -> str:
    """One simulation's panel, by its state (D4); replaced alone on each poll."""
    from rftools_kicad.dialog_logic import (
        FREE_QUEUE_TEXT,
        GO_PRO_URL,
        STARTING_TEXT,
        run_is_paid,
        waits_behind_others,
    )

    entry = state.sims.get(key)
    body = ""
    if entry:
        status = entry.get("status")
        cancel = (f'<button type="button" class="btn ghost" data-action="sim_cancel" '
                  f'data-key="{e(key)}">Cancel</button>' if controls else "")
        if status == "refused":
            body = f'<div class="callout warn">{e(entry.get("error"))}</div>'
        elif status in ("queued", "submitting", "processing") and entry.get("watching") is False:
            body = ('<p class="note">Running on rftools.io; its call is spent. The result will '
                    "appear here when you next open the plugin.</p>")
        elif status in ("queued", "submitting"):
            if run_is_paid(entry):
                body = f'<p class="run">Starting the run…</p>{cancel}'
            elif waits_behind_others(entry):
                pos, total = entry.get("queuePosition"), entry.get("queueTotal")
                head = f"<b>#{e(pos)}</b> of {e(total or pos)} in the free queue"
                pro = (f' <a href="#" class="go-pro" data-action="open" data-href="{GO_PRO_URL}">'
                       "Go Pro →</a>" if controls else "")
                body = (f'<p class="run queue">{head} · {e(FREE_QUEUE_TEXT)}{pro}</p>{cancel}')
            else:
                body = f'<p class="run">{e(STARTING_TEXT)}</p>{cancel}'
        elif status == "processing":
            stage = f" ({e(entry.get('stage'))})" if entry.get("stage") else ""
            body = f'<p class="run">Running…{stage}</p>{cancel}'
        elif status == "completed" and entry.get("summary"):
            body = _sim_result(state, key, entry, controls, beside)
        elif status in ("failed", "expired"):
            body = f'<div class="callout warn">{e(entry.get("error"))}</div>'
    return f'<div class="run-panel" data-run-panel="{e(key)}">{body}</div>'


def _sim_result(state: DialogState, key: str, entry: dict, controls: bool,
                beside: str) -> str:
    from rftools_kicad.simulations import FIELD_SOLVER, hz_text

    s, meta = entry["summary"], entry.get("meta") or {}
    stale = state.sim_stale(key)
    when = f'<span class="note">{e(entry.get("date"))}' + (
        " · made for the board's old values" if stale else "") + "</span>"
    notes = "".join(f"<li>{e(n)}</li>" for n in s.get("notes") or ())
    notes = f'<ul class="fnotes">{notes}</ul>' if notes else ""
    if entry.get("kind") == FIELD_SOLVER:
        what = "gap" if meta.get("solveFor") == "spacing" else "width"
        value = s.get("value_mm")
        line = (f"Field solver: {what} for {e(meta.get('target'))} Ω "
                f"<b>{value:.3f} mm</b>" if value is not None else "Field solver: no solution")
        if beside and value is not None:
            line += f" ({e(beside)})"
        facts = []
        if s.get("achieved") is not None:
            facts.append(f"{s['achieved']:.2f} Ω")
        if s.get("eps") is not None:
            facts.append(f"εeff {s['eps']:.3f}")
        if s.get("loss") is not None:
            facts.append(f"{s['loss']:.2f} dB/m at {hz_text(s.get('frequency'))}")
        if s.get("uncertainty"):
            facts.append(f"±{s['uncertainty'] * 100:.2g} %")
        gap = (f'<p class="note">Keep {s["cpwGap"]:.3f} mm to the ground pour: the solve '
               "widened the track between fixed grounds.</p>" if s.get("cpwGap") else "")
        write = ""
        if controls and not stale and value is not None and s.get("reachable", True):
            netclass = key.split(":")[1]
            write = (f'<button type="button" class="btn primary" data-action="sim_write" '
                     f'data-key="{e(key)}">Write to {e(netclass)}…</button>')
        return (f'<div class="sim-result"><p>{line}</p><p class="note">{e(" · ".join(facts))}'
                f"</p>{gap}{notes}<div class=\"actions\">{write}</div>{when}</div>")
    verdict = (f"Target {s.get('target', 0):.3g} mΩ met across the band" if s.get("passes") else
               f"Target {s.get('target', 0):.3g} mΩ not met: worst "
               f"+{(s.get('violation') or 0):.1f} dB at {hz_text(s.get('worstHz'))}")
    caps = ", ".join(s.get("caps") or ()) or "no capacitors"
    return (f'<div class="sim-result"><p><b>{e(verdict)}</b></p>'
            f'<p>Recommended decoupling: {e(caps)}</p>{s.get("plot") or ""}{notes}{when}</div>')


def _power_delivery(state: DialogState, controls: bool) -> str:
    """The power classes with a supply voltage: their questions, run and result (D3)."""
    from rftools_kicad.simulations import plane_pairs

    classes = state.pdn_classes()
    if not classes:
        return ""
    pairs = plane_pairs(state.model)
    choices = state.footprint_choices()
    rows = []
    for name, why in classes:
        key = f"pdn:{name}"
        base = f'data-action="load" data-name="{e(name)}"'
        if why:
            rows.append(f'<article class="panel finding"><div class="title">{e(name)}: '
                        f'{e(why)}</div></article>')
            continue
        load = state.load_answer(name, "load")
        options = '<option value="">Choose the load…</option>' + "".join(
            f'<option value="{e(f.reference)}"{" selected" if f.reference == load else ""}>'
            f"{e(f.reference)}</option>" for f in choices)
        default = state.pdn_pair(name)
        chosen = state.load_answer(name, "pair") or ("|".join(default) if default else "")
        pair_options = "".join(
            f'<option value="{e(u)}|{e(lo)}"{" selected" if f"{u}|{lo}" == chosen else ""}>'
            f"{e(u)} / {e(lo)} ({sep * 1e3:.3f} mm)</option>" for u, lo, sep in pairs)
        inputs = (
            f'<label class="check">Load <select {base} data-field="load">{options}</select></label>'
            f'<button type="button" class="btn" data-action="use_selection" data-name="{e(name)}">'
            "Use selection</button>"
            f'<label class="check">Transient current <input type="text" class="num" {base} '
            f'data-field="current" value="{e(state.load_answer(name, "current"))}" '
            f'aria-label="{e(name)}: transient current"> A</label>'
            f'<label class="check">Ripple <input type="text" class="num" {base} '
            'data-field="ripple" '
            f'value="{e(state.load_answer(name, "ripple", "5"))}" '
            f'aria-label="{e(name)}: allowed ripple"> %</label>'
            f'<label class="check">Planes <select {base} data-field="pair">{pair_options}</select>'
            "</label>"
        ) if controls else ""
        run = (f'<button type="button" class="btn primary" data-action="sim_ask" '
               f'data-key="{e(key)}">Simulate power delivery</button>'
               if controls and not _running(state, key) else "")
        voltage = e(state.forms[name].voltage)
        rows.append(
            f'<article class="panel finding"><div class="what"><span class="eyebrow">power '
            f'delivery</span></div><div class="title">{e(name)} ({voltage} V)</div>'
            f'<div class="form-row pdn">{inputs}</div><div class="actions">{run}</div>'
            f"{run_panel(state, key, controls)}</article>"
        )
    return '<div class="head"><h2>Power delivery</h2></div>' + "".join(rows)


def _classes(session: Session, controls: bool) -> str:
    state = session.state
    layers = state.trace_layers()
    mask = (
        '<label class="check" title="Computes outer layers with controlled-impedance under the '
        "stackup's solder mask instead of as bare microstrip.\"><input type=\"checkbox\" "
        'data-action="mask"'
        + (" checked" if state.solder_mask_cover else "")
        + "> Outer layers under their solder mask</label>"
    )
    grid = (
        '<label class="check">Manufacturing grid <input type="text" class="num" '
        f'data-action="grid" value="{e(state.grid_text)}"> mm</label>'
        '<label class="check" title="How much a current may heat its trace: the widths for a '
        'current are computed for this rise.">Temperature rise <input type="text" class="num" '
        f'data-action="rise" value="{e(state.temp_rise_text)}"> °C</label>'
    )
    head_cells = ("Net class", "Routed on", "Also on", "Z₀", "Z₀ target Ω", "Zdiff target Ω",
                  "CPW gap mm", "Current A", "Via", "Class values (mm)")
    rows = []
    for nc in state.netclasses:
        form = state.forms[nc.name]
        name = e(nc.name)
        base = f'data-action="form" data-name="{name}"'
        options = "".join(
            f'<option value="{e(layer)}"{" selected" if layer == form.layer else ""}>'
            f"{e(layer)}</option>"
            for layer in layers
        ) or "<option>(no signal layer)</option>"
        also = "".join(
            f'<label><input type="checkbox" {base} data-field="extra_layers" '
            f'value="{e(layer)}"{" checked" if layer in form.extra_layers else ""}> '
            f"{e(layer)}</label>"
            for layer in layers if layer != form.layer
        )
        count = f" {len(form.extra_layers)}" if form.extra_layers else ""
        cells = [
            f'<label class="check"><input type="checkbox" {base} data-field="selected"'
            f'{" checked" if form.selected else ""}> {name}</label>',
            f'<select {base} data-field="layer"{"" if layers else " disabled"}>{options}</select>',
            f'<details class="also"><summary>Also on{count}…</summary>{also}</details>'
            if len(layers) > 1 else "",
            f'<input type="checkbox" {base} data-field="single_ended"'
            f'{" checked" if form.single_ended else ""} title="Impedance at the class\'s '
            'current track width">',
        ]
        for field, _unit in _FORM_FIELDS:
            label = f"{name}: {_FIELD_NAMES[field]}"
            cells.append(f'<input type="text" class="num" {base} data-field="{field}" '
                         f'value="{e(getattr(form, field))}" aria-label="{e(label)}">')
        cells.append(f'<input type="checkbox" {base} data-field="via"'
                     f'{" checked" if form.via else ""} title="Via impedance, capacitance, '
                     'inductance and current capacity">')
        cells.append(f'<span class="cv">{e(_class_values(nc))}</span>')
        rows.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    table = (
        '<div class="panel scroll"><table class="tbl"><thead><tr>'
        + "".join(f"<th>{e(h)}</th>" for h in head_cells)
        + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
    )
    return (
        '<div class="head"><h1>Net classes</h1><p>Tick the classes to compute. A class is '
        "board-wide but an impedance width is per layer: the width written to a class is the "
        "one for the layer it is routed on. Targets, gap and current are optional. A coplanar "
        "gap computes outer layers as grounded coplanar waveguide. Each computation is one API "
        "call; repeats are answered from the cache for free.</p></div>"
        f'<div class="panel form-row">{mask}{grid}</div>{table}'
    )


def _class_values(nc: Any) -> str:
    def mm(nm: int | None) -> str:
        return "–" if nm is None else f"{nm / 1e6:g}"

    return (
        f"track {mm(nc.track_width_nm)} · pair {mm(nc.diff_pair_width_nm)}/"
        f"{mm(nc.diff_pair_gap_nm)} · via {mm(nc.via_diameter_nm)}/{mm(nc.via_drill_nm)}"
    )


# ── Step 3: the results ──────────────────────────────────────────────────────


def _results(session: Session, controls: bool) -> str:
    state = session.state
    head = (
        '<div class="head"><h1>Results</h1><p>Every number is the one rftools.io\'s web '
        "calculators give for the same inputs.</p></div>" if controls
        else '<div class="head"><h2>Results</h2></div>'
    )
    stale = (
        f'<div class="callout warn">{e(state.stale_reason or STALE_LAYERS)}</div>'
        if state.results_stale else ""
    )
    if not state.results:
        body = '<p class="note">Nothing was computed.</p>'
    else:
        body = '<div class="cards">' + "".join(_card(row) for row in state.results) + "</div>"
    # Above the cards: after a 402 mid-run the reason and the way to more calls
    # were below a wall of empty cards (review 2026-12-05).
    refusals = "".join(_refusal_callout(r, controls) for r in state.refusals)
    if refusals:
        refusals = '<div class="head"><h2>Refusals</h2></div>' + refusals
    return head + stale + refusals + body


def _refusal_callout(refusal: Any, controls: bool) -> str:
    """A refusal's explanation; a spent allowance adds "See plans", which opens the
    pricing page (openspec free-allowance, D9). The report, without controls, keeps
    the address in the text alone."""
    plans = (f'<button type="button" class="btn" data-action="open" data-href="{e(PLANS_URL)}">'
             "See plans</button>" if controls and offers_plans(refusal) else "")
    return f'<div class="callout warn">{e(refusal.message)}{plans}</div>'


def split_value(text: str) -> tuple:
    """("0.4907 mm", "rftools thermal model (board-specific)") from the row's text."""
    head, sep, rest = text.partition(", ")
    if sep and any(ch.isdigit() for ch in head):
        return head, rest
    return text, ""


def _badges(row: Any) -> str:
    """The card's verdict, then "cached": a cached result outside its range kept only a
    "cached" badge, and an outside one was shown in the green "in range" style with the
    whole range text in it (review 2026-12-05). The full range stays in the meta line."""
    if row.status != OK:
        verdict = f'<span class="badge warn">{e(row.status)}</span>'
    elif row.range == "inside":
        verdict = '<span class="badge pass">in range</span>'
    elif row.range:
        verdict = '<span class="badge warn">out of range</span>'
    else:
        verdict = ""
    return verdict + ('<span class="badge muted">cached</span>' if row.cached else "")


def _card(row: Any) -> str:
    ok = row.status == OK
    badge = _badges(row)
    value, method = split_value(row.suggested or row.achieved or "–")
    reads = []
    if row.suggested and row.achieved:
        reads.append(("Achieved", row.achieved))
    if row.current:
        reads.append(("Class now", row.current))
    reads_html = "".join(f"<div><span>{e(k)}</span><b>{e(v)}</b></div>" for k, v in reads)
    meta = " · ".join(e(x) for x in (row.formula, row.range and f"range {row.range}",
                                     row.engine, "cached" if row.cached else "") if x)
    return (
        f'<article class="panel card{"" if ok else " bad"}">'
        f'<div class="who"><span class="cls">{e(row.netclass)}</span>'
        f'<span class="on">{e(row.layer or "board")}</span></div>'
        f'<div class="what"><span class="eyebrow">{e(row.label)}</span>{badge}</div>'
        f'<div class="big">{e(value)}</div>'
        + (f'<div class="method">{e(method)}</div>' if method else "")
        + (f'<div class="reads">{reads_html}</div>' if reads_html else "")
        + (f'<div class="notes">{e(row.note)}</div>' if row.note else "")
        + (f'<div class="meta">{meta}</div>' if meta else "")
        + "</article>"
    )


# ── Footer ───────────────────────────────────────────────────────────────────


def _footer(session: Session, budget_line: str | None) -> str:
    state = session.state
    if session.step == "check":
        info = [f"<span>{e(state.check_cost_line())}</span>"]
    else:
        info = [f"<span>{e(budget_line or state.budget_line())}</span>"]
        info += [f'<span class="warn-text">{e(err)}</span>' for err in state.errors()]
    mode, reason = state.write_mode()
    if mode == MANUAL and reason:
        info.append(f'<span class="warn-text">{e(reason)}</span>')
    buttons = ['<button type="button" class="btn ghost" data-action="close">Close</button>']
    step = session.step
    if step == "layers":
        buttons.append('<button type="button" class="btn" data-action="step" '
                       'data-step="classes">Net classes →</button>')
        buttons.append('<button type="button" class="btn primary" data-action="step" '
                       'data-step="check">Check board →</button>')
    elif step == "check":
        buttons.append('<button type="button" class="btn" data-action="step" '
                       'data-step="layers">← Layer model</button>')
        buttons.append('<button type="button" class="btn" data-action="step" '
                       'data-step="classes">Net classes →</button>')
        buttons.append('<button type="button" class="btn primary" data-action="check_run">'
                       "Check board</button>")
    elif step == "classes":
        buttons.append('<button type="button" class="btn" data-action="step" '
                       'data-step="layers">← Layer model</button>')
        buttons.append('<button type="button" class="btn primary" data-action="run">'
                       "Run</button>")
    else:
        can_write = bool(state.results) and not state.results_stale and mode is not None
        manual = mode == MANUAL
        disabled = "" if can_write else " disabled"
        buttons.append('<button type="button" class="btn" data-action="restore">'
                       f'{"Previous values…" if manual else "Restore…"}</button>')
        why = e(reason or "Preview the widths and gaps, then confirm.")
        buttons.append(f'<button type="button" class="btn" data-action="write"{disabled} '
                       f'title="{why}">'
                       f'{"Values for Board Setup…" if manual else "Write to net classes…"}'
                       "</button>")
        buttons.append('<button type="button" class="btn primary" data-action="run">'
                       "Run again</button>")
    return (f'<div class="info">{"".join(info)}</div>'
            f'<div class="actions">{"".join(buttons)}</div>')


# ── Panels ───────────────────────────────────────────────────────────────────


def _panel(session: Session) -> str:
    state = session.state
    kind = session.panel
    if kind == "key":
        body = (
            '<div class="sh"><div class="eyebrow">API key</div><h2>Connect to rftools.io</h2>'
            f"<p>{e(state.key_status())}</p><p>The plugin computes through rftools.io's API, "
            "with the same calculators as the website. Computing again what was already "
            "computed is answered from the cache, for free.</p></div>"
            '<div class="keyrow">'
            f'<button type="button" class="btn primary" data-action="get_key" '
            f'data-href="{e(state.services.key_url)}" title="{e(state.services.key_url)}">'
            "Get a free key ↗</button>"
            '<input type="password" id="key-field" autocomplete="off" '
            'placeholder="Paste your key · rfc_…" aria-label="API key">'
            '<button type="button" class="btn" data-action="save_key">Save key</button>'
            + ('<button type="button" class="btn ghost" data-action="forget_key" '
               'title="Remove the saved key from this computer">Forget key</button>'
               if state.services.settings.key_source == "settings" else "")
            +
            '<button type="button" class="btn ghost" data-action="check_allowance" '
            'title="Reads the calls left this month. Reading it is free.">'
            "Check allowance</button></div>"
            + (f'<div class="keyrow"><span class="{_notice_class(session)}">'
               f"{e(session.notice)}</span></div>" if session.notice else "")
            + '<div class="trust"><span><b>Only calculator inputs are sent</b>: a calculator '
            "name and numbers, never the board file, net, class or layer names, or the project."
            "</span><span><b>Your key stays on this computer</b>, in a settings file only you "
            "can read.</span></div>"
            '<div class="sf"><span class="spacer"></span><button type="button" class="btn" '
            'data-action="close_panel">Close</button></div>'
        )
    elif kind == "confirm_run":
        body = (
            f'<div class="sh"><h2>Run</h2><p>{e(session.notice)}</p></div>'
            '<div class="sf"><span class="spacer"></span>'
            '<button type="button" class="btn ghost" data-action="close_panel">Cancel</button>'
            '<button type="button" class="btn primary" data-action="run_confirmed">Run now'
            "</button></div>"
        )
    elif kind == "confirm_sim":
        body = (
            f'<div class="sh"><h2>Run the simulation</h2><p>{e(session.notice)}</p></div>'
            '<div class="sf"><span class="spacer"></span>'
            '<button type="button" class="btn ghost" data-action="close_panel">Cancel</button>'
            f'<button type="button" class="btn primary" data-action="sim_run" '
            f'data-key="{e(session.sim_key)}">Run</button></div>'
        )
    elif kind in ("write", "restore", "values"):
        body = _preview_panel(session)
    else:  # notice
        cls = "warn-text" if session.notice_error else ""
        body = (
            f'<div class="sh"><h2>{e(TITLE)}</h2><p class="{cls}">{e(session.notice)}</p></div>'
            '<div class="sf"><span class="spacer"></span><button type="button" '
            'class="btn primary" data-action="close_panel">OK</button></div>'
        )
    sheet = f'<div class="sheet" role="dialog" aria-modal="true">{body}</div>'
    return f'<div class="scrim">{sheet}</div>'


def _notice_class(session: Session) -> str:
    return "warn-text" if session.notice_error else "note"


def _preview_panel(session: Session) -> str:
    from rftools_kicad import netclasses as N

    preview = session.preview
    restore = preview.action == N.ACTION_RESTORE
    manual = bool(preview.manual)
    if manual:
        title = "Previous net-class values" if restore else "Net-class values for Board Setup"
        intro = f"{preview.manual} Keep this window open while you enter them, or copy them."
        heads = ("Net class", "Board Setup column", "Current", "Enter")
        labels = N.BOARD_SETUP_COLUMNS
    else:
        title = "Restore net classes" if restore else "Write to net classes"
        intro = (
            "Only the values marked below change: track width, differential-pair width and "
            "differential-pair gap. Every other setting of every class stays as it is. The "
            "previous values are recorded, so Restore can write them back."
        )
        heads = ("Net class", "Field", "Current", "Restored to" if restore else "Proposed")
        labels = N.FIELD_LABELS
    rows = []
    for netclass in preview.classes:
        for label, current, proposed, changes in netclass.rows(labels):
            cls = ' class="changed"' if changes else ""
            rows.append(f"<tr><td>{e(netclass.netclass)}</td><td>{e(label)}</td>"
                        f"<td>{e(current)}</td><td{cls}>{e(proposed)}</td></tr>")
    notes = "".join(f"<p>{e(n)}</p>" for n in preview.notes)
    if manual:
        actions = (
            '<button type="button" class="btn" data-action="copy_values">Copy values</button>'
            f'<span class="note">{e(session.notice)}</span><span class="spacer"></span>'
            '<button type="button" class="btn primary" data-action="close_panel">Close</button>'
        )
    else:
        count = len(preview.classes)
        verb = "Restore" if restore else "Write"
        actions = (
            '<span class="spacer"></span>'
            '<button type="button" class="btn ghost" data-action="close_panel">Cancel</button>'
            f'<button type="button" class="btn primary" data-action="confirm">{verb} {count} '
            f'class{"" if count == 1 else "es"}</button>'
        )
    return (
        f'<div class="sh"><h2>{e(title)}</h2><p>{e(intro)}</p></div>'
        '<div class="scroll"><table class="tbl"><thead><tr>'
        + "".join(f"<th>{e(h)}</th>" for h in heads)
        + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
        + (f'<div class="sh">{notes}</div>' if notes else "")
        + f'<div class="sf">{actions}</div>'
    )


# ── The browser report ───────────────────────────────────────────────────────


def _report_main(
    session: Session, notes: Sequence[str], budget_line: str | None, intro: str = ""
) -> str:
    state = session.state
    parts = [
        f'<div class="head"><h1>{e(TITLE)}</h1><p>Plugin {e(__version__)}. '
        f"{e(state.key_status())}</p></div>"
    ]
    if intro:
        parts.append(f'<p class="note">{e(intro)}</p>')
    parts += [f'<div class="callout warn">{e(n)}</div>' for n in notes]
    parts.append(_layers(session, controls=False))
    parts.append('<div class="head"><h2>Net classes</h2></div>')
    parts.append(_simple_table(
        ("Net class", "Track width", "Diff pair width / gap", "Clearance", "Via pad / drill"),
        [(nc.name, _mm(nc.track_width_nm),
          f"{_mm(nc.diff_pair_width_nm)} / {_mm(nc.diff_pair_gap_nm)}",
          _mm(nc.clearance_nm), f"{_mm(nc.via_diameter_nm)} / {_mm(nc.via_drill_nm)}")
         for nc in state.netclasses],
    ))
    parts.append('<div class="head"><h2>Planned calculations</h2></div>')
    parts.append(f"<p>{e(budget_line or state.budget_line())}</p>")
    parts.append('<p class="note">Sent to rftools.io for each: the calculator and these numbers, '
                 "never the board, its names or the project.</p>")
    parts.append(_simple_table(("Net class", "Layer", "Figure", "Calculator", "Inputs"),
                               state.planned_rows()))
    parts.append(_results(session, controls=False))
    # The last board check kept for this project, as it was: the report never runs one.
    if state.check_findings:
        parts.append('<div class="head"><h2>Last board check</h2></div>')
        if state.check_stale:
            parts.append(f'<div class="callout warn">The board changed since this check '
                         f'({e(state.check_date)}).</div>')
        parts.append(_findings(state, controls=False))
    if any(k.startswith("pdn:") for k in state.sims):
        parts.append(_power_delivery(state, controls=False))
    return "".join(parts)


def _report_footer() -> str:
    return (
        '<div class="info"><span>Nothing was written to the board or the project. Privacy: '
        f'<a href="{e(PRIVACY_URL)}">{e(PRIVACY_URL)}</a></span></div>'
    )


def _simple_table(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    return (
        '<div class="panel scroll"><table class="tbl"><thead><tr>'
        + "".join(f"<th>{e(h)}</th>" for h in head) + "</tr></thead><tbody>"
        + "".join("<tr>" + "".join(f"<td>{e(c)}</td>" for c in row) + "</tr>" for row in rows)
        + "</tbody></table></div>"
    )


def _mm(nm: int | None) -> str:
    return "not set" if nm is None else f"{nm / 1e6:g} mm"


# ── Actions: what the page posts back (task 5.3) ─────────────────────────────


class UiPort(Protocol):
    """What the window does for an action: the browser, the clipboard, closing."""

    def open_url(self, url: str) -> bool: ...

    def copy(self, text: str) -> bool: ...

    def close(self) -> None: ...

    def progress(self, done: int, count: int, label: str) -> None: ...

    def progress_done(self) -> None: ...


@dataclass(frozen=True)
class Update:
    """The regions to render again after an action, and whether to close."""

    regions: tuple = ()
    close: bool = False
    #: Class-form boxes whose state the plugin changed: ``(class, field, on)``.
    #: They are set in place, so a field being typed in is never re-rendered.
    checks: tuple = ()
    #: Run panels to replace alone (openspec kicad-simulations, D4).
    panels: tuple = ()


ALL = REGIONS
_FORM_BOOLS = ("selected", "single_ended", "via")
_FORM_TEXTS = ("impedance_target", "diff_target", "cpw_gap", "current", "layer")
#: The board check's answers, kept per project (DialogState.set_answer).
_ANSWER_TEXTS = ("voltage", "rise_ns")


def start(state: DialogState) -> Session:
    """The window as it opens: on the layer model, with the key panel if there is no key."""
    return Session(state, panel=None if state.has_key else "key")


def handle(session: Session, message: Any, ui: UiPort) -> Update:
    """Do what the page asked, through the same DialogState calls as dialog.py."""
    action = _ACTIONS.get(str(message.get("action") or ""))
    return action(session, message, ui) if action else Update(())


def _notice(session: Session, text: str, error: bool = False) -> Update:
    session.panel, session.notice, session.notice_error = "notice", text, error
    session.preview = None
    return Update(("header", "footer", "panel"))


def _step(session: Session, message: Any, ui: UiPort) -> Update:
    step = str(message.get("step") or "")
    if step not in STEPS:
        return Update(())
    session.step, session.panel = step, None
    return Update(ALL)


def _plane(session: Session, message: Any, ui: UiPort) -> Update:
    layer = str(message.get("layer") or "")
    if layer not in session.state.model.copper_names:
        return Update(())
    session.state.set_plane(layer, str(message.get("plane")) in ("1", "true", "True"))
    return Update(("main", "footer"))


def _reset_planes(session: Session, message: Any, ui: UiPort) -> Update:
    session.state.reset_planes()
    return Update(("main", "footer"))


def _form(session: Session, message: Any, ui: UiPort) -> Update:
    """A field of the class form; the browser shows the value already, so main stays."""
    state, name, field = session.state, str(message.get("name")), str(message.get("field"))
    if name not in state.forms:
        return Update(())
    value = message.get("value")
    before = state.forms[name]
    if field in _FORM_BOOLS:
        state.set_form(name, **{field: bool(value)})
    elif field in _ANSWER_TEXTS:
        state.set_answer(name, **{field: "" if value is None else str(value)})
        return Update(("footer",))
    elif field in _FORM_TEXTS:
        state.set_form(name, **{field: "" if value is None else str(value)})
        if field == "layer":  # a select, not typed in: its row's Also-on list changes
            return Update(("main", "footer"))
    elif field == "extra_layers":
        layers = state.trace_layers()
        state.set_form(name, extra_layers=tuple(x for x in (value or ()) if x in layers))
    else:
        return Update(())
    after = state.forms[name]
    checks = tuple(
        (name, box, getattr(after, box))
        for box in ("selected", "single_ended")
        if box != field and getattr(before, box) != getattr(after, box)
    )
    return Update(("footer",), checks=checks)


def _mask(session: Session, message: Any, ui: UiPort) -> Update:
    session.state.solder_mask_cover = bool(message.get("on"))
    return Update(("footer",))


def _grid(session: Session, message: Any, ui: UiPort) -> Update:
    session.state.grid_text = str(message.get("text") or "")
    return Update(("footer",))


def _rise(session: Session, message: Any, ui: UiPort) -> Update:
    session.state.temp_rise_text = str(message.get("text") or "")
    return Update(("footer",))


def _run(session: Session, message: Any, ui: UiPort) -> Update:
    """dialog.on_run's first half: the free usage read, then the check."""
    state = session.state
    state.refresh_usage()
    ok, text = state.run_check()
    if not ok and not state.has_key:  # the key panel is where a key is set
        session.panel, session.notice, session.notice_error = "key", text, False
        return Update(("header", "footer", "panel"))
    if not ok:
        return _notice(session, text)
    session.panel, session.notice, session.notice_error = "confirm_run", text, False
    return Update(("header", "footer", "panel"))


def _run_confirmed(session: Session, message: Any, ui: UiPort) -> Update:
    """The run the confirmation panel offered; a second click finds no panel and does nothing."""
    if session.panel != "confirm_run":
        return Update(())
    state = session.state
    try:
        summary = state.run(lambda done, count, label: ui.progress(done, count, label or ""))
    except Exception as exc:  # a connection lost mid-run, for one
        _notice(session, f"The run failed ({type(exc).__name__}: {exc}).", error=True)
        return Update(ALL)
    finally:
        done = getattr(ui, "progress_done", None)
        if callable(done):
            done()
    session.step, session.panel, session.notice = "results", None, ""
    refused = _auth_refusal(state)
    if refused:
        session.panel, session.notice, session.notice_error = "key", refused, True
    elif summary.message:
        _notice(session, summary.message, error=True)
    return Update(ALL)


def _auth_refusal(state: DialogState) -> str:
    """The message of a refusal for the key (401/403), from the run or the usage read."""
    from rftools_kicad.api import AUTH

    refusals = [r.refusal for r in state.results if getattr(r, "refusal", None) is not None]
    refusals.append(state.usage_refusal)
    return next((r.message for r in refusals if r is not None and r.kind == AUTH), "")


def _key(session: Session, message: Any, ui: UiPort) -> Update:
    session.panel, session.notice, session.notice_error = "key", "", False
    return Update(("panel",))


def _get_key(session: Session, message: Any, ui: UiPort) -> Update:
    """dialog.on_get_key: open the key link; when no browser opens, copy it."""
    url = session.state.services.key_url
    if ui.open_url(url):
        return Update(())
    how = ("It is copied to the clipboard; paste it into your browser." if ui.copy(url)
           else "Copy it into your browser.")
    session.panel, session.notice_error = "key", False
    session.notice = f"Your browser could not be opened from KiCad. {url} {how}"
    return Update(("panel",))


def _save_key(session: Session, message: Any, ui: UiPort) -> Update:
    key = str(message.get("text") or "")
    if session.panel != "key" or not key.strip():  # a double click posts an empty field
        return Update(())
    saved, text = session.state.save_key(key)
    session.panel, session.notice, session.notice_error = "key", text, not saved
    return Update(("header", "footer", "panel"))


def _forget_key(session: Session, message: Any, ui: UiPort) -> Update:
    if session.panel != "key":
        return Update(())
    text = session.state.forget_key()
    session.panel, session.notice, session.notice_error = "key", text, False
    return Update(("header", "footer", "panel"))


def _check_allowance(session: Session, message: Any, ui: UiPort) -> Update:
    session.state.refresh_usage()
    refused = _auth_refusal(session.state)
    if refused:
        session.panel, session.notice, session.notice_error = "key", refused, True
    return Update(("header", "footer", "panel"))


def _show_preview(session: Session, preview: Any, reason: Any, panel: str) -> Update:
    """dialog._preview: a reason, the values to enter by hand, or the write to confirm."""
    if preview is None:
        return _notice(session, reason or "")
    session.preview, session.notice, session.notice_error = preview, "", False
    session.panel = "values" if preview.manual else panel
    return Update(("panel",))


def _write(session: Session, message: Any, ui: UiPort) -> Update:
    return _show_preview(session, *session.state.preview(), panel="write")


def _restore(session: Session, message: Any, ui: UiPort) -> Update:
    return _show_preview(session, *session.state.restore_preview(), panel="restore")


def _confirm(session: Session, message: Any, ui: UiPort) -> Update:
    """The user confirmed the preview the panel shows: state.apply, as dialog._write."""
    from rftools_kicad import netclasses as N

    preview = session.preview
    if preview is None or preview.manual or session.panel not in ("write", "restore"):
        return Update(())
    result = session.state.apply(preview, lambda shown: shown is preview)
    if result.cancelled:
        session.panel, session.preview = None, None
        return Update(("panel",))
    _notice(session, result.message, error=not result.applied)
    session.notice_error = result.status == N.STATUS_DAMAGED or not result.applied
    return Update(ALL)


def _copy_values(session: Session, message: Any, ui: UiPort) -> Update:
    if session.preview is None or not session.preview.manual:
        return Update(())
    copied = ui.copy(session.preview.manual_text())
    session.notice = "Copied." if copied else "The clipboard could not be opened."
    return Update(("panel",))


def _check_run(session: Session, message: Any, ui: UiPort) -> Update:
    """Check board: one request (spec: "only when the user asks, at a stated cost")."""
    ui.progress(0, 1, "Checking the board")
    try:
        session.state.run_board_check()
    finally:
        ui.progress_done()
    return Update(ALL)


def _check_show(session: Session, message: Any, ui: UiPort) -> Update:
    text = session.state.show_on_board(str(message.get("id") or ""))
    session.state.check_message = text
    return Update(("main",))


def _check_write(session: Session, message: Any, ui: UiPort) -> Update:
    preview, reason = session.state.check_preview(str(message.get("id") or ""))
    return _show_preview(session, preview, reason, panel="write")


def _sim_ask(session: Session, message: Any, ui: UiPort) -> Update:
    """A simulation's cost and wait, before anything is submitted (spec: "before it starts")."""
    key = str(message.get("key") or "")
    text, why = session.state.sim_estimate(key)
    if text is None:
        return _notice(session, why or "This simulation cannot run.", error=True)
    session.panel, session.notice, session.notice_error = "confirm_sim", text, False
    session.sim_key, session.preview = key, None
    return Update(("panel",))


def _sim_run(session: Session, message: Any, ui: UiPort) -> Update:
    key = str(message.get("key") or session.sim_key)
    session.panel, session.sim_key = None, ""
    session.state.sim_message = ""
    said = session.state.sim_start(key)
    if said != "Submitted.":
        session.state.sim_message = said
    return Update(("main", "header", "panel"))


def _sim_cancel(session: Session, message: Any, ui: UiPort) -> Update:
    key = str(message.get("key") or "")
    session.state.sim_cancel(key)
    return Update(panels=(key,))


def _sim_write(session: Session, message: Any, ui: UiPort) -> Update:
    preview, reason = session.state.sim_preview(str(message.get("key") or ""))
    return _show_preview(session, preview, reason, panel="write")


def _load(session: Session, message: Any, ui: UiPort) -> Update:
    """A power delivery answer: load, current, ripple or plane pair (kept per project)."""
    name, field = str(message.get("name") or ""), str(message.get("field") or "")
    if name in session.state.forms and field in ("load", "current", "ripple", "pair"):
        session.state.set_load(name, **{field: str(message.get("value") or "")})
    return Update(())


def _use_selection(session: Session, message: Any, ui: UiPort) -> Update:
    session.state.sim_message = session.state.use_selection(str(message.get("name") or ""))
    return Update(("main",))


def poll_script(session: Session, keys: Sequence) -> str:
    """The script that replaces only the run panels of *keys* (a tick of the poller)."""
    return update_script(session, (), panels=tuple(keys))


def _close_panel(session: Session, message: Any, ui: UiPort) -> Update:
    session.panel, session.notice, session.notice_error, session.preview = None, "", False, None
    return Update(("panel",))


def _open(session: Session, message: Any, ui: UiPort) -> Update:
    href = str(message.get("href") or "")
    if href.startswith("https://"):
        ui.open_url(href)
    return Update(())


def _close(session: Session, message: Any, ui: UiPort) -> Update:
    return Update((), close=True)  # the window ends its modal loop, once


_ACTIONS = {
    "ready": lambda session, message, ui: Update(()),
    "step": _step, "plane": _plane, "reset_planes": _reset_planes,
    "form": _form, "mask": _mask, "grid": _grid, "rise": _rise,
    "run": _run, "run_confirmed": _run_confirmed,
    "key": _key, "get_key": _get_key, "save_key": _save_key, "forget_key": _forget_key,
    "check_allowance": _check_allowance,
    "write": _write, "restore": _restore, "confirm": _confirm, "copy_values": _copy_values,
    "close_panel": _close_panel, "open": _open, "close": _close,
    "check_run": _check_run, "check_show": _check_show, "check_write": _check_write,
    "sim_ask": _sim_ask, "sim_run": _sim_run, "sim_cancel": _sim_cancel,
    "sim_write": _sim_write, "load": _load, "use_selection": _use_selection,
}


@dataclass(frozen=True)
class Reply:
    """What the window does with a page message: a script to run, close, or ready."""

    script: str | None = None
    close: bool = False
    ready: bool = False


def reply(session: Session, raw: str, ui: UiPort) -> Reply:
    """The page posted *raw* (JSON): handle it and say which regions to replace."""
    try:
        message = json.loads(raw)
    except (TypeError, ValueError):
        return Reply()
    if not isinstance(message, dict):
        return Reply()
    if message.get("action") == "ready":
        return Reply(ready=True)
    update = handle(session, message, ui)
    if update.close:
        return Reply(close=True)
    if not update.regions and not update.checks and not update.panels:
        return Reply()
    return Reply(script=update_script(session, update.regions, update.checks, update.panels))


def update_script(session: Session, names: Sequence[str], checks: Sequence = (),
                  panels: Sequence = ()) -> str:
    """The script that replaces regions *names* with their current HTML, then sets
    the class-form boxes in *checks* (``(class, field, on)``) in place."""
    script = ""
    if names:
        regions = render_regions(session)
        script = f"rftoolsUpdate({json.dumps({name: regions[name] for name in names})});"
    if checks:
        script += f"rftoolsChecks({json.dumps([list(c) for c in checks])});"
    if panels:
        state = session.state
        html = {key: run_panel(state, key, True, beside=_beside_for(state, key))
                for key in panels}
        key_text = session.state.services.settings.api_key
        if key_text:
            html = {k: redact(v, (key_text,)) for k, v in html.items()}
        script += f"rftoolsPanels({json.dumps(html)});"
    return script


def _beside_for(state: DialogState, key: str) -> str:
    for f in state.check_findings:
        if f.kind == "impedance" and state.fs_job(f.id)[0] == key:
            return _beside(state, f)
    return ""
