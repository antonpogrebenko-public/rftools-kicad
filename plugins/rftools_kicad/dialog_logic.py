"""Everything the results dialog decides, with no wx in it (task 4.1).

The wx dialog (:mod:`rftools_kicad.dialog`) and the HTML report
(:mod:`rftools_kicad.report`) are thin views over :class:`DialogState`, which
holds and tests without a display:

(a) the layer model under review: each copper layer, whether it is a
    reference plane (editable; the model is derived again with
    ``LayerModel.with_planes``), the structure computed on it (the model's own
    ``describe()``, which says when plies were combined) and its problems;
(b) the net-class form: per class, whether it is selected, a single-ended and
    a differential target, a coplanar gap, a current for the width it needs
    (the rftools thermal model's board-specific width and IPC-2152 Figure
    5-1), the layer it is routed on (a class is board-wide and a
    width is per layer: the width written is the routing layer's), other
    layers to compute on, and a via check; plus the solder-mask option and the
    manufacturing grid;
(c) the run budget (``budget.plan_run``, counted before any calculation
    request; the allowance comes from the usage endpoint, which is never
    metered) and the key flow (``settings``: the key link, a pasted key checked
    with a usage request before it is saved, only the key's public id shown);
(d) the run: one :class:`ResultRow` per planned figure with the class's
    current value, the suggested value, the value the API achieved, the
    formula reference, the range flag with the bound crossed, the engine
    version and whether the cache answered; refusals are listed (each a
    :class:`Refusal`, so its kind is known: a spent allowance offers the plans
    page, :func:`offers_plans`), and rows computed before a refusal stay;
(e) the net-class write: the proposals the results support, the preview, the
    confirmed write and the restore, all through :mod:`rftools_kicad.netclasses`.
    On a KiCad that cannot take a write (10.0.6 and earlier, or a version
    that cannot be read) the write mode is :data:`MANUAL`: the preview is
    still made, marked with the reason, for entering the values by hand in
    Board Setup, and nothing is written or restored.

``services`` is ``main.Services``: ``api()``, ``save_key(key)``, ``settings``,
``options``, ``grid``, ``cache``, ``key_url``, ``history_path``, ``kicad``,
``board``, ``project``.
"""
from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from rftools_kicad import board_geometry as G
from rftools_kicad import checks as C
from rftools_kicad import netclasses as N
from rftools_kicad import simulations as SIM
from rftools_kicad.api import (
    QUOTA,
    Api,
    Figure,
    Refusal,
    bank_calls_left,
    calls_total,
    merge_usage,
    month_calls_left,
    normalise_usage,
    read_figure,
)
from rftools_kicad.budget import (
    FIGURE_CURRENT,
    FIGURE_DIFF_IMPEDANCE,
    FIGURE_GAP_FOR_TARGET,
    FIGURE_IMPEDANCE,
    FIGURE_VIA,
    FIGURE_WIDTH_FOR_TARGET,
    Budget,
    ClassRequest,
    Plan,
    PlannedItem,
    plan_run,
    run_order,
)
from rftools_kicad.mapping import (
    CALCULATORS,
    COPLANAR,
    COVERED_MICROSTRIP,
    METHOD_BOARD,
    METHOD_CHART,
    SOLVE,
    Computation,
    CurrentWidths,
    NetClassValues,
    current_widths,
)
from rftools_kicad.settings import SOURCE_ENVIRONMENT, KeyError_, public_id, redact
from rftools_kicad.solve import DEFAULT_GRID_MM, TargetResult, run_target
from rftools_kicad.stackup import (
    NM_PER_MM,
    PLANES_FROM_ADJACENCY,
    PLANES_FROM_ROLES,
    LayerModel,
)

#: The results table's columns, in order (:meth:`ResultRow.cells`).
COLUMNS = (
    "Net class", "Layer", "Figure", "Current", "Suggested", "Achieved",
    "Formula", "Range", "Engine", "Cache",
)

OK = "ok"
REFUSED = "refused"
PROBLEM = "problem"
UNREACHABLE = "unreachable"
SKIPPED = "skipped"

#: The largest manufacturing grid accepted, mm.
MAX_GRID_MM = 1.0
#: trace-width-current's allowed temperature rise, °C (its catalogue bounds).
MIN_TEMP_RISE_C, MAX_TEMP_RISE_C = 1.0, 100.0

#: How net-class values reach KiCad (:meth:`DialogState.write_mode`).
WRITE = "write"  # the plugin writes them, after a preview and a confirmation
log = logging.getLogger(__name__)

MANUAL = "manual"  # this KiCad cannot take a write: the user enters them in Board Setup

_UNREAD = object()

PLANE_SOURCE_TEXT = {
    PLANES_FROM_ADJACENCY: (
        "KiCad does not say which copper layers are planes, so until you choose, every "
        "layer is computed as a signal layer against its neighbours, and no copper plane is "
        "credited under a current. A tick means a solid reference plane that carries no "
        "traces. To choose, leave ticked only the layers that are planes: the unticked ones "
        "are then computed against them."
    ),
    PLANES_FROM_ROLES: "Planes proposed from the layers' types (power or mixed).",
    "override": (
        "Planes as you chose them: ticked layers are reference planes, unticked layers are "
        "computed against them."
    ),
}

STALE_LAYERS = "The layer model changed after this run: run again before writing widths."
STALE_CLASSES = (
    "The net classes changed after this run: run again to see the figures at their new "
    "values (a target already solved is answered from the cache)."
)

#: Added on a two-layer board, where unticking reads as "this is a signal layer"
#: but leaves the other side as its only plane (install test 2026-12-05).
TWO_LAYER_TEXT = (
    " On a two-layer board, leave both ticked unless one side is a solid pour: each side is "
    "then computed against the other. Unticking both leaves nothing to compute against."
)
#: An override that leaves no layer to compute on.
NO_TRACE_LAYER_TEXT = (
    "Every copper layer is marked as a plane, so nothing is computed. Untick the layers "
    "that carry traces, or reset to the proposal."
)


# ── Form values ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ClassForm:
    """What the user entered for one net class. Numbers are kept as typed."""

    name: str
    selected: bool = False
    #: Compute the single-ended impedance at the class's track width. It
    #: follows the class until the user sets it (see :meth:`DialogState.set_form`).
    single_ended: bool = True
    #: The user ticked or unticked the Z₀ box themselves.
    single_ended_touched: bool = False
    impedance_target: str = ""  # Ω
    diff_target: str = ""  # Ω
    cpw_gap: str = ""  # mm; outer layers become grounded coplanar waveguide
    current: str = ""  # A: the board-specific and IPC-2152 Fig. 5-1 widths
    #: The layer the class is routed on: its width is the one written, and
    #: its current is computed there.
    layer: str | None = None
    #: Further layers to compute the class's figures on.
    extra_layers: tuple = ()
    via: bool = False
    #: The board check's answers (openspec kicad-board-check): the supply voltage of
    #: a power class (V) and the rise time of a fast one (ns; empty is 1 ns).
    voltage: str = ""
    rise_ns: str = ""


@dataclass(frozen=True)
class LayerRow:
    name: str
    plane: bool
    outer: bool
    computed: bool
    text: str
    problems: tuple = ()


@dataclass(frozen=True)
class ResultRow:
    """One line of the results table, as text, plus what a proposal needs."""

    netclass: str
    layer: str | None
    figure: str
    label: str
    status: str = OK
    calculator: str = ""
    current: str = ""
    suggested: str = ""
    achieved: str = ""
    formula: str = ""
    range: str = ""
    engine: str = ""
    cached: bool = False
    note: str = ""
    suggested_mm: float | None = None
    achieved_value: float | None = None
    target: float | None = None
    refusal: Refusal | None = None
    computation: Computation | None = None
    #: A current's two widths and the one proposed (FIGURE_CURRENT only).
    widths: CurrentWidths | None = None

    @property
    def ok(self) -> bool:
        return self.status == OK

    def cells(self) -> tuple:
        return (
            self.netclass, self.layer or "board", self.label, self.current, self.suggested,
            self.achieved, self.formula, self.range, self.engine,
            "cached" if self.cached else "",
        )


@dataclass(frozen=True)
class RunSummary:
    rows: tuple
    refusals: tuple  # Refusal, once per message
    requests: int  # metered requests made
    message: str = ""


# ── The state ────────────────────────────────────────────────────────────────


