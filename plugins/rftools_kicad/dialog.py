"""The wxPython dialog (task 4.1): a thin view over :class:`dialog_logic.DialogState`.

Every decision — the layer model under review, the class form, the budget,
the key flow, the run, the proposals and the write — is in
:mod:`rftools_kicad.dialog_logic`, which is tested without a display. This
module only lays out widgets, copies what the user types into the state, and
shows what the state says.

``import wx`` at the top is deliberate: when it fails, ``main.presenter``
falls back to the HTML report (:mod:`rftools_kicad.report`), which has no
write control. When wx imports but cannot open a window (no display), the
report is used too.

Layout: three tabs — 1 Layer model, 2 Net classes, 3 Results — above the key,
the run budget and the buttons (Run, Write to net classes…, Restore…, Close).
On a KiCad that cannot take a net-class write (10.0.6 and earlier), the write
buttons become "Values for Board Setup…" and "Previous values…": they show
the same preview with Board Setup's column names, the reason, and Copy values
(the clipboard) instead of a write.
"""
from __future__ import annotations

from typing import Any

import wx
import wx.lib.scrolledpanel as scrolled

from rftools_kicad import netclasses as N
from rftools_kicad.dialog_logic import COLUMNS, MANUAL, OK, STALE_LAYERS, DialogState

TITLE = "rftools.io board calculations"

APPLY_LABEL = "Write to net classes…"  # the web window's name for it
RESTORE_LABEL = "Restore previous values…"
MANUAL_APPLY_LABEL = "Values for Board Setup…"
MANUAL_RESTORE_LABEL = "Previous values…"
COPY_LABEL = "Copy values"
CHECK_PAGE, RESULTS_PAGE = 1, 3
#: The board check's findings list (openspec kicad-board-check, D3).
CHECK_COLUMNS = (("Verdict", 90), ("Check", 130), ("Finding", 560), ("Fix", 360))
CHECK_ANSWERS = (("voltage", "Supply V"), ("rise_ns", "Rise ns"))

#: Result columns' widths, in DIPs: COLUMNS then the note.
COLUMN_WIDTHS = (110, 70, 190, 110, 150, 90, 220, 170, 130, 60, 320)

WARN = wx.Colour(170, 60, 20)


def present(model: Any, netclasses: list, services: Any) -> int:
    """Show the dialog; returns the process exit code (main.present's contract)."""
    try:
        app = wx.App(False)
    except (Exception, SystemExit):  # wx exits when it cannot reach a display
        from rftools_kicad import report

        return report.present(model, netclasses, services)
    state = DialogState(model, netclasses, services)
    show(state)
    _save_options(state, services)
    del app
    return 0


def show(state: DialogState) -> None:
    """The native dialog on *state*, modal; also the web window's fallback."""
    dialog = MainDialog(None, state)
    try:
        dialog.ShowModal()
    finally:
        dialog.Destroy()


def _save_options(state: DialogState, services: Any) -> None:
    from rftools_kicad.settings import save_options

    try:
        save_options(state.saved_options(), path=services.settings.path)
    except OSError:
        pass  # options are a convenience; losing them costs nothing