class DialogState:
    """The dialog's data and decisions; see the module docstring."""

    def __init__(
        self,
        model: LayerModel,
        netclasses: list,
        services: Any,
        *,
        opener: Callable[[str], Any] | None = None,
    ) -> None:
        self.proposed_model = model
        self.model = model
        self.netclasses: list = list(netclasses)
        self.services = services
        self._opener = opener
        options = services.options
        self.solder_mask_cover = bool(getattr(options, "solder_mask_cover", False))
        self.grid_text = _num(services.grid or DEFAULT_GRID_MM)
        self.temp_rise_text = _num(getattr(options, "temp_rise_c", 10.0))
        #: Where each class's tracks mostly are on the board: "Routed on" starts there.
        self.routed_layers = _routed_layers(services, [nc.name for nc in self.netclasses])
        self.forms: dict = {
            nc.name: ClassForm(nc.name, layer=self._start_layer(nc.name)) for nc in self.netclasses
        }
        self.usage: dict | None = None
        self.usage_refusal: Refusal | None = None
        self.results: tuple = ()
        #: The run's refusals (:class:`Refusal`), once per message: the kind beside
        #: the message, so a spent allowance can offer the plans page.
        self.refusals: tuple = ()
        self.results_stale = False
        #: Why the results no longer match the board (shown above them).
        self.stale_reason = ""
        self._api: Api | None = None
        self._kicad_version: Any = _UNREAD
        # (f) The board check: the answers kept per project, and the last check.
        self.check_store = C.Store(getattr(services, "checks_path", None))
        self.check_findings: tuple = ()
        self.check_date = ""
        self.check_stale = False
        self.check_refusal: Refusal | None = None
        self.check_message = ""
        self.check_plan_cache: C.Plan | None = None
        for netclass, answers in self.check_store.answers(self._project_key()).items():
            if netclass in self.forms:
                kept = {k: str(v) for k, v in answers.items() if k in ("voltage", "rise_ns")}
                self.forms[netclass] = replace(self.forms[netclass], **kept)
        self._load_last_check()
        # (g) Simulations (openspec kicad-simulations): runs kept per project.
        self.sims: dict = {}
        self.sim_message = ""
        self._footprints: list | None = None
        project = self._project_key()
        for key, entry in self.check_store.simulations(project).items():
            entry = dict(entry)
            entry.pop("watching", None)  # a run cancelled last time is read again now (D4)
            self.sims[key] = entry
        self.loads: dict = self.check_store.loads(project)

    # ── (a) The layer model ──────────────────────────────────────────────────

    def trace_layers(self) -> list:
        return [s.layer for s in self.model.structures]

    def _start_layer(self, name: str) -> str | None:
        """The layer a class's "Routed on" starts at: where its tracks are, when that
        layer is computed, else the first layer that is."""
        trace = self.trace_layers()
        routed = self.routed_layers.get(name)
        return routed if routed in trace else (trace[0] if trace else None)

    def plane_source_text(self) -> str:
        text = PLANE_SOURCE_TEXT.get(self.model.plane_source, "")
        if len(self.model.copper) == 2 and self.model.plane_source != PLANES_FROM_ROLES:
            text += TWO_LAYER_TEXT
        return text

    def layer_rows(self) -> list:
        rows = []
        for copper in self.model.copper:
            structure = self.model.structure(copper.name)
            problems = tuple(p.message for p in self.model.problems_for(copper.name))
            plane = copper.name in self.model.planes
            if structure is not None:
                text = structure.describe()
            elif plane:
                text = f"{copper.name}: reference plane."
            else:
                text = f"{copper.name}: not computed."
            rows.append(LayerRow(copper.name, plane, copper.outer, structure is not None,
                                 text, problems))
        return rows

    def problems(self) -> list:
        problems = [p.message for p in self.model.problems]
        if not self.trace_layers() and self.model.copper:
            problems.append(NO_TRACE_LAYER_TEXT)
        return problems

    def set_plane(self, layer: str, plane: bool) -> None:
        """Mark or unmark *layer* as a reference plane and derive the model again.

        Choosing the proposal's own planes returns to the proposal, so a switch
        undone is undone: re-ticking a layer used to leave every layer a plane and
        nothing computed (review 2026-12-05)."""
        planes = set(self.model.planes)
        if plane:
            planes.add(layer)
        else:
            planes.discard(layer)
        if planes == set(self.proposed_model.planes):
            self.reset_planes()
            return
        self._replace_model(self.model.with_planes(planes))

    def reset_planes(self) -> None:
        self._replace_model(self.proposed_model)

    def _replace_model(self, model: LayerModel) -> None:
        self.model = model
        trace = self.trace_layers()
        for name, form in self.forms.items():
            layer = form.layer if form.layer in trace else self._start_layer(name)
            extra = tuple(x for x in form.extra_layers if x in trace and x != layer)
            self.forms[name] = replace(form, layer=layer, extra_layers=extra)
        if self.results:
            self.results_stale = True
            self.stale_reason = STALE_LAYERS

    # ── (b) The net-class form ───────────────────────────────────────────────

    def netclass(self, name: str) -> NetClassValues:
        for nc in self.netclasses:
            if nc.name == name:
                return nc
        raise KeyError(name)

    def set_form(self, name: str, **values: Any) -> ClassForm:
        """Change a class's form. Two fields follow what the user entered:

        - entering a target, gap, current or via ticks the class, since values typed
          into an unticked row were otherwise ignored without a word;
        - the Z₀ box (impedance at the class's width, one API call per layer) is on
          for a class with nothing else asked and off once a target, current or via
          is, until the user sets it themselves: a 2 A class spent a call on an
          impedance nobody asked for (install test 2026-12-05).
        """
        if "single_ended" in values:
            values["single_ended_touched"] = True
        form = replace(self.forms[name], **values)
        entered = any(
            str(values.get(field) or "").strip()
            for field in ("impedance_target", "diff_target", "cpw_gap", "current")
        ) or values.get("via") is True
        if entered and "selected" not in values:
            form = replace(form, selected=True)
        if not form.single_ended_touched:
            asked = any(
                str(getattr(form, field)).strip()
                for field in ("impedance_target", "diff_target", "current")
            ) or form.via
            form = replace(form, single_ended=not asked)
        self.forms[name] = form
        return form

    def select_all_for_report(self) -> None:
        """The report's defaults: every class, on every trace layer, its width's impedance."""
        trace = self.trace_layers()
        for name in self.forms:
            self.forms[name] = ClassForm(
                name, selected=True, single_ended=True,
                layer=trace[0] if trace else None, extra_layers=tuple(trace[1:]),
            )

    def grid(self) -> tuple:
        """``(grid in mm, None)`` or ``(None, error)``."""
        value, error = _number(self.grid_text, "The grid", "mm")
        if error:
            return None, error
        if value is None:
            return None, "Enter a manufacturing grid in mm (0.001 is a micrometre)."
        if value > MAX_GRID_MM:
            return None, f"The grid must be at most {MAX_GRID_MM:g} mm."
        return value, None

    def temp_rise(self) -> tuple:
        """``(allowed temperature rise in °C, None)`` or ``(None, error)``."""
        value, error = _number(self.temp_rise_text, "The temperature rise", "°C")
        if error:
            return None, error
        if value is None:
            return None, "Enter the temperature rise a current may cause, in °C (10 is usual)."
        if not MIN_TEMP_RISE_C <= value <= MAX_TEMP_RISE_C:
            return None, (f"The temperature rise must be between {MIN_TEMP_RISE_C:g} and "
                          f"{MAX_TEMP_RISE_C:g} °C.")
        return value, None

    def mapping_options(self) -> Any:
        rise, error = self.temp_rise()
        options = replace(self.services.options, solder_mask_cover=self.solder_mask_cover)
        return options if error else replace(options, temp_rise_c=rise)

    def requests(self) -> tuple:
        """``(ClassRequests for the selected classes, errors)``."""
        requests, errors = [], []
        trace = self.trace_layers()
        for nc in self.netclasses:
            form = self.forms[nc.name]
            if not form.selected:
                continue
            fields = []
            for text, what, unit in (
                (form.impedance_target, "single-ended target", "Ω"),
                (form.diff_target, "differential target", "Ω"),
                (form.cpw_gap, "coplanar gap", "mm"),
                (form.current, "current", "A"),
            ):
                value, error = _number(text, f"{nc.name}: the {what}", unit)
                if error:
                    errors.append(error)
                fields.append(value)
            target, diff_target, gap, current = fields
            if form.layer is None or form.layer not in trace:
                errors.append(f"{nc.name}: choose the layer it is routed on.")
                continue
            if not (form.single_ended or target or diff_target or current or form.via):
                errors.append(
                    f"{nc.name}: nothing to compute. Tick single-ended or via, or enter a "
                    "target or a current."
                )
                continue
            layers = (form.layer,) + tuple(
                x for x in form.extra_layers if x != form.layer and x in trace
            )
            requests.append(ClassRequest(
                nc,
                layers=layers,
                single_ended=form.single_ended,
                impedance_target=target,
                diff_target=diff_target,
                current_a=current,
                current_layer=form.layer,
                via=form.via,
                cpw_gap_mm=gap,
            ))
        return requests, errors

    def errors(self) -> list:
        requests, errors = self.requests()
        _, grid_error = self.grid()
        errors = errors + ([grid_error] if grid_error else [])
        if any(r.current_a is not None for r in requests):
            _, rise_error = self.temp_rise()
            errors += [rise_error] if rise_error else []
        return errors

    def plan(self) -> Plan:
        requests, _ = self.requests()
        grid, _ = self.grid()
        return plan_run(self.model, requests, self.mapping_options(), grid or DEFAULT_GRID_MM)

    def planned_rows(self) -> list:
        """``(class, layer, figure, calculator, what is sent or the problem)`` per item."""
        rows = []
        for item in self.plan().items:
            c = item.computation
            if c is None:
                rows.append((item.netclass, item.layer or "board", figure_label(item), "",
                             item.problem))
                continue
            sent = ", ".join(f"{k} {_num(v)}" for k, v in c.inputs)
            if c.kind == SOLVE:
                sent += f"; solve {c.solve_for} for {c.output} = {_num(c.target_value)}"
            rows.append((item.netclass, item.layer or "board", figure_label(item), c.slug, sent))
        return rows

    # ── (c) Key and budget ───────────────────────────────────────────────────

    @property
    def has_key(self) -> bool:
        return bool(self.services.settings.api_key)

    def key_status(self) -> str:
        settings = self.services.settings
        if not settings.api_key:
            return "No API key. Get a free key, paste it below and save it."
        where = (
            "from the RFTOOLS_API_KEY environment variable"
            if settings.key_source == SOURCE_ENVIRONMENT else "saved in the plugin's settings"
        )
        return f"API key {settings.key_id} ({where})."

    def open_key_link(self) -> str:
        url = self.services.key_url
        opener = self._opener
        if opener is None:
            from rftools_kicad.browser import open_url

            opener = open_url
        opener(url)
        return url

    def save_key(self, text: str) -> tuple:
        """``(saved, message)``: the key is checked with a usage request, then saved."""
        text = (text or "").strip()
        try:
            usage = self.services.save_key(text)
        except KeyError_ as exc:
            return False, redact(str(exc), (text,))
        self._api = None
        self.usage = normalise_usage(usage) if usage else None
        self.usage_refusal = None
        message = f"Saved key {public_id(text)}."
        if self.usage and self.usage.get("remaining") is not None:
            message += f" {self._remaining_text()}."
        if self.services.settings.key_source == SOURCE_ENVIRONMENT:
            message += " RFTOOLS_API_KEY is set, and the plugin uses it instead."
        return True, message

    def forget_key(self) -> str:
        """Remove the key saved in the plugin's settings; returns what to tell the user."""
        old = self.services.settings.key_id
        self.services.forget_key()
        self._api = None
        self.usage = None
        self.usage_refusal = None
        message = f"Removed key {old} from this computer." if old else "No key was saved."
        if self.services.settings.key_source == SOURCE_ENVIRONMENT:
            message += " RFTOOLS_API_KEY is still set, and the plugin uses it."
        return message

    def api(self) -> tuple:
        """``(Api, None)`` or ``(None, why there is none)``."""
        if self._api is None:
            try:
                self._api = self.services.api()
            except Exception as exc:  # no key
                return None, redact(str(exc))
        return self._api, None

    def refresh_usage(self) -> None:
        """Read the allowance (``GET /v1/usage``: never metered)."""
        api, error = self.api()
        if api is None:
            self.usage, self.usage_refusal = None, None
            return
        self.usage, self.usage_refusal = api.usage()

    def budget(self) -> Budget:
        """The calls the selections need, against the allowance last read. Makes no request."""
        computations = self.plan().computations
        cache = self.services.cache
        cached = sum(1 for c in computations if cache is not None and cache.get(c.payload()))
        usage = self.usage or {}
        return Budget(
            calls=len(computations) - cached,
            cached=cached,
            total=len(computations),
            remaining=usage.get("remaining"),
            allowance=calls_total(usage),
            used=usage.get("used"),
            reset_at=usage.get("resetAt"),
            usage_refusal=self.usage_refusal,
            month_left=month_calls_left(usage),
            welcome_left=bank_calls_left(usage) or None,
        )

    def budget_line(self) -> str:
        budget = self.budget()
        if not self.has_key:
            calls = budget.calls
            return (
                f"This run will use at most {calls} API call{'' if calls == 1 else 's'}. "
                "Set an API key to see the allowance remaining."
            )
        if budget.remaining is None and budget.usage_refusal is None:
            head = budget.text().split(". The allowance")[0]
            return f"{head}. Check the allowance to see how many remain."
        return budget.text()

    def run_check(self) -> tuple:
        """``(can run, message)``: the confirmation text before a run, or why it cannot run."""
        errors = self.errors()
        if errors:
            return False, "Correct these first:\n" + "\n".join(errors)
        if not self.has_key:
            return False, f"Set an API key first. Get a free key at {self.services.key_url}"
        plan = self.plan()
        if not plan.computations:
            if plan.problems:
                return False, "\n".join(i.problem for i in plan.problems)
            return False, "Select a net class and what to compute."
        budget = self.budget()
        message = budget.text()
        if budget.fits is False:
            message += (
                f"\nThat is more than the {budget.remaining} left: the run stops when the "
                "allowance is spent, and what was computed by then stays shown."
            )
        return True, message

    def _remaining_text(self) -> str:
        """"3 of 5 remain this month", or with welcome calls "30 of 30 remain: 5 this
        month and 25 welcome calls" (every number from the usage read)."""
        usage = self.usage or {}
        text = f"{usage.get('remaining')}"
        total = calls_total(usage)
        if total is not None:
            text += f" of {total}"
        welcome, month = bank_calls_left(usage), month_calls_left(usage)
        if welcome and month is not None:
            return f"{text} remain: {month} this month and {welcome} welcome calls"
        return f"{text} remain this month"

    # ── (d) The run ──────────────────────────────────────────────────────────

    def run(
        self,
        progress: Callable[[int, int, str], Any] | None = None,
        *,
        cached_only: bool = False,
        skip_reason: str = "",
    ) -> RunSummary:
        """Compute the plan. ``cached_only`` answers from the cache and spends nothing."""
        plan = self.plan()
        api, error = self.api()
        if api is None:
            if not cached_only:
                return RunSummary(self.results, self.refusals, 0, error)
            api = Api(None, self.services.cache)
        api.reset()
        before = api.requests
        items = plan.items
        rows: list = [None] * len(items)
        # What the user asked for first (targets and currents), the figures at the
        # class's present values last: if the allowance runs out mid-run, it is
        # spent on the answers. The rows keep the plan's order.
        stopped = False
        for done, index in enumerate(run_order(items)):
            item = items[index]
            if progress is not None and not stopped:
                # A progress that answers False is the user's Cancel: nothing more is asked.
                label = f"{item.netclass} {item.layer or ''}".strip()
                stopped = progress(done, len(items), label) is False
            computation = item.computation
            if computation is None:
                rows[index] = self._problem_row(item)
            elif stopped and api.cached(computation) is None:
                rows[index] = self._skipped_row(item, "Not computed: the run was cancelled.")
            elif cached_only and api.cached(computation) is None:
                rows[index] = self._skipped_row(item, skip_reason)
            elif computation.kind == SOLVE:
                rows[index] = self._target_row(item, run_target(api, computation))
            else:
                rows[index] = self._figure_row(item, read_figure(api.run(computation)))
        if progress is not None and not stopped:
            progress(len(items), len(items), "")
        self.results = tuple(rows)
        self.results_stale = False
        self.stale_reason = ""
        seen: dict = {}
        for row in rows:
            if row.refusal is not None and row.refusal.message not in seen:
                seen[row.refusal.message] = row.refusal
        self.refusals = tuple(seen.values())
        if api.last_usage is not None:
            # A call's usage headers carry no tier, nor the bank on a call the month
            # paid for: keep what the usage read said (the header lost "API" after a
            # run, retest 2026-12-05).
            self.usage = merge_usage(self.usage, api.last_usage)
        return RunSummary(self.results, self.refusals, api.requests - before)

    def _problem_row(self, item: PlannedItem) -> ResultRow:
        return ResultRow(item.netclass, item.layer, item.figure, figure_label(item),
                         status=PROBLEM, note=item.problem or "")

    def _skipped_row(self, item: PlannedItem, reason: str) -> ResultRow:
        c = item.computation
        return ResultRow(item.netclass, item.layer, item.figure, figure_label(item),
                         status=SKIPPED, calculator=c.slug,
                         current=self._current_text(item), note=reason or "Not computed.",
                         computation=c)

    def _figure_row(self, item: PlannedItem, figure: Figure) -> ResultRow:
        c = figure.computation
        base = dict(
            netclass=item.netclass, layer=item.layer, figure=item.figure,
            label=figure_label(item), calculator=c.slug, current=self._current_text(item),
            cached=figure.cached, computation=c,
        )
        if figure.refusal is not None:
            return ResultRow(**base, status=REFUSED, note=figure.refusal.message,
                             refusal=figure.refusal)
        provenance = figure.provenance
        notes = list(figure.errors) + list(figure.warnings) + ([item.note] if item.note else [])
        row = dict(
            formula=_formula(c.slug, provenance),
            range=_range_text(figure.outside, provenance, c),
            engine=(provenance or {}).get("version") or "",
            note="; ".join(str(n) for n in notes),
        )
        if figure.value is None:
            return ResultRow(**base, **row, status=PROBLEM,
                             achieved="no value returned")
        if item.figure == FIGURE_CURRENT:
            widths = current_widths(figure.values)
            if widths.proposed_mm is None:
                return ResultRow(**base, **row, status=PROBLEM, achieved="no value returned")
            row["note"] = "; ".join(x for x in (self._widths_text(item, widths), row["note"]) if x)
            return ResultRow(
                **base, **row, widths=widths,
                suggested=f"{_mm(widths.proposed_mm)}, {widths.proposed_method}",
                suggested_mm=widths.proposed_mm,
            )
        if item.figure == FIGURE_VIA:
            return ResultRow(**base, **row, achieved=_via_text(figure.values or {}),
                             achieved_value=float(figure.value))
        return ResultRow(**base, **row, achieved=_ohm(figure.value),
                         achieved_value=float(figure.value))

    def _target_row(self, item: PlannedItem, result: TargetResult) -> ResultRow:
        c = result.computation
        base = dict(
            netclass=item.netclass, layer=item.layer, figure=item.figure,
            label=figure_label(item), calculator=c.slug, current=self._current_text(item),
            cached=result.cached, computation=c, target=c.target_value,
        )
        if result.refusal is not None:
            return ResultRow(**base, status=REFUSED, note=result.refusal.message,
                             refusal=result.refusal)
        if result.value is None:
            return ResultRow(**base, status=PROBLEM, note="The API returned no value.")
        provenance = result.provenance
        row = dict(
            formula=_formula(c.slug, provenance),
            range=_range_text(result.outside, provenance, c.with_input(c.solve_for, result.value)),
            engine=(provenance or {}).get("version") or "",
            achieved=_ohm(result.achieved) if result.achieved is not None else "",
            achieved_value=result.achieved,
        )
        notes = (*result.warnings, *([item.note] if item.note else []))
        warnings = "; ".join(str(w) for w in notes)
        if not result.reached:
            nearest = _ohm(result.achieved) if result.achieved is not None else "?"
            note = (
                f"{_num(c.target_value)} Ω is not reachable on {item.layer} within the "
                f"calculator's range; the nearest is {nearest} at {_mm(result.value)}."
            )
            return ResultRow(
                **base, **row, status=UNREACHABLE,
                suggested=f"unreachable (nearest {_mm(result.value)})",
                note="; ".join(x for x in (note, warnings) if x),
            )
        return ResultRow(**base, **row, suggested=_mm(result.value),
                         suggested_mm=float(result.value), note=warnings)

    def _widths_text(self, item: PlannedItem, widths: CurrentWidths) -> str:
        """Both widths for a current, each named by its method, and the one proposed."""
        inputs = item.computation.input_dict
        distance = inputs.get("planeDistance")
        if distance:
            plane = self.model.nearest_plane(item.layer) if item.layer else None
            name = f"{plane.plane}, " if plane is not None else ""
            under = (f"{name}a {_num(inputs.get('planeCopperWeight'))} oz plane, "
                     f"{_mm(distance)} from the trace")
        elif self.model.plane_source == PLANES_FROM_ADJACENCY:
            under = "no plane credited until the planes are chosen in the Layer model step"
        else:
            under = "no plane"
        board = f"{_num(inputs.get('boardThickness'))} mm thick; {under}"
        if widths.board_mm is None:
            first = f"{METHOD_BOARD}: no width returned for this board ({board})"
        else:
            where = "inside" if widths.in_model_range else "outside"
            first = (f"{METHOD_BOARD}: {_mm(widths.board_mm)} for this board ({board}), "
                     f"{where} its validated range")
        chart = (_mm(widths.chart_mm) if widths.chart_mm is not None else "no width returned")
        return (f"{first}. {METHOD_CHART}: {chart}, the conservative chart for any conductor. "
                f"Proposed: {widths.proposed_method}.")

    def _current_text(self, item: PlannedItem) -> str:
        try:
            nc = self.netclass(item.netclass)
        except KeyError:
            return ""
        width = nc.mm("track_width_nm")
        pair_w, pair_g = nc.mm("diff_pair_width_nm"), nc.mm("diff_pair_gap_nm")
        if item.figure in (FIGURE_IMPEDANCE, FIGURE_WIDTH_FOR_TARGET, FIGURE_CURRENT):
            return _mm(width) if width is not None else "not set"
        if item.figure == FIGURE_DIFF_IMPEDANCE:
            return f"{_mm_bare(pair_w)} / {_mm(pair_g)} (width / gap)"
        if item.figure == FIGURE_GAP_FOR_TARGET:
            return _mm(pair_g) if pair_g is not None else "not set"
        if item.figure == FIGURE_VIA:
            pad, drill = nc.mm("via_diameter_nm"), nc.mm("via_drill_nm")
            return f"{_mm_bare(pad)} / {_mm(drill)} (pad / drill)"
        return ""

    # ── (e) The net-class write ──────────────────────────────────────────────

    def proposals(self) -> tuple:
        """``({class: {field: nm}}, notes)`` from the results, for the selected classes.

        Track width: the routing layer's width for the single-ended target;
        without a target, the width for the class's current (rounded up to
        the grid) when the class is narrower. That is the rftools thermal
        model's board-specific width when its inputs lie inside the model's
        validated range, and IPC-2152 Fig. 5-1 otherwise
        (:attr:`mapping.CurrentWidths.board_proposed`). Differential-pair
        gap: the routing layer's gap for the differential target, at the
        class's pair width, which is kept.
        """
        if self.results_stale:
            return {}, ["The layer model changed after the run; run again first."]
        grid, _ = self.grid()
        grid_nm = N.mm_to_nm(grid or DEFAULT_GRID_MM)
        proposals: dict = {}
        notes: list = []
        for nc in self.netclasses:
            form = self.forms.get(nc.name)
            if form is None or not form.selected or form.layer is None:
                continue
            rows = [r for r in self.results if r.netclass == nc.name and r.layer == form.layer]
            width = _first(rows, FIGURE_WIDTH_FOR_TARGET)
            gap = _first(rows, FIGURE_GAP_FOR_TARGET)
            current = _first(rows, FIGURE_CURRENT)
            fields: dict = {}
            if width is not None and width.ok:
                fields[N.TRACK_WIDTH] = N.mm_to_nm(width.suggested_mm)
                notes.append(
                    f"{nc.name}: track width for {_num(width.target)} Ω on {form.layer} "
                    f"({width.calculator})."
                )
            elif width is not None and width.status == UNREACHABLE:
                notes.append(f"{nc.name}: no track width proposed; {width.note}")
            if current is not None and current.ok and current.suggested_mm is not None:
                width_nm = math.ceil(current.suggested_mm * NM_PER_MM / grid_nm - 1e-9) * grid_nm
                amps = current.computation.input_dict.get("current")
                widths = current.widths
                method = widths.proposed_method if widths is not None else METHOD_CHART
                if N.TRACK_WIDTH in fields:
                    if width_nm > fields[N.TRACK_WIDTH]:
                        notes.append(
                            f"{nc.name}: the width for the impedance target is narrower than "
                            f"the {method} width for {_num(amps)} A "
                            f"({N.nm_text(width_nm)}); the impedance width is proposed."
                        )
                elif nc.track_width_nm is None or width_nm > nc.track_width_nm:
                    fields[N.TRACK_WIDTH] = width_nm
                    note = (f"{nc.name}: track width is the {method} width for "
                            f"{_num(amps)} A on {form.layer}, rounded up to the grid")
                    if method == METHOD_BOARD and widths.chart_mm is not None:
                        note += (f"; {METHOD_CHART}, the conservative chart for any conductor, "
                                 f"gives {_mm(widths.chart_mm)}")
                    notes.append(note + ".")
            if gap is not None and gap.ok:
                fields[N.DIFF_PAIR_GAP] = N.mm_to_nm(gap.suggested_mm)
                notes.append(
                    f"{nc.name}: pair gap for {_num(gap.target)} Ω differential on "
                    f"{form.layer}, at the class's pair width ({gap.calculator})."
                )
            elif gap is not None and gap.status == UNREACHABLE:
                notes.append(f"{nc.name}: no pair gap proposed; {gap.note}")
            if fields:
                proposals[nc.name] = fields
        return proposals, notes

    def kicad_version(self) -> tuple | None:
        """KiCad's ``(major, minor, patch)``, read once (``services.kicad.get_version()``)."""
        if self._kicad_version is _UNREAD:
            self._kicad_version = N.kicad_version(getattr(self.services, "kicad", None))
        return self._kicad_version

    def write_availability(self) -> tuple:
        return N.availability(self.services.project, self.kicad_version())

    def write_mode(self) -> tuple:
        """``(WRITE, None)``, ``(MANUAL, why the values are entered by hand)`` or
        ``(None, why neither)`` (no project, or kicad-python cannot send the write)."""
        project = self.services.project
        if project is not None:
            blocked = N.write_blocked(self.kicad_version())
            if blocked is not None:
                return MANUAL, blocked
        method, reason = self.write_availability()
        return (WRITE, None) if method is not None else (None, reason)

    def preview(self) -> tuple:
        """``(netclasses.Preview, None)`` or ``(None, why there is nothing to preview)``.

        In :data:`MANUAL` mode the preview's ``manual`` holds the reason: it is
        for entering the values in Board Setup, and :meth:`apply` refuses it.
        """
        mode, reason = self.write_mode()
        if mode is None:
            return None, reason
        proposals, notes = self.proposals()
        if not proposals:
            reason = " ".join(notes) or (
                "The results propose no change. Enter a target (or a current) for a selected "
                "class and run first."
            )
            return None, reason
        try:
            preview = N.make_preview(self.services.project, proposals, notes)
        except Exception as exc:  # KiCad did not answer
            return None, f"Could not read the net classes from KiCad ({type(exc).__name__}: {exc})."
        if preview.empty:
            return None, "Every selected class already has the proposed values."
        if mode == MANUAL:
            preview = replace(preview, manual=reason)
        return preview, None

    def apply(self, preview: N.Preview, confirm: Callable[[N.Preview], bool]) -> N.WriteResult:
        project = self.services.project
        try:
            result = N.apply(
                project, preview, confirm, version=self.kicad_version(),
                board=getattr(self.services, "board", None),
                history_file=self.services.history_path, project_key=N.project_path(project),
            )
        except Exception as exc:  # a connection lost mid-write, for one
            return N.WriteResult(False, f"The write failed ({type(exc).__name__}: {exc}).")
        if result.sent:
            self.reload_netclasses()
        return result

    def restore_preview(self) -> tuple:
        """As :meth:`preview`, for writing back the latest write. The history is
        read in :data:`MANUAL` mode too, and the values shown for entering by hand."""
        mode, reason = self.write_mode()
        if mode is None:
            return None, reason
        project = self.services.project
        try:
            preview, why = N.restore_preview(
                project, history_file=self.services.history_path,
                project_key=N.project_path(project),
            )
        except Exception as exc:
            return None, f"Could not prepare the restore ({type(exc).__name__}: {exc})."
        if preview is not None and mode == MANUAL:
            preview = replace(preview, manual=reason)
        return preview, why

    def reload_netclasses(self) -> None:
        """Read the classes again after a write, so the current values shown are KiCad's."""
        try:
            fresh = [NetClassValues.from_kipy(nc) for nc in self.services.project.get_net_classes()]
        except Exception:
            return
        self.netclasses = fresh
        for nc in fresh:
            if nc.name not in self.forms:
                self.forms[nc.name] = ClassForm(nc.name, layer=self._start_layer(nc.name))
        if self.results:  # the cards' "Class now" and Z0 are the old values'
            self.results_stale = True
            self.stale_reason = STALE_CLASSES
        if self.check_findings:  # the board check judged the old values
            self.check_stale = True

    # ── (f) The board check ──────────────────────────────────────────────────

    def _project_key(self) -> str:
        project = getattr(self.services, "project", None)
        if project is None:
            return ""
        try:
            return N.project_path(project)
        except Exception:  # noqa: BLE001 — the tests' fakes, a closed project
            return ""

    def _board(self) -> G.Board | None:
        """The board's tracks, vias and zones, or None when they cannot be read."""
        board = getattr(self.services, "board", None)
        if board is None:
            return None
        by_id = {c.kicad_id or c.name: c.name for c in self.model.copper}
        try:
            return G.read_board(board, [nc.name for nc in self.netclasses], by_id)
        except Exception as exc:  # best effort: the checks that need tracks are left out
            log.info("Could not read the board's tracks (%s).", type(exc).__name__)
            return None

    def check_plan(self) -> C.Plan:
        """The checks the board supports now. Reads the board; makes no request."""
        self.check_plan_cache = C.build(
            self.model, self.netclasses, self.forms, self._board(), self.mapping_options(),
        )
        return self.check_plan_cache

    def _load_last_check(self) -> None:
        last = self.check_store.last(self._project_key())
        if not last:
            return
        self.check_date = str(last.get("date") or "")
        plan = self.check_plan()
        if plan.digest == last.get("digest"):
            self.check_findings = tuple(C.read(last.get("results") or (), plan))
            self.check_stale = False
        else:
            self.check_findings = tuple(C.kept_findings(last))
            self.check_stale = True

    def set_answer(self, name: str, **values: str) -> ClassForm:
        """A voltage or rise time for the board check, kept for this project."""
        form = replace(self.forms[name], **values)
        self.forms[name] = form
        for field_name, value in values.items():
            self.check_store.save_answer(self._project_key(), name, field_name, str(value))
        return form

    def check_questions(self) -> list:
        """``(class, field, what is asked)`` for each answer a check is missing."""
        plan = self.check_plan_cache or self.check_plan()
        asked = []
        for missing in plan.missing:
            if "voltage" in missing.need and (missing.netclass, "voltage") not in [
                (a[0], a[1]) for a in asked
            ]:
                asked.append((missing.netclass, "voltage",
                              f"{missing.netclass}: supply voltage (V)"))
        return asked

    def check_cost_line(self) -> str:
        """What a check costs and what is left (spec: "at a stated cost")."""
        text = "A board check uses 1 API call"
        usage = self.usage or {}
        if usage.get("remaining") is not None:
            left = usage["remaining"]
            text += f"; {left:,} left"
            welcome, month = bank_calls_left(usage), month_calls_left(usage)
            if welcome and month is not None:
                text += f": {month:,} this month"
            if usage.get("resetAt"):
                from rftools_kicad.api import reset_date

                text += f" (resets {reset_date(usage['resetAt'])})"
            if welcome and month is not None:
                text += f" and {welcome:,} welcome calls"
        return text + "."

    def run_board_check(self) -> str:
        """Send one board check; returns what to tell the user. Keeps the last findings
        on a refusal (spec: "A refused check SHALL be explained")."""
        self.check_message = ""
        if not self.has_key:
            self.check_message = f"Set an API key first. Get a free key at {self.services.key_url}"
            return self.check_message
        plan = self.check_plan()
        if not plan.checks:
            needs = sorted({f"{m.netclass}: {m.need}" for m in plan.missing})
            self.check_message = (
                "Nothing to check yet. Enter a target, a current or a voltage for a net "
                "class" + (f" ({'; '.join(needs)})" if needs else "") + "."
            )
            return self.check_message
        api, error = self.api()
        if api is None:
            self.check_message = error or ""
            return self.check_message
        api.reset()
        results, refusal = api.board_check(list(plan.checks))
        if api.last_usage is not None:
            self.usage = merge_usage(self.usage, api.last_usage)
        if refusal is not None:
            if refusal.status == 404:
                refusal = replace(refusal, message=(
                    "The board check is not available on rftools.io yet. Nothing was spent."))
            self.check_refusal = refusal
            self.check_message = refusal.message
            return self.check_message
        self.check_refusal = None
        findings = C.read(results, plan)
        last = self.check_store.save_last(self._project_key(), plan, list(results), findings)
        self.check_findings = tuple(findings)
        self.check_date = last["date"]
        self.check_stale = False
        failed = sum(1 for f in findings if f.verdict == C.FAIL)
        self.check_message = (
            f"Checked {len(findings)} item{'' if len(findings) == 1 else 's'}: "
            f"{failed} to fix." if failed else
            f"Checked {len(findings)} item{'' if len(findings) == 1 else 's'}: nothing to fix."
        )
        if plan.left_out:
            self.check_message += (f" {plan.left_out} more checks were left out: a check "
                                   f"carries at most {C.LIMIT}.")
        return self.check_message

    def finding(self, finding_id: str) -> C.Finding | None:
        for f in self.check_findings:
            if f.id == finding_id:
                return f
        return None

    def show_on_board(self, finding_id: str) -> str:
        """Select the finding's tracks or vias in KiCad; returns what to tell the user."""
        finding = self.finding(finding_id)
        board = getattr(self.services, "board", None)
        if finding is None or not finding.items or board is None or self.check_stale:
            return "Nothing to show: check the board again first."
        try:
            board.clear_selection()
            board.add_to_selection(list(finding.items))
        except Exception as exc:  # an older KiCad, a closed board
            return f"KiCad could not select the items ({type(exc).__name__})."
        count = len(finding.items)
        return f"Selected {count} item{'' if count == 1 else 's'} in the PCB editor."

    def check_preview(self, finding_id: str) -> tuple:
        """``(netclasses.Preview, None)`` for a finding's Write to class, or ``(None, why)``.
        The same preview, write, check and restore path as the calculation step's (D7)."""
        finding = self.finding(finding_id)
        if finding is None or finding.write_field is None or finding.write_mm is None:
            return None, "This finding has no value to write."
        if self.check_stale:
            return None, "The board changed since this check: check it again first."
        mode, reason = self.write_mode()
        if mode is None:
            return None, reason
        grid, _ = self.grid()
        grid_nm = N.mm_to_nm(grid or DEFAULT_GRID_MM)
        value_nm = math.ceil(finding.write_mm * NM_PER_MM / grid_nm - 1e-9) * grid_nm
        notes = [f"{finding.netclass}: from the board check ({finding.title})."]
        if finding.write_field == N.TRACK_WIDTH:
            notes.append("Existing tracks keep their width until they are re-routed or edited "
                         "(Edit Track & Via Properties can apply the class width).")
        try:
            preview = N.make_preview(self.services.project,
                                     {finding.netclass: {finding.write_field: value_nm}}, notes)
        except Exception as exc:
            return None, f"Could not read the net classes from KiCad ({type(exc).__name__}: {exc})."
        if preview.empty:
            return None, f"{finding.netclass} already has that value."
        if mode == MANUAL:
            preview = replace(preview, manual=reason)
        return preview, None

    # ── (g) Simulations (openspec kicad-simulations) ─────────────────────────

    def _copper_by_id(self) -> dict:
        return {c.kicad_id or c.name: c.name for c in self.model.copper}

    def fs_job(self, finding_id: str) -> tuple:
        """``(key, FieldSolverJob, write field, None)`` for an impedance finding, or
        ``(None, None, None, why)``."""
        plan = self.check_plan_cache or self.check_plan()
        target = plan.targets.get(finding_id)
        if target is None or target.kind != "impedance":
            return None, None, None, "This finding has no impedance to check."
        nc, form = self.netclass(target.netclass), self.forms[target.netclass]
        pair = target.note == "pair"
        try:
            if pair:
                job = SIM.field_solver_params(
                    self.model, target.layer, width_mm=nc.mm("diff_pair_width_nm"),
                    gap_mm=nc.mm("diff_pair_gap_nm"), target_ohm=float(form.diff_target),
                    rise_ns=C.number(form.rise_ns))
            else:
                job = SIM.field_solver_params(
                    self.model, target.layer, width_mm=nc.mm("track_width_nm"),
                    target_ohm=float(form.impedance_target), cpw_gap_mm=C.number(form.cpw_gap),
                    mask=self.solder_mask_cover, rise_ns=C.number(form.rise_ns))
        except (SIM.SimulationError, TypeError, ValueError) as exc:
            return None, None, None, str(exc)
        key = f"fs:{target.netclass}:{target.layer}:{'pair' if pair else 'se'}"
        return key, job, (N.DIFF_PAIR_GAP if pair else N.TRACK_WIDTH), None

    def footprint_choices(self) -> list:
        """The board's footprints for a load, ICs first (read once)."""
        if self._footprints is None:
            board = getattr(self.services, "board", None)
            try:
                self._footprints = G.footprints(board) if board is not None else []
            except Exception as exc:  # an older KiCad, a closed board
                log.info("Could not read the footprints (%s).", type(exc).__name__)
                self._footprints = []
        return self._footprints

    def load_answer(self, netclass: str, field_name: str, default: str = "") -> str:
        return str((self.loads.get(netclass) or {}).get(field_name, default))

    def set_load(self, netclass: str, **values: str) -> None:
        """A power delivery answer (load, current, ripple, plane pair), kept per project."""
        for field_name, value in values.items():
            self.loads.setdefault(netclass, {})[field_name] = str(value)
            self.check_store.save_load(self._project_key(), netclass, field_name, str(value))

    def use_selection(self, netclass: str) -> str:
        board = getattr(self.services, "board", None)
        try:
            ref = G.selected_footprint(board) if board is not None else None
        except Exception:
            ref = None
        if not ref:
            return "Select the load's footprint in the PCB editor first."
        self.set_load(netclass, load=ref)
        return f"{ref} is {netclass}'s load."

    def pdn_classes(self) -> list:
        """``(class, why it cannot run or "")`` for each power class with a supply voltage."""
        pairs = SIM.plane_pairs(self.model)
        out = []
        for nc in self.netclasses:
            form = self.forms.get(nc.name)
            if form is None or C.number(form.voltage) is None:
                continue
            out.append((nc.name, "" if pairs else
                        "Power delivery needs two planes in the layer model."))
        return out

    def pdn_pair(self, netclass: str) -> tuple | None:
        chosen = self.load_answer(netclass, "pair")
        if chosen and "|" in chosen:
            upper, lower = chosen.split("|", 1)
            if any(p[:2] == (upper, lower) for p in SIM.plane_pairs(self.model)):
                return upper, lower
        pours: set = set()
        board = getattr(self.services, "board", None)
        if board is not None:
            try:
                zones = G.zone_layers(board, self._copper_by_id())
                nets = [n.name for n in board.get_nets(netclass_filter=netclass)]
                for net in nets:
                    pours |= zones.get(net, set())
            except Exception:
                pass
        return SIM.default_plane_pair(self.model, sorted(pours))

    def pdn_job(self, netclass: str) -> tuple:
        """``(key, PdnJob, None)`` or ``(None, None, why)``."""
        form = self.forms[netclass]
        board = getattr(self.services, "board", None)
        if board is None:
            return None, None, "The board cannot be read."
        pair = self.pdn_pair(netclass)
        if pair is None:
            return None, None, "Power delivery needs two planes in the layer model."
        ref = self.load_answer(netclass, "load")
        load = next((f for f in self.footprint_choices() if f.reference == ref), None)
        if load is None:
            return None, None, f"Choose {netclass}'s load: a footprint, or Use selection."
        current = C.number(self.load_answer(netclass, "current"))
        if current is None:
            return None, None, f"Enter {netclass}'s transient current (A)."
        ripple = C.number(self.load_answer(netclass, "ripple", "5")) or SIM.DEFAULT_RIPPLE_PCT
        try:
            box = G.outline(board)
        except Exception:
            box = None
        if box is None:
            return None, None, "The board has no outline on Edge.Cuts."
        try:
            job = SIM.pdn_params(self.model, outline_nm=box[0], load_nm=(load.x, load.y),
                                 pair=pair, voltage_v=C.number(form.voltage) or 0,
                                 current_a=current, ripple_pct=ripple, rectangular=box[1])
        except SIM.SimulationError as exc:
            return None, None, str(exc)
        return f"pdn:{netclass}", job, None

    def _sim_job(self, key: str) -> tuple:
        """``(job type, job object, write field, why)`` for *key* as the board is now."""
        kind, netclass = key.split(":", 2)[:2]
        if kind == "pdn":
            _, job, why = self.pdn_job(netclass)
            return SIM.PDN, job, None, why
        plan = self.check_plan_cache or self.check_plan()
        for finding_id in plan.targets:
            fkey, job, field_name, why = self.fs_job(finding_id)
            if fkey == key:
                return SIM.FIELD_SOLVER, job, field_name, why
        return SIM.FIELD_SOLVER, None, None, "That finding is no longer on the board."

    @staticmethod
    def _digest(params: dict) -> str:
        import hashlib
        import json as _json

        return hashlib.sha256(_json.dumps(params, sort_keys=True).encode()).hexdigest()

    def sim_estimate(self, key: str) -> tuple:
        """``(text, None)`` stating the run's cost and wait (spec: "before it starts"),
        or ``(None, why)``. The estimate is never charged."""
        if not self.has_key:
            return None, f"Set an API key first. Get a free key at {self.services.key_url}"
        job_type, job, _, why = self._sim_job(key)
        if job is None:
            return None, why
        api, error = self.api()
        if api is None:
            return None, error
        estimate, refusal = api.estimate_job(job_type, job.params)
        if refusal is not None:
            return None, refusal.message
        seconds = ((estimate or {}).get("turnaroundSeconds") or {}).get("estimate")
        credits = (estimate or {}).get("credits")
        wait = f"about {seconds:.0f} s" if isinstance(seconds, (int, float)) else "a short wait"
        if self._paid():
            cost = "1 API call" + (f" + {credits} credit{'' if credits == 1 else 's'}"
                                   if credits else "")
            return f"{cost} · {wait}.", None
        return (f"1 API call · {wait} on rftools.io's shared free servers (longer if others "
                "are in the queue)."), None

    def _paid(self) -> bool:
        tier = str((self.usage or {}).get("tier") or "free").lower()
        return tier not in ("free", "", "none")

    def sim_start(self, key: str) -> str:
        """Submit the run (one metered call); returns what to tell the user."""
        job_type, job, write_field, why = self._sim_job(key)
        if job is None:
            return why or "This run cannot start."
        api, error = self.api()
        if api is None:
            return error or ""
        record, refusal = api.submit_job(job_type, job.params)
        if api.last_usage is not None:
            self.usage = merge_usage(self.usage, api.last_usage)
        if refusal is not None:
            self.sims[key] = {"key": key, "status": "refused", "error": refusal.message,
                              "date": _now()}
            return refusal.message
        entry = {
            "key": key, "kind": job_type, "jobId": str(record.get("jobId")),
            "status": str(record.get("status") or "queued"), "started": _clock(),
            "date": _now(), "digest": self._digest(job.params), "params": job.params,
            "meta": _job_meta(job, write_field), "watching": True,
            "paid": self._paid(),
        }
        self.sims[key] = entry
        self.check_store.save_simulation(self._project_key(), key, _kept(entry))
        return "Submitted."

    def sim_poll_targets(self) -> list:
        """``(key, job id)`` for each run still waiting or running."""
        return [(k, e["jobId"]) for k, e in self.sims.items()
                if e.get("jobId") and e.get("watching", True) is not False
                and e.get("status") in ("queued", "processing", "submitting")]

    def sim_read(self, targets: list) -> list:
        """Read each run (``GET /jobs/{id}``, never metered) and a finished one's result.
        Touches nothing but the API, so it may run off the UI thread."""
        api, _ = self.api()
        if api is None:
            return []
        reads = []
        for key, job_id in targets:
            record, refusal = api.get_job(job_id)
            result = None
            if record is not None and record.get("status") == "completed" and record.get(
                    "resultUrl"):
                result, refusal = api.fetch_result(record["resultUrl"])
            reads.append((key, record, result, refusal))
        return reads

    def sim_apply(self, reads: list) -> list:
        """Apply :meth:`sim_read`'s answers on the UI thread; returns the keys changed."""
        changed = []
        for key, record, result, refusal in reads:
            entry = self.sims.get(key)
            if entry is None:
                continue
            if record is None:
                if refusal is not None and refusal.status == 404:
                    entry.update(status="expired", error="rftools.io no longer has this run "
                                 "(results are kept 30 days).")
                else:
                    continue  # a failed read: try again next tick
            else:
                status = str(record.get("status") or entry.get("status"))
                entry.update(status=status, queuePosition=record.get("queuePosition"),
                             queueTotal=record.get("queueTotal"), stage=record.get("stage"),
                             lane=record.get("lane"))
                if status == "failed":
                    entry["error"] = str(record.get("errorMessage") or record.get("error")
                                         or "The run failed on rftools.io.")
                if status == "completed":
                    if result is None:
                        entry["status"] = "processing"  # the result is not readable yet
                        continue
                    entry["summary"] = _summary(entry, result)
                    entry["date"] = _now()
            changed.append(key)
            self.check_store.save_simulation(self._project_key(), key, _kept(entry))
        return changed

    def sim_cancel(self, key: str) -> str:
        entry = self.sims.get(key)
        if entry is None:
            return ""
        entry["watching"] = False
        self.check_store.save_simulation(self._project_key(), key, _kept(entry))
        return ("The run continues on rftools.io; its call is spent. Its result will appear "
                "here when you next open the plugin.")

    def sim_stale(self, key: str) -> bool:
        """Whether the board's inputs to a kept run have changed since it ran."""
        entry = self.sims.get(key)
        if not entry or not entry.get("digest"):
            return False
        _, job, _, _ = self._sim_job(key)
        return job is None or self._digest(job.params) != entry["digest"]

    def sim_poll_interval(self) -> float:
        """Seconds to the next poll: 2 s for a run's first 30 s, then 5 s (the SDK's)."""
        running = [self.sims[k] for k, _ in self.sim_poll_targets()]
        if not running:
            return 0.0
        youngest = max(e.get("started", 0) for e in running)
        return SIM_POLL_FAST_S if _clock() - youngest < SIM_POLL_FAST_FOR_S else SIM_POLL_SLOW_S

    def sim_preview(self, key: str) -> tuple:
        """Write a solved width (or gap) through the same preview, write and restore."""
        entry = self.sims.get(key) or {}
        summary, meta = entry.get("summary") or {}, entry.get("meta") or {}
        value, field_name = summary.get("value_mm"), meta.get("writeField")
        if value is None or field_name is None or not summary.get("reachable", True):
            return None, "This result has no value to write."
        if self.sim_stale(key):
            return None, "The board changed since this run: run it again first."
        mode, reason = self.write_mode()
        if mode is None:
            return None, reason
        netclass = key.split(":")[1]
        grid, _ = self.grid()
        grid_nm = N.mm_to_nm(grid or DEFAULT_GRID_MM)
        value_nm = round(value * NM_PER_MM / grid_nm) * grid_nm
        what = "gap" if field_name == N.DIFF_PAIR_GAP else "width"
        notes = [f"{netclass}: the field solver's {what} for {meta.get('target')} Ω on "
                 f"{key.split(':')[2]}."]
        if field_name == N.TRACK_WIDTH:
            notes.append("Existing tracks keep their width until they are re-routed or edited.")
        try:
            preview = N.make_preview(self.services.project, {netclass: {field_name: value_nm}},
                                     notes)
        except Exception as exc:
            return None, f"Could not read the net classes from KiCad ({type(exc).__name__})."
        if preview.empty:
            return None, f"{netclass} already has that value."
        if mode == MANUAL:
            preview = replace(preview, manual=reason)
        return preview, None

    # ── Options kept between runs ────────────────────────────────────────────

    def saved_options(self) -> dict:
        options = dict(self.services.settings.options or {})
        options["solder_mask_cover"] = self.solder_mask_cover
        grid, error = self.grid()
        if error is None:
            options["grid"] = grid
        rise, error = self.temp_rise()
        if error is None:
            options["temp_rise_c"] = rise
        return options


#: The free queue's explanation and the way past it (openspec kicad-simulations, D4).
FREE_QUEUE_TEXT = ("Free plans share rftools.io's simulation servers, so runs wait their turn. "
                   "Pro runs on its own 4-vCPU servers, with larger runs and more modes.")
#: A free run with nobody ahead usually starts within seconds (D8): no offer then.
STARTING_TEXT = "Waiting to start…"


def run_is_paid(entry: dict) -> bool:
    """Whether a run is on a paid lane: the run's own ``lane`` once the service has
    reported it, the account's plan at submission until then (D8)."""
    lane = str(entry.get("lane") or "").lower()
    if lane in ("paid", "gpu"):
        return True
    if lane == "free":
        return False
    return bool(entry.get("paid"))


def waits_behind_others(entry: dict) -> bool:
    pos = entry.get("queuePosition")
    return isinstance(pos, int) and not isinstance(pos, bool) and pos > 1
GO_PRO_URL = "https://rftools.io/pricing/?src=kicad_queue"
#: Where "See plans" goes from a spent allowance (openspec free-allowance, D9).
PLANS_URL = "https://rftools.io/pricing/?src=kicad_quota"


def offers_plans(refusal: Refusal | None) -> bool:
    """Whether *refusal* is a spent allowance (a 402 for the month's calls, the welcome
    calls included), which shows "See plans". Not a key, a rate limit, a credit
    shortfall or no connection."""
    return refusal is not None and refusal.kind == QUOTA and refusal.reason == "allowance"