class MainDialog(wx.Dialog):
    def __init__(self, parent: Any, state: DialogState) -> None:
        super().__init__(
            parent, title=TITLE,
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER | wx.MAXIMIZE_BOX,
        )
        self.state = state
        self.book = wx.Notebook(self)
        self.layers_page = scrolled.ScrolledPanel(self.book)
        self.check_page = scrolled.ScrolledPanel(self.book)
        self.classes_page = scrolled.ScrolledPanel(self.book)
        self.results_page = wx.Panel(self.book)
        self.book.AddPage(self.layers_page, "1  Layer model")
        self.book.AddPage(self.check_page, "2  Check board")
        self.book.AddPage(self.classes_page, "3  Net classes")
        self.book.AddPage(self.results_page, "4  Results")

        self._build_layers()
        self._build_check()
        self._build_classes()
        self._build_results()
        bottom = self._build_bottom()

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self.book, 1, wx.EXPAND | wx.ALL, self.FromDIP(8))
        sizer.Add(bottom, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, self.FromDIP(8))
        self.SetSizer(sizer)
        self.SetSize(self.FromDIP(wx.Size(1180, 760)))
        self.CentreOnScreen()
        self._refresh()
        if state.has_key:
            wx.CallAfter(self.on_check_allowance, None)

    # ── Page 2: the board check (openspec kicad-board-check) ─────────────────

    def _build_check(self) -> None:
        page = self.check_page
        gap = self.FromDIP(4)
        sizer = wx.BoxSizer(wx.VERTICAL)
        intro = wx.StaticText(page, label=(
            "One press checks every net class against rftools.io's calculators: impedance "
            "against its target, current capacity, voltage drop, clearance for the voltage, "
            "crosstalk between neighbouring tracks and via stubs. Targets and currents come from "
            "the Net classes page; add a supply voltage for power classes and a rise time for "
            "fast ones (empty: 1 ns). Findings come worst first."
        ))
        intro.Wrap(self.FromDIP(1100))
        sizer.Add(intro, 0, wx.ALL, gap)
        grid = wx.FlexGridSizer(cols=1 + len(CHECK_ANSWERS), vgap=gap, hgap=self.FromDIP(12))
        grid.Add(_bold(wx.StaticText(page, label="Net class")))
        for _, head in CHECK_ANSWERS:
            grid.Add(_bold(wx.StaticText(page, label=head)))
        for nc in self.state.netclasses:
            grid.Add(wx.StaticText(page, label=nc.name), 0, wx.ALIGN_CENTER_VERTICAL)
            form = self.state.forms[nc.name]
            for field, head in CHECK_ANSWERS:
                text = wx.TextCtrl(page, value=getattr(form, field), size=self.FromDIP((80, -1)))
                text.SetName(f"{nc.name}: {head}")
                text.Bind(wx.EVT_TEXT,
                          lambda event, n=nc.name, f=field: self.on_answer(n, f, event))
                grid.Add(text)
        sizer.Add(grid, 0, wx.ALL, gap)
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.check_cost = wx.StaticText(page, label="")
        row.Add(self.check_cost, 1, wx.ALIGN_CENTER_VERTICAL)
        check = wx.Button(page, label="Check board")
        check.Bind(wx.EVT_BUTTON, self.on_board_check)
        row.Add(check, 0)
        sizer.Add(row, 0, wx.EXPAND | wx.ALL, gap)
        self.check_status = wx.StaticText(page, label="")
        sizer.Add(self.check_status, 0, wx.ALL, gap)
        self.findings = wx.ListCtrl(page, style=wx.LC_REPORT | wx.LC_SINGLE_SEL | wx.LC_HRULES)
        for index, (head, width) in enumerate(CHECK_COLUMNS):
            self.findings.InsertColumn(index, head, width=self.FromDIP(width))
        self.findings.SetMinSize(self.FromDIP(wx.Size(-1, 300)))
        sizer.Add(self.findings, 1, wx.EXPAND | wx.ALL, gap)
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        self.show_button = wx.Button(page, label="Show on board")
        self.show_button.Bind(wx.EVT_BUTTON, self.on_show)
        self.fix_button = wx.Button(page, label="Write to class…")
        self.fix_button.Bind(wx.EVT_BUTTON, self.on_fix)
        buttons.Add(self.show_button, 0, wx.RIGHT, gap)
        buttons.Add(self.fix_button, 0, wx.RIGHT, gap)
        self.fs_button = wx.Button(page, label="Check with the field solver")
        self.fs_button.Bind(wx.EVT_BUTTON, self.on_field_solver)
        self.pdn_button = wx.Button(page, label="Simulate power delivery…")
        self.pdn_button.Bind(wx.EVT_BUTTON, self.on_power_delivery)
        buttons.Add(self.fs_button, 0, wx.RIGHT, gap)
        buttons.Add(self.pdn_button, 0)
        sizer.Add(buttons, 0, wx.ALL, gap)
        # Simulations (openspec kicad-simulations): one row per run, polled off the UI thread.
        sizer.Add(_bold(wx.StaticText(page, label="Simulations")), 0, wx.ALL, gap)
        self.sims_list = wx.ListCtrl(page, style=wx.LC_REPORT | wx.LC_SINGLE_SEL | wx.LC_HRULES)
        for index, (head, width) in enumerate((("Run", 260), ("Status or result", 820))):
            self.sims_list.InsertColumn(index, head, width=self.FromDIP(width))
        self.sims_list.SetMinSize(self.FromDIP(wx.Size(-1, 120)))
        sizer.Add(self.sims_list, 0, wx.EXPAND | wx.ALL, gap)
        sim_buttons = wx.BoxSizer(wx.HORIZONTAL)
        self.sim_write_button = wx.Button(page, label="Write result to class…")
        self.sim_write_button.Bind(wx.EVT_BUTTON, self.on_sim_write)
        self.sim_cancel_button = wx.Button(page, label="Stop waiting")
        self.sim_cancel_button.Bind(wx.EVT_BUTTON, self.on_sim_cancel)
        self.go_pro_button = wx.Button(page, label="Go Pro →")
        self.go_pro_button.Bind(wx.EVT_BUTTON, self.on_go_pro)
        for b in (self.sim_write_button, self.sim_cancel_button, self.go_pro_button):
            sim_buttons.Add(b, 0, wx.RIGHT, gap)
        sizer.Add(sim_buttons, 0, wx.ALL, gap)
        page.SetSizer(sizer)
        page.SetupScrolling(scroll_x=False)
        self._fill_check()
        self._fill_sims()
        if self.state.sim_poll_targets():  # runs left waiting last time are read again
            wx.CallAfter(self._ensure_poller)

    def _fill_check(self) -> None:
        state = self.state
        self.check_cost.SetLabel(state.check_cost_line())
        status = state.check_message
        if state.check_stale and state.check_findings:
            status = (f"The board changed since this check ({state.check_date}): check it "
                      "again before acting on it.")
        elif state.check_date and not status:
            status = f"Last checked {state.check_date}."
        self.check_status.SetLabel(status)
        self.check_status.SetForegroundColour(
            WARN if state.check_refusal is not None or state.check_stale else wx.NullColour)
        self.findings.DeleteAllItems()
        self._finding_ids = []
        for finding in state.check_findings:
            index = self.findings.InsertItem(self.findings.GetItemCount(),
                                             finding.verdict.replace("-", " "))
            self.findings.SetItem(index, 1, finding.kind.replace("-", " "))
            self.findings.SetItem(index, 2, finding.title)
            self.findings.SetItem(index, 3, finding.fix)
            if finding.verdict in ("fail", "near"):
                self.findings.SetItemTextColour(index, WARN)
            self._finding_ids.append(finding.id)
        self.check_page.Layout()

    # ── Simulations ──────────────────────────────────────────────────────────

    def _fill_sims(self) -> None:
        from rftools_kicad.dialog_logic import FREE_QUEUE_TEXT

        self.sims_list.DeleteAllItems()
        self._sim_keys = []
        queued_free = False
        for key, entry in self.state.sims.items():
            index = self.sims_list.InsertItem(self.sims_list.GetItemCount(), _sim_label(key))
            text, free_wait = _sim_text(self.state, key, entry)
            queued_free = queued_free or free_wait
            self.sims_list.SetItem(index, 1, text)
            self._sim_keys.append(key)
        self.go_pro_button.Show(queued_free)
        self.go_pro_button.SetToolTip(FREE_QUEUE_TEXT)
        self.check_page.Layout()

    def _start_sim(self, key: str) -> None:
        text, why = self.state.sim_estimate(key)
        if text is None:
            wx.MessageBox(why or "This simulation cannot run.", TITLE,
                          wx.OK | wx.ICON_INFORMATION, self)
            return
        if wx.MessageBox(f"{text}\n\nRun it?", TITLE, wx.YES_NO | wx.ICON_QUESTION,
                         self) != wx.YES:
            return
        said = self.state.sim_start(key)
        if said != "Submitted.":
            wx.MessageBox(said, TITLE, wx.OK | wx.ICON_WARNING, self)
        self._fill_sims()
        self._ensure_poller()

    def _ensure_poller(self) -> None:
        from rftools_kicad.poller import TICK_MS, Poller

        if getattr(self, "poller", None) is None:
            self.poller = Poller(self.state, lambda keys: self._fill_sims(),
                                 call_after=wx.CallAfter)
            self._poll_timer = wx.Timer(self)
            self.Bind(wx.EVT_TIMER, self.poller.tick, self._poll_timer)
            self._poll_timer.Start(TICK_MS)
            self.Bind(wx.EVT_WINDOW_DESTROY, self._stop_poller)

    def _stop_poller(self, event: Any = None) -> None:
        if getattr(self, "poller", None) is not None:
            self.poller.close()
            self._poll_timer.Stop()
        if event is not None:
            event.Skip()

    def on_field_solver(self, event: Any) -> None:
        finding = self._selected_finding()
        key = self.state.fs_job(finding)[0] if finding else None
        if key is None:
            wx.MessageBox("Select an impedance finding first.", TITLE,
                          wx.OK | wx.ICON_INFORMATION, self)
            return
        self._start_sim(key)

    def on_power_delivery(self, event: Any) -> None:
        classes = [name for name, why in self.state.pdn_classes() if not why]
        if not classes:
            wx.MessageBox("Enter a supply voltage for a power class, on a board with two planes "
                          "in the layer model.", TITLE, wx.OK | wx.ICON_INFORMATION, self)
            return
        with PowerDeliveryDialog(self, self.state, classes) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            name = dialog.apply()
        self._start_sim(f"pdn:{name}")

    def _selected_sim(self) -> str | None:
        index = self.sims_list.GetFirstSelected()
        return self._sim_keys[index] if 0 <= index < len(getattr(self, "_sim_keys", [])) else None

    def on_sim_write(self, event: Any) -> None:
        key = self._selected_sim()
        if key is None:
            wx.MessageBox("Select a finished field-solver run first.", TITLE,
                          wx.OK | wx.ICON_INFORMATION, self)
            return
        self._preview(*self.state.sim_preview(key))

    def on_sim_cancel(self, event: Any) -> None:
        key = self._selected_sim()
        if key is not None:
            wx.MessageBox(self.state.sim_cancel(key), TITLE, wx.OK | wx.ICON_INFORMATION, self)
            self._fill_sims()

    def on_go_pro(self, event: Any) -> None:
        from rftools_kicad.browser import open_url
        from rftools_kicad.dialog_logic import GO_PRO_URL

        open_url(GO_PRO_URL, wx_module=wx)

    def _selected_finding(self) -> str | None:
        index = self.findings.GetFirstSelected()
        return self._finding_ids[index] if 0 <= index < len(self._finding_ids) else None

    def on_answer(self, name: str, field: str, event: Any) -> None:
        self.state.set_answer(name, **{field: event.GetString()})

    def on_board_check(self, event: Any) -> None:
        with wx.BusyCursor():
            self.state.run_board_check()
        self._fill_check()
        self._refresh()

    def on_show(self, event: Any) -> None:
        finding = self._selected_finding()
        if finding is None:
            wx.MessageBox("Select a finding first.", TITLE, wx.OK | wx.ICON_INFORMATION, self)
            return
        self.check_status.SetLabel(self.state.show_on_board(finding))

    def on_fix(self, event: Any) -> None:
        finding = self._selected_finding()
        if finding is None:
            wx.MessageBox("Select a finding first.", TITLE, wx.OK | wx.ICON_INFORMATION, self)
            return
        self._preview(*self.state.check_preview(finding))

    # ── Page 1: the layer model ──────────────────────────────────────────────

    def _build_layers(self) -> None:
        page = self.layers_page
        page.DestroyChildren()
        gap = self.FromDIP(6)
        sizer = wx.BoxSizer(wx.VERTICAL)
        intro = wx.StaticText(page, label=(
            "Review the model before anything is computed. Tick the copper layers that are "
            "reference planes; the structures are derived again at once. "
            + self.state.plane_source_text()
        ))
        intro.Wrap(self.FromDIP(1050))
        sizer.Add(intro, 0, wx.ALL, gap)

        grid = wx.FlexGridSizer(cols=3, vgap=gap, hgap=self.FromDIP(12))
        grid.AddGrowableCol(2, 1)
        for label in ("Plane", "Copper layer", "Computed as"):
            grid.Add(_bold(wx.StaticText(page, label=label)))
        for row in self.state.layer_rows():
            box = wx.CheckBox(page)
            box.SetValue(row.plane)
            box.Bind(wx.EVT_CHECKBOX, lambda event, name=row.name: self.on_plane(name, event))
            grid.Add(box, 0, wx.ALIGN_TOP)
            grid.Add(_bold(wx.StaticText(page, label=row.name)), 0, wx.ALIGN_TOP)
            text = row.text + ("".join("\n• " + p for p in row.problems) if row.problems else "")
            detail = wx.StaticText(page, label=text)
            detail.Wrap(self.FromDIP(900))
            if row.problems:
                detail.SetForegroundColour(WARN)
            grid.Add(detail, 1, wx.EXPAND)
        sizer.Add(grid, 0, wx.EXPAND | wx.ALL, gap)

        other = [p for p in self.state.problems()
                 if not any(p in r.problems for r in self.state.layer_rows())]
        for problem in other:
            text = wx.StaticText(page, label="• " + problem)
            text.SetForegroundColour(WARN)
            text.Wrap(self.FromDIP(1050))
            sizer.Add(text, 0, wx.LEFT | wx.RIGHT, gap)
        reset = wx.Button(page, label="Reset to the proposal")
        reset.Bind(wx.EVT_BUTTON, self.on_reset_planes)
        sizer.Add(reset, 0, wx.ALL, gap)
        page.SetSizer(sizer)
        page.SetupScrolling(scroll_x=False)
        page.Layout()

    def on_plane(self, name: str, event: Any) -> None:
        self.state.set_plane(name, event.IsChecked())
        wx.CallAfter(self._model_changed)  # the checkbox is rebuilt; leave its handler first

    def on_reset_planes(self, event: Any) -> None:
        self.state.reset_planes()
        wx.CallAfter(self._model_changed)

    def _model_changed(self) -> None:
        self._build_layers()
        self._build_classes()
        self._fill_results()
        self._refresh()

    # ── Page 2: the net classes ──────────────────────────────────────────────

    def _build_classes(self) -> None:
        page = self.classes_page
        page.DestroyChildren()
        state = self.state
        gap = self.FromDIP(6)
        sizer = wx.BoxSizer(wx.VERTICAL)

        options = wx.BoxSizer(wx.HORIZONTAL)
        mask = wx.CheckBox(page, label="Outer layers under their solder mask")
        mask.SetValue(state.solder_mask_cover)
        mask.SetToolTip(
            "Computes outer layers with controlled-impedance under the stackup's solder mask "
            "instead of as bare microstrip."
        )
        mask.Bind(wx.EVT_CHECKBOX, self.on_mask)
        options.Add(mask, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, self.FromDIP(24))
        options.Add(wx.StaticText(page, label="Manufacturing grid"), 0,
                    wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, gap)
        grid_text = wx.TextCtrl(page, value=state.grid_text, size=self.FromDIP(wx.Size(70, -1)))
        grid_text.Bind(wx.EVT_TEXT, self.on_grid)
        options.Add(grid_text, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, gap)
        options.Add(wx.StaticText(page, label="mm"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT,
                    self.FromDIP(24))
        options.Add(wx.StaticText(page, label="Temperature rise"), 0,
                    wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, gap)
        rise_text = wx.TextCtrl(page, value=state.temp_rise_text,
                                size=self.FromDIP(wx.Size(50, -1)))
        rise_text.SetToolTip("How much a current may heat its trace: the widths for a current "
                             "are computed for this rise.")
        rise_text.Bind(wx.EVT_TEXT, self.on_rise)
        options.Add(rise_text, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, gap)
        options.Add(wx.StaticText(page, label="°C"), 0, wx.ALIGN_CENTER_VERTICAL)
        sizer.Add(options, 0, wx.ALL, gap)

        intro = wx.StaticText(page, label=(
            "Tick the classes to compute. A class is board-wide but an impedance width is "
            "per layer: the width written to a class is the one for the layer it is routed "
            "on. Targets, gap and current are optional. A coplanar gap computes outer layers "
            "as grounded coplanar waveguide. Each computation is one API call; repeats are "
            "answered from the cache for free."
        ))
        intro.Wrap(self.FromDIP(1050))
        sizer.Add(intro, 0, wx.ALL, gap)

        heads = ("Net class", "Routed on", "Also on", "Z₀", "Z₀ target Ω", "Zdiff target Ω",
                 "CPW gap mm", "Current A", "Via", "Class values (mm)")
        table = wx.FlexGridSizer(cols=len(heads), vgap=gap, hgap=self.FromDIP(10))
        for head in heads:
            table.Add(_bold(wx.StaticText(page, label=head)), 0, wx.ALIGN_BOTTOM)
        layers = state.trace_layers()
        self._class_boxes: dict = {}
        number = self.FromDIP(wx.Size(70, -1))
        for nc in state.netclasses:
            form = state.forms[nc.name]
            name = nc.name
            select = wx.CheckBox(page, label=name)
            select.SetValue(form.selected)
            select.Bind(wx.EVT_CHECKBOX, lambda e, n=name: self.on_form(n, selected=e.IsChecked()))
            table.Add(select, 0, wx.ALIGN_CENTER_VERTICAL)
            self._class_boxes[name] = {"selected": select}

            choice = wx.Choice(page, choices=layers or ["(no signal layer)"])
            if form.layer in layers:
                choice.SetSelection(layers.index(form.layer))
            choice.Enable(bool(layers))
            choice.Bind(wx.EVT_CHOICE, lambda e, n=name: self.on_form(
                n, layer=e.GetString()))
            table.Add(choice, 0, wx.ALIGN_CENTER_VERTICAL)

            also = wx.Button(page, label=_also_label(form.extra_layers),
                             style=wx.BU_EXACTFIT)
            also.Enable(len(layers) > 1)
            also.Bind(wx.EVT_BUTTON, lambda e, n=name, b=also: self.on_also(n, b))
            table.Add(also, 0, wx.ALIGN_CENTER_VERTICAL)

            se = wx.CheckBox(page)
            se.SetValue(form.single_ended)
            se.SetToolTip("Impedance at the class's current track width")
            se.Bind(wx.EVT_CHECKBOX, lambda e, n=name: self.on_form(n, single_ended=e.IsChecked()))
            table.Add(se, 0, wx.ALIGN_CENTER)
            self._class_boxes[name]["single_ended"] = se

            for key in ("impedance_target", "diff_target", "cpw_gap", "current"):
                text = wx.TextCtrl(page, value=getattr(form, key), size=number)
                text.Bind(wx.EVT_TEXT, lambda e, n=name, k=key: self.on_form(
                    n, **{k: e.GetString()}))
                table.Add(text, 0, wx.ALIGN_CENTER_VERTICAL)

            via = wx.CheckBox(page)
            via.SetValue(form.via)
            via.SetToolTip("Via impedance, capacitance, inductance and current capacity")
            via.Bind(wx.EVT_CHECKBOX, lambda e, n=name: self.on_form(n, via=e.IsChecked()))
            table.Add(via, 0, wx.ALIGN_CENTER)

            table.Add(wx.StaticText(page, label=_class_values(nc)), 0, wx.ALIGN_CENTER_VERTICAL)
        sizer.Add(table, 0, wx.ALL, gap)

        self.form_errors = wx.StaticText(page, label="")
        self.form_errors.SetForegroundColour(WARN)
        sizer.Add(self.form_errors, 0, wx.ALL, gap)
        page.SetSizer(sizer)
        page.SetupScrolling()
        page.Layout()

    def on_form(self, name: str, **values: Any) -> None:
        form = self.state.set_form(name, **values)
        # The class ticks itself when a value is typed in it, and its Z0 box follows
        # the class (DialogState.set_form): show both without rebuilding the row.
        for field, box in self._class_boxes.get(name, {}).items():
            if box.GetValue() != getattr(form, field):
                box.SetValue(getattr(form, field))
        self._refresh()

    def on_also(self, name: str, button: Any) -> None:
        form = self.state.forms[name]
        others = [x for x in self.state.trace_layers() if x != form.layer]
        with wx.MultiChoiceDialog(self, f"Also compute {name} on:", "Layers", others) as dialog:
            dialog.SetSelections([others.index(x) for x in form.extra_layers if x in others])
            if dialog.ShowModal() != wx.ID_OK:
                return
            chosen = tuple(others[i] for i in dialog.GetSelections())
        self.state.set_form(name, extra_layers=chosen)
        button.SetLabel(_also_label(chosen))
        self.classes_page.Layout()
        self._refresh()

    def on_mask(self, event: Any) -> None:
        self.state.solder_mask_cover = event.IsChecked()
        self._refresh()

    def on_grid(self, event: Any) -> None:
        self.state.grid_text = event.GetString()
        self._refresh()

    def on_rise(self, event: Any) -> None:
        self.state.temp_rise_text = event.GetString()
        self._refresh()

    # ── Page 3: the results ──────────────────────────────────────────────────

    def _build_results(self) -> None:
        page = self.results_page
        sizer = wx.BoxSizer(wx.VERTICAL)
        self.stale = wx.StaticText(page, label="")
        self.stale.SetForegroundColour(WARN)
        sizer.Add(self.stale, 0, wx.ALL, self.FromDIP(4))
        self.table = wx.ListCtrl(page, style=wx.LC_REPORT | wx.LC_HRULES | wx.LC_VRULES)
        headers = COLUMNS + ("Note",)
        if len(headers) != len(COLUMN_WIDTHS):  # zip(strict=True) needs Python 3.10
            raise ValueError("COLUMN_WIDTHS needs one width per result column and the note")
        for index, (head, width) in enumerate(zip(headers, COLUMN_WIDTHS)):
            self.table.InsertColumn(index, head, width=self.FromDIP(width))
        sizer.Add(self.table, 1, wx.EXPAND | wx.ALL, self.FromDIP(4))
        self.refusal_text = wx.StaticText(page, label="")
        self.refusal_text.SetForegroundColour(WARN)
        sizer.Add(self.refusal_text, 0, wx.ALL, self.FromDIP(4))
        page.SetSizer(sizer)

    def _fill_results(self) -> None:
        self.table.DeleteAllItems()
        for row in self.state.results:
            index = self.table.InsertItem(self.table.GetItemCount(), row.cells()[0])
            for column, cell in enumerate(row.cells()[1:] + (row.note,), start=1):
                self.table.SetItem(index, column, cell)
            if row.status != OK:
                self.table.SetItemTextColour(index, WARN)
        self.stale.SetLabel(
            (self.state.stale_reason or STALE_LAYERS) if self.state.results_stale else ""
        )
        # The text alone, the pricing address in it: the wx fallback has no "See plans".
        self.refusal_text.SetLabel("\n".join(r.message for r in self.state.refusals))
        self.refusal_text.Wrap(self.FromDIP(1100))
        self.results_page.Layout()

    # ── The key, the budget and the buttons ──────────────────────────────────

    def on_get_key(self, _event: Any = None) -> None:
        """Open the key link; when no browser opens, copy it and say where it is."""
        from rftools_kicad.browser import open_url

        url = self.state.services.key_url
        if open_url(url, wx_module=wx):
            return
        copied = False
        if wx.TheClipboard.Open():
            try:
                copied = bool(wx.TheClipboard.SetData(wx.TextDataObject(url)))
                wx.TheClipboard.Flush()
            finally:
                wx.TheClipboard.Close()
        how = "It is copied to the clipboard; paste it into your browser." if copied else \
            "Copy it into your browser."
        wx.MessageBox(f"Your browser could not be opened from KiCad.\n\n{url}\n\n{how}",
                      "Get a free key", wx.OK | wx.ICON_INFORMATION, self)

    def _build_bottom(self) -> Any:
        panel = wx.Panel(self)
        gap = self.FromDIP(6)
        sizer = wx.BoxSizer(wx.VERTICAL)

        key = wx.BoxSizer(wx.HORIZONTAL)
        self.key_status = wx.StaticText(panel, label="")
        key.Add(self.key_status, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, gap)
        get_key = wx.Button(panel, label="Get a free key")
        get_key.SetToolTip(self.state.services.key_url)
        get_key.Bind(wx.EVT_BUTTON, self.on_get_key)
        key.Add(get_key, 0, wx.RIGHT, gap)
        self.key_field = wx.TextCtrl(panel, style=wx.TE_PASSWORD,
                                     size=self.FromDIP(wx.Size(260, -1)))
        self.key_field.SetHint("Paste a key (rfc_…)")
        key.Add(self.key_field, 0, wx.RIGHT, gap)
        save = wx.Button(panel, label="Save key")
        save.Bind(wx.EVT_BUTTON, self.on_save_key)
        key.Add(save)
        sizer.Add(key, 0, wx.EXPAND | wx.BOTTOM, gap)

        budget = wx.BoxSizer(wx.HORIZONTAL)
        self.budget_text = _bold(wx.StaticText(panel, label=""))
        budget.Add(self.budget_text, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, gap)
        check = wx.Button(panel, label="Check allowance")
        check.SetToolTip("Reads the calls left this month. Reading it is free.")
        check.Bind(wx.EVT_BUTTON, self.on_check_allowance)
        budget.Add(check)
        sizer.Add(budget, 0, wx.EXPAND | wx.BOTTOM, gap)

        self.write_note = wx.StaticText(panel, label="")
        self.write_note.SetForegroundColour(WARN)
        sizer.Add(self.write_note, 0, wx.EXPAND | wx.BOTTOM, gap)

        buttons = wx.BoxSizer(wx.HORIZONTAL)
        self.run_button = wx.Button(panel, label="Run")
        self.run_button.Bind(wx.EVT_BUTTON, self.on_run)
        self.apply_button = wx.Button(panel, label=APPLY_LABEL)
        self.apply_button.Bind(wx.EVT_BUTTON, self.on_apply)
        self.restore_button = wx.Button(panel, label=RESTORE_LABEL)
        self.restore_button.Bind(wx.EVT_BUTTON, self.on_restore)
        close = wx.Button(panel, id=wx.ID_CLOSE, label="Close")
        close.Bind(wx.EVT_BUTTON, lambda e: self.EndModal(wx.ID_CLOSE))
        self.SetEscapeId(wx.ID_CLOSE)
        for button in (self.run_button, self.apply_button, self.restore_button):
            buttons.Add(button, 0, wx.RIGHT, gap)
        buttons.AddStretchSpacer()
        buttons.Add(close)
        sizer.Add(buttons, 0, wx.EXPAND)
        panel.SetSizer(sizer)
        return panel

    def _refresh(self) -> None:
        state = self.state
        self.key_status.SetLabel(state.key_status())
        self.budget_text.SetLabel(state.budget_line())
        if hasattr(self, "form_errors"):
            self.form_errors.SetLabel("\n".join(state.errors()))
        mode, reason = state.write_mode()
        manual = mode == MANUAL
        self.apply_button.SetLabel(MANUAL_APPLY_LABEL if manual else APPLY_LABEL)
        self.restore_button.SetLabel(MANUAL_RESTORE_LABEL if manual else RESTORE_LABEL)
        can_apply = bool(state.results) and not state.results_stale and mode is not None
        self.apply_button.Enable(can_apply)
        self.apply_button.SetToolTip(reason or "Preview the widths and gaps, then confirm.")
        note = reason if manual else ""
        if self.write_note.GetLabel() != note:
            self.write_note.SetLabel(note)
            self.write_note.Wrap(self.FromDIP(1100))
        self.Layout()

    def on_check_allowance(self, event: Any) -> None:
        with wx.BusyCursor():
            self.state.refresh_usage()
        self._refresh()

    def on_save_key(self, event: Any) -> None:
        with wx.BusyCursor():
            saved, message = self.state.save_key(self.key_field.GetValue())
        if saved:
            self.key_field.SetValue("")
        wx.MessageBox(message, TITLE, wx.OK | (wx.ICON_INFORMATION if saved else wx.ICON_ERROR),
                      self)
        self._refresh()

    def on_run(self, event: Any) -> None:
        state = self.state
        with wx.BusyCursor():
            state.refresh_usage()  # free
        self._refresh()
        ok, message = state.run_check()
        if not ok:
            wx.MessageBox(message, TITLE, wx.OK | wx.ICON_INFORMATION, self)
            return
        if wx.MessageBox(message + "\n\nRun now?", TITLE,
                         wx.YES_NO | wx.ICON_QUESTION, self) != wx.YES:
            return
        total = max(1, len(state.plan().items))
        progress = wx.ProgressDialog(TITLE, "Computing…", maximum=total, parent=self,
                                     style=wx.PD_APP_MODAL | wx.PD_AUTO_HIDE | wx.PD_CAN_ABORT)
        try:
            summary = state.run(  # Cancel answers False: the run asks nothing more
                lambda done, count, label: progress.Update(min(done, total), label or " ")[0]
            )
        finally:
            progress.Destroy()
        self._fill_results()
        self.book.SetSelection(RESULTS_PAGE)
        self._refresh()
        if summary.message:
            wx.MessageBox(summary.message, TITLE, wx.OK | wx.ICON_ERROR, self)

    def on_apply(self, event: Any) -> None:
        self._preview(*self.state.preview())

    def on_restore(self, event: Any) -> None:
        self._preview(*self.state.restore_preview())

    def _preview(self, preview: Any, reason: str | None) -> None:
        if preview is None:
            wx.MessageBox(reason, TITLE, wx.OK | wx.ICON_INFORMATION, self)
        elif preview.manual:  # this KiCad cannot take the write: the values, to enter by hand
            with PreviewDialog(self, preview) as dialog:
                dialog.ShowModal()
        else:
            self._write(preview)

    def _write(self, preview: Any) -> None:
        result = self.state.apply(preview, self._confirm)
        if result.cancelled:
            return
        if result.applied:
            icon = wx.ICON_INFORMATION
        elif result.status == N.STATUS_DAMAGED:
            icon = wx.ICON_ERROR
        else:
            icon = wx.ICON_WARNING
        wx.MessageBox(result.message, TITLE, wx.OK | icon, self)
        self._build_classes()  # the classes' current values, as KiCad now reports them
        self._fill_check()  # a write marks the board check's findings as the old values'
        self._refresh()

    def _confirm(self, preview: Any) -> bool:
        with PreviewDialog(self, preview) as dialog:
            return dialog.ShowModal() == wx.ID_OK


def _sim_label(key: str) -> str:
    kind, name, *rest = key.split(":")
    if kind == "pdn":
        return f"Power delivery · {name}"
    return f"Field solver · {name} on {rest[0] if rest else ''}"


def _sim_text(state: DialogState, key: str, entry: dict) -> tuple:
    """``(status or result text, whether it waits in the free queue)``."""
    from rftools_kicad.dialog_logic import (
        FREE_QUEUE_TEXT,
        STARTING_TEXT,
        run_is_paid,
        waits_behind_others,
    )
    from rftools_kicad.simulations import FIELD_SOLVER, hz_text

    status = entry.get("status")
    if status in ("queued", "submitting", "processing") and entry.get("watching") is False:
        return "Running on rftools.io; the result appears when you next open the plugin.", False
    if status in ("queued", "submitting"):
        if run_is_paid(entry):
            return "Starting the run…", False
        if not waits_behind_others(entry):
            return STARTING_TEXT, False
        pos, total = entry.get("queuePosition"), entry.get("queueTotal")
        return f"#{pos} of {total or pos} in the free queue. {FREE_QUEUE_TEXT} Go Pro →", True
    if status == "processing":
        return "Running…", False
    if status == "completed" and entry.get("summary"):
        s, meta = entry["summary"], entry.get("meta") or {}
        old = " (made for the board's old values)" if state.sim_stale(key) else ""
        if entry.get("kind") == FIELD_SOLVER:
            what = "gap" if meta.get("solveFor") == "spacing" else "width"
            value = s.get("value_mm")
            text = (f"{what} for {meta.get('target')} Ω: {value:.3f} mm · "
                    f"{s.get('achieved') or 0:.2f} Ω · εeff {s.get('eps') or 0:.3f}"
                    if value is not None else "no solution")
            return text + old, False
        verdict = ("target met" if s.get("passes") else
                   f"target not met (+{(s.get('violation') or 0):.1f} dB at "
                   f"{hz_text(s.get('worstHz'))})")
        return f"{verdict}; decoupling: {', '.join(s.get('caps') or ()) or 'none'}{old}", False
    return str(entry.get("error") or status or ""), False


class PowerDeliveryDialog(wx.Dialog):
    """The power delivery questions: class, load (list or selection), current, ripple."""

    def __init__(self, parent: Any, state: DialogState, classes: list) -> None:
        super().__init__(parent, title="Simulate power delivery")
        self.state = state
        gap = self.FromDIP(6)
        grid = wx.FlexGridSizer(cols=2, vgap=gap, hgap=gap)
        self.cls = wx.Choice(self, choices=classes)
        self.cls.SetSelection(0)
        refs = [f.reference for f in state.footprint_choices()]
        self.load = wx.Choice(self, choices=refs)
        current = state.load_answer(classes[0], "load")
        if current in refs:
            self.load.SetSelection(refs.index(current))
        use = wx.Button(self, label="Use selection")
        use.Bind(wx.EVT_BUTTON, self.on_use_selection)
        self.current = wx.TextCtrl(self, value=state.load_answer(classes[0], "current"))
        self.ripple = wx.TextCtrl(self, value=state.load_answer(classes[0], "ripple", "5"))
        load_row = wx.BoxSizer(wx.HORIZONTAL)
        load_row.Add(self.load, 1, wx.RIGHT, gap)
        load_row.Add(use, 0)
        for label, control in (("Power class", self.cls), ("Load", load_row),
                               ("Transient current (A)", self.current),
                               ("Allowed ripple (%)", self.ripple)):
            grid.Add(wx.StaticText(self, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
            grid.Add(control, 1, wx.EXPAND)
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(grid, 1, wx.ALL | wx.EXPAND, gap * 2)
        sizer.Add(self.CreateButtonSizer(wx.OK | wx.CANCEL), 0, wx.ALL | wx.EXPAND, gap)
        self.SetSizerAndFit(sizer)

    def on_use_selection(self, event: Any) -> None:
        name = self.cls.GetStringSelection()
        message = self.state.use_selection(name)
        ref = self.state.load_answer(name, "load")
        index = self.load.FindString(ref) if ref else wx.NOT_FOUND
        if index != wx.NOT_FOUND:
            self.load.SetSelection(index)
        else:
            wx.MessageBox(message, TITLE, wx.OK | wx.ICON_INFORMATION, self)

    def apply(self) -> str:
        name = self.cls.GetStringSelection()
        self.state.set_load(name, load=self.load.GetStringSelection(),
                            current=self.current.GetValue(), ripple=self.ripple.GetValue())
        return name


class PreviewDialog(wx.Dialog):
    """Every field of each class, current → proposed.

    For a write, OK writes and Cancel sends nothing. For a preview marked
    ``manual`` (a KiCad that cannot take the write), the fields carry Board
    Setup's column names under the reason, and the buttons are Copy values and
    Close: nothing can be written from it.
    """

    def __init__(self, parent: Any, preview: Any) -> None:
        restore = preview.action == N.ACTION_RESTORE
        self.preview = preview
        manual = bool(preview.manual)
        if manual:
            title = "Previous net-class values" if restore else "Net-class values for Board Setup"
        else:
            title = "Restore net classes" if restore else "Write to net classes"
        super().__init__(parent, title=title, style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        gap = self.FromDIP(8)
        sizer = wx.BoxSizer(wx.VERTICAL)
        if manual:
            text = (
                f"{preview.manual} Keep this window open while you enter them, or copy them."
            )
        else:
            text = (
                "Only the values marked below change: track width, differential-pair width "
                "and differential-pair gap. Every other setting of every class stays as it is. "
                "The previous values are recorded, so Restore can write them back."
            )
        intro = wx.StaticText(self, label=text)
        intro.Wrap(self.FromDIP(640))
        sizer.Add(intro, 0, wx.ALL, gap)
        table = wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_HRULES,
                            size=self.FromDIP(wx.Size(660, 220)))
        if manual:
            heads = ("Net class", "Board Setup column", "Current", "Enter")
        else:
            heads = ("Net class", "Field", "Current", "Restored to" if restore else "Proposed")
        for index, head in enumerate(heads):
            table.InsertColumn(index, head, width=self.FromDIP(150))
        labels = N.BOARD_SETUP_COLUMNS if manual else N.FIELD_LABELS
        for netclass in preview.classes:
            for label, current, proposed, changes in netclass.rows(labels):
                row = table.InsertItem(table.GetItemCount(), netclass.netclass)
                table.SetItem(row, 1, label)
                table.SetItem(row, 2, current)
                table.SetItem(row, 3, proposed)
                if changes:
                    table.SetItemFont(row, _bold_font(table))
        sizer.Add(table, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, gap)
        if preview.notes:
            notes = wx.StaticText(self, label="\n".join(preview.notes))
            notes.Wrap(self.FromDIP(640))
            sizer.Add(notes, 0, wx.ALL, gap)
        if manual:
            buttons = wx.BoxSizer(wx.HORIZONTAL)
            copy = wx.Button(self, label=COPY_LABEL)
            copy.Bind(wx.EVT_BUTTON, self.on_copy)
            buttons.Add(copy, 0, wx.RIGHT, gap)
            self.copied = wx.StaticText(self, label="")
            buttons.Add(self.copied, 0, wx.ALIGN_CENTER_VERTICAL)
            buttons.AddStretchSpacer()
            close = wx.Button(self, wx.ID_CLOSE, label="Close")
            close.Bind(wx.EVT_BUTTON, lambda e: self.EndModal(wx.ID_CLOSE))
            self.SetEscapeId(wx.ID_CLOSE)
            buttons.Add(close)
        else:
            buttons = wx.StdDialogButtonSizer()
            ok = wx.Button(self, wx.ID_OK, label="Restore" if restore else "Write to net classes")
            buttons.AddButton(ok)
            buttons.AddButton(wx.Button(self, wx.ID_CANCEL))
            buttons.Realize()
        sizer.Add(buttons, 0, wx.EXPAND | wx.ALL, gap)
        self.SetSizerAndFit(sizer)
        self.CentreOnParent()

    def on_copy(self, event: Any) -> None:
        copied = copy_text(self.preview.manual_text())
        self.copied.SetLabel("Copied." if copied else "The clipboard could not be opened.")
        self.Layout()


def copy_text(text: str) -> bool:
    """Put *text* on the clipboard; False when the clipboard cannot be opened."""
    clipboard = wx.TheClipboard
    if not clipboard.Open():
        return False
    try:
        clipboard.SetData(wx.TextDataObject(text))
    finally:
        clipboard.Close()
    clipboard.Flush()  # keep it after the plugin exits, where the platform can
    return True


# ── Helpers ──────────────────────────────────────────────────────────────────


def _bold(control: Any) -> Any:
    control.SetFont(_bold_font(control))
    return control


def _bold_font(control: Any) -> Any:
    font = control.GetFont()
    font.SetWeight(wx.FONTWEIGHT_BOLD)
    return font


def _also_label(layers: tuple) -> str:
    return f"Also on {len(layers)}…" if layers else "Also on…"


def _class_values(nc: Any) -> str:
    def mm(nm: int | None) -> str:
        return "–" if nm is None else f"{nm / 1e6:g}"

    return (
        f"track {mm(nc.track_width_nm)} · pair {mm(nc.diff_pair_width_nm)}/"
        f"{mm(nc.diff_pair_gap_nm)} · via {mm(nc.via_diameter_nm)}/{mm(nc.via_drill_nm)}"
    )