SIM_POLL_FAST_S, SIM_POLL_SLOW_S, SIM_POLL_FAST_FOR_S = 2.0, 5.0, 30.0


def _clock() -> float:
    import time

    return time.time()


def _now() -> str:
    import time

    return time.strftime("%Y-%m-%d %H:%M")


def _job_meta(job: Any, write_field: str | None) -> dict:
    if isinstance(job, SIM.FieldSolverJob):
        return {"solveFor": job.solve_for, "frequency": job.frequency_hz,
                "notes": list(job.notes), "target": job.params["solveFor"]["target"],
                "writeField": write_field}
    return {"target": job.target_mohm, "pair": list(job.pair), "notes": list(job.notes)}


def _summary(entry: dict, result: Any) -> dict:
    """What is kept of a finished run: never the raw payload (D5)."""
    meta, params = entry.get("meta") or {}, entry.get("params") or {}
    if entry.get("kind") == SIM.FIELD_SOLVER:
        job = SIM.FieldSolverJob(params, tuple(meta.get("notes") or ()),
                                 meta.get("solveFor", "width"),
                                 meta.get("frequency", SIM.DEFAULT_FREQUENCY_HZ))
        r = SIM.read_field_solver(result or {}, job)
        return {"reachable": r.reachable, "value_mm": r.value_mm, "achieved": r.achieved_ohm,
                "eps": r.eps_eff, "loss": r.loss_db_per_m, "uncertainty": r.uncertainty,
                "frequency": r.frequency_hz, "cpwGap": r.cpw_gap_mm, "notes": list(r.notes)}
    job = SIM.PdnJob(params, float(meta.get("target") or 0), tuple(meta.get("pair") or ()),
                     tuple(meta.get("notes") or ()))
    r = SIM.read_pdn(result or {}, job)
    return {"passes": r.passes, "caps": list(r.caps), "worstHz": r.worst_hz,
            "violation": r.worst_violation_db, "target": r.target_mohm,
            "plot": SIM.impedance_svg(r), "notes": list(r.notes)}


def _kept(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if k != "watching" or v is False}


def _routed_layers(services: Any, names: list) -> dict:
    """:func:`netclasses.routed_layers` for the board, or nothing when it cannot be read
    (a board with no tracks, an older KiCad, the tests' fakes)."""
    board = getattr(services, "board", None)
    if board is None:
        return {}
    try:
        return N.routed_layers(board, names)
    except Exception as exc:  # best effort: "Routed on" falls back to the first layer
        log.info("Could not read where the net classes are routed (%s).", type(exc).__name__)
        return {}


# ── Text ─────────────────────────────────────────────────────────────────────


def figure_label(item: PlannedItem) -> str:
    c = item.computation
    target = _num(c.target_value) if c is not None and c.target_value is not None else None
    if item.figure == FIGURE_IMPEDANCE:
        return "Z₀ at the class width" + _structure_suffix(c)
    if item.figure == FIGURE_WIDTH_FOR_TARGET:
        label = f"Width for {target} Ω" if target else "Width for the target"
        return label + _structure_suffix(c)
    if item.figure == FIGURE_DIFF_IMPEDANCE:
        return "Zdiff at the class width and gap"
    if item.figure == FIGURE_GAP_FOR_TARGET:
        return f"Gap for {target} Ω differential" if target else "Gap for the target"
    if item.figure == FIGURE_CURRENT:
        amps = c.input_dict.get("current") if c is not None else None
        rise = c.input_dict.get("tempRise") if c is not None else None
        label = f"Width for {_num(amps)} A" if amps is not None else "Width for the current"
        return label + (f" at a {_num(rise)} °C rise" if rise is not None else "")
    if item.figure == FIGURE_VIA:
        return "Via Z, C, L and current"
    return item.figure


def _structure_suffix(c: Computation | None) -> str:
    """What a single-ended figure was computed as, where it is not plain microstrip
    or stripline: a solve's card said only "Width for 50 Ω" (review 2026-12-05)."""
    if c is not None and c.slug == COPLANAR:
        return f" (grounded CPW, gap {_mm(c.input_dict['gapWidth'])})"
    if c is not None and c.slug == COVERED_MICROSTRIP:
        return " (under solder mask)"
    return ""


def _formula(slug: str, provenance: dict | None) -> str:
    ref = (provenance or {}).get("formulaRef")
    if ref:
        return str(ref)
    return str(CALCULATORS.get(slug, {}).get("formulaRef") or "")


def _range_text(outside: tuple, provenance: dict | None, computation: Computation) -> str:
    """"inside", or "outside: " and each bound crossed (from the provenance's validRange)."""
    if (provenance or {}).get("validRange") is not None:
        notes = list(outside)
    else:  # no range from the service: the calculator's stated bounds
        notes = [flag.text() for flag in computation.out_of_range]
    return "outside: " + "; ".join(notes) if notes else "inside"


def _via_text(values: dict) -> str:
    parts = []
    for key, label, unit in (
        ("impedance", "Z", "Ω"),
        ("capacitancePF", "C", "pF"),
        ("inductanceNH", "L", "nH"),
        ("currentCapacityA", "I", "A"),
    ):
        value = values.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            parts.append(f"{label} {value:.4g} {unit}")
    return ", ".join(parts)


def _first(rows, figure: str) -> ResultRow | None:
    for row in rows:
        if row.figure == figure:
            return row
    return None


def _number(text: str, what: str, unit: str) -> tuple:
    """``(value or None when blank, error or None)``: a positive finite number."""
    text = (text or "").strip()
    if not text:
        return None, None
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        return None, f"{what} must be a number in {unit}, not {text!r}."
    if not math.isfinite(value) or value <= 0:
        return None, f"{what} must be more than 0 {unit}."
    return value, None


def _num(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    return f"{value:.6g}"


def _mm_bare(value: float | None) -> str:
    return "?" if value is None else f"{value:.4f}".rstrip("0").rstrip(".")


def _mm(value: float | None) -> str:
    return f"{_mm_bare(value)} mm"


def _ohm(value: float | None) -> str:
    return "?" if value is None else f"{value:.2f} Ω"
