"""The page's actions call the dialog state as the native dialog does (site-design 5.3)."""
from __future__ import annotations

from rftools_kicad import webui as U
from rftools_kicad.dialog_logic import DialogState
from rftools_kicad.mapping import NetClassValues
from rftools_kicad.stackup import layer_model
from tests.support import (
    BROKEN_KICAD,
    FIXED_KICAD,
    FakeKiCad,
    FakeProject,
    FakeServices,
    four_layer,
    sample_classes,
)


class FakeUi:
    def __init__(self, browser: bool = True):
        self.browser = browser
        self.opened: list = []
        self.copied: list = []
        self.closed = False
        self.steps: list = []
        self.finished = False

    def open_url(self, url):
        self.opened.append(url)
        return self.browser

    def copy(self, text):
        self.copied.append(text)
        return True

    def close(self):
        self.closed = True

    def progress(self, done, count, label):
        self.steps.append((done, count))

    def progress_done(self):
        self.finished = True


def project_state(tmp_path, version=FIXED_KICAD, **kwargs):
    kicad = FakeKiCad(sample_classes(), version=version)
    project = FakeProject(kicad)
    classes = [NetClassValues.from_kipy(nc) for nc in project.get_net_classes()]
    services = FakeServices(tmp_path, project=project, **kwargs)
    return DialogState(layer_model(four_layer()), classes, services), kicad


def every_region(session) -> str:
    return "".join(U.render_regions(session).values())


def test_typing_in_a_field_never_rerenders_main(tmp_path):
    state, _ = project_state(tmp_path)
    session, ui = U.start(state), FakeUi()
    messages = (
        {"action": "form", "name": "HighSpeed", "field": "impedance_target", "value": "5"},
        {"action": "form", "name": "HighSpeed", "field": "selected", "value": True},
        {"action": "form", "name": "HighSpeed", "field": "extra_layers", "value": ["B.Cu"]},
        {"action": "grid", "text": "0.01"},
        {"action": "mask", "on": True},
    )
    for message in messages:
        assert "main" not in U.handle(session, message, ui).regions, message
    form = state.forms["HighSpeed"]
    assert form.impedance_target == "5" and form.selected and form.extra_layers == ("B.Cu",)
    assert state.grid_text == "0.01" and state.solder_mask_cover


def test_run_shows_results_and_spends_like_native(tmp_path):
    def prepared(path):
        state, _ = project_state(path)
        state.set_form("HighSpeed", selected=True, impedance_target="50")
        state.set_form("Power", selected=True, single_ended=False, current="2")
        return state

    (tmp_path / "web").mkdir()
    (tmp_path / "native").mkdir()
    web, native = prepared(tmp_path / "web"), prepared(tmp_path / "native")
    session, ui = U.Session(web, step="classes"), FakeUi()

    U.handle(session, {"action": "run"}, ui)
    assert session.panel == "confirm_run" and "Run" in every_region(session)
    update = U.handle(session, {"action": "run_confirmed"}, ui)
    assert set(update.regions) == set(U.REGIONS)
    assert session.step == "results" and session.panel is None and web.results

    native.refresh_usage()  # what dialog.on_run does: usage, the check, then the run
    assert native.run_check()[0]
    native.run()
    assert web.services.client.calls == native.services.client.calls
    assert ui.steps  # progress was reported


def test_a_refused_key_is_not_echoed(tmp_path):
    state, _ = project_state(tmp_path, key=None)
    session, ui = U.start(state), FakeUi()
    U.handle(session, {"action": "save_key", "text": "  rfc_bad\n"}, ui)
    assert session.panel == "key" and session.notice_error and session.notice
    assert "rfc_bad" not in every_region(session)


def test_first_run_opens_the_key_panel_without_locking(tmp_path):
    state, _ = project_state(tmp_path, key=None)
    session, ui = U.start(state), FakeUi()
    assert session.panel == "key"
    U.handle(session, {"action": "close_panel"}, ui)
    U.handle(session, {"action": "step", "step": "classes"}, ui)
    assert session.panel is None
    assert 'data-field="current"' in U.render_regions(session)["main"]
    U.handle(session, {"action": "run"}, ui)  # running needs a key: the key panel says so
    assert session.panel == "key" and "API key" in session.notice


def test_open_goes_to_the_system_browser(tmp_path):
    state, _ = project_state(tmp_path)
    session, ui = U.start(state), FakeUi()
    U.handle(session, {"action": "open", "href": "https://rftools.io/docs/api/kicad/"}, ui)
    for refused in ("javascript:alert(1)", "file:///etc/passwd", "http://example.com/"):
        U.handle(session, {"action": "open", "href": refused}, ui)
    assert ui.opened == ["https://rftools.io/docs/api/kicad/"]


def test_get_key_without_a_browser_copies_the_link(tmp_path):
    state, _ = project_state(tmp_path, key=None)
    session, ui = U.start(state), FakeUi(browser=False)
    U.handle(session, {"action": "get_key"}, ui)
    assert ui.opened == [state.services.key_url] and ui.copied == [state.services.key_url]
    assert "copied to the clipboard" in session.notice


def test_write_on_10_0_6_offers_values_not_write(tmp_path):
    state, kicad = project_state(tmp_path, version=BROKEN_KICAD)
    state.set_form("HighSpeed", selected=True, impedance_target="50")
    state.run()
    session, ui = U.Session(state, step="results"), FakeUi()
    U.handle(session, {"action": "write"}, ui)
    assert session.panel == "values"
    panel = U.render_regions(session)["panel"]
    assert "Copy values" in panel and 'data-action="confirm"' not in panel
    U.handle(session, {"action": "copy_values"}, ui)
    assert ui.copied == [session.preview.manual_text()] and kicad.sent == []


def test_write_previews_then_confirms_like_native(tmp_path):
    state, kicad = project_state(tmp_path)
    state.set_form("HighSpeed", selected=True, impedance_target="50")
    state.run()
    session, ui = U.Session(state, step="results"), FakeUi()
    U.handle(session, {"action": "write"}, ui)
    assert session.panel == "write" and kicad.sent == []
    assert 'data-action="confirm"' in U.render_regions(session)["panel"]
    U.handle(session, {"action": "confirm"}, ui)
    assert kicad.sent  # written, through the same state.apply as the native dialog
    assert session.panel == "notice" and session.preview is None


def test_close_and_unknown_actions(tmp_path):
    state, _ = project_state(tmp_path)
    session, ui = U.start(state), FakeUi()
    assert U.handle(session, {"action": "nonsense"}, ui) == U.Update(())
    # The window ends itself once on close=True; the action does not end it too.
    assert U.handle(session, {"action": "close"}, ui).close and not ui.closed


def test_the_window_page_carries_the_bridge(tmp_path):
    state, _ = project_state(tmp_path)
    page = U.page(U.start(state), theme="dark")
    assert "window.rftoolsUpdate" in page and "rftools" in page and '"ready"' in page


def test_reply_turns_a_message_into_the_regions_to_update(tmp_path):
    import json

    state, _ = project_state(tmp_path)
    session, ui = U.start(state), FakeUi()
    assert U.reply(session, '{"action": "ready"}', ui) == U.Reply(ready=True)
    typed = U.reply(session, json.dumps(
        {"action": "form", "name": "HighSpeed", "field": "current", "value": "2"}), ui)
    update, checks = typed.script.split(";rftoolsChecks(")
    assert update.startswith("rftoolsUpdate(") and update.endswith(")")
    assert list(json.loads(update[len("rftoolsUpdate("):-1])) == ["footer"]
    # The class ticks itself and its Z0 box unticks, set in place, not re-rendered.
    assert json.loads(checks[:-2]) == [["HighSpeed", "selected", True],
                                       ["HighSpeed", "single_ended", False]]
    again = U.reply(session, json.dumps(
        {"action": "form", "name": "HighSpeed", "field": "current", "value": "2.5"}), ui)
    assert "rftoolsChecks" not in again.script  # nothing changed: no boxes to set
    assert U.reply(session, "not json", ui) == U.Reply()
    assert U.reply(session, '["a list"]', ui) == U.Reply()
    assert U.reply(session, '{"action": "close"}', ui).close


# ── Release B review fixes ───────────────────────────────────────────────────


def test_a_plane_switch_changes_the_planes(tmp_path):
    state, _ = project_state(tmp_path)
    session, ui = U.start(state), FakeUi()
    assert "B.Cu" not in state.model.planes
    update = U.handle(session, {"action": "plane", "layer": "B.Cu", "plane": "1"}, ui)
    assert "B.Cu" in state.model.planes and {"main", "footer"} <= set(update.regions)
    U.handle(session, {"action": "plane", "layer": "B.Cu", "plane": "0"}, ui)
    assert "B.Cu" not in state.model.planes


def test_an_invalid_key_opens_the_key_panel(tmp_path):
    from tests.support import api_error

    state, _ = project_state(tmp_path)
    state.set_form("HighSpeed", selected=True)
    session, ui = U.Session(state, step="classes"), FakeUi()
    U.handle(session, {"action": "run"}, ui)
    state.services.client.errors = [api_error("auth") for _ in range(4)]
    U.handle(session, {"action": "run_confirmed"}, ui)
    assert session.panel == "key" and session.notice_error and session.notice
    assert "data-action=\"get_key\"" in U.render_regions(session)["panel"]

    U.handle(session, {"action": "close_panel"}, ui)
    state.services.client.usage_error = api_error("auth")
    U.handle(session, {"action": "check_allowance"}, ui)
    assert session.panel == "key" and session.notice_error


def test_changing_the_routed_layer_renders_its_also_on_again(tmp_path):
    state, _ = project_state(tmp_path)
    session, ui = U.Session(state, step="classes"), FakeUi()
    update = U.handle(session, {"action": "form", "name": "HighSpeed", "field": "layer",
                                "value": "B.Cu"}, ui)
    assert "main" in update.regions
    main = U.render_regions(session)["main"]
    row = main[main.index('data-name="HighSpeed"'):]
    assert 'data-field="extra_layers" value="F.Cu"' in row.split("</tr>")[0]


def test_a_failed_run_finishes_its_progress_and_says_so(tmp_path):
    state, _ = project_state(tmp_path)
    state.set_form("HighSpeed", selected=True)
    session, ui = U.Session(state, step="classes"), FakeUi()
    U.handle(session, {"action": "run"}, ui)

    def broken(*args, **kwargs):
        raise RuntimeError("connection lost")

    state.run = broken
    U.handle(session, {"action": "run_confirmed"}, ui)
    assert ui.finished and session.panel == "notice" and session.notice_error
    assert "connection lost" in session.notice


def test_run_now_twice_runs_once_and_an_empty_save_does_nothing(tmp_path):
    state, _ = project_state(tmp_path)
    state.set_form("HighSpeed", selected=True)
    session, ui = U.Session(state, step="classes"), FakeUi()
    U.handle(session, {"action": "run"}, ui)
    U.handle(session, {"action": "run_confirmed"}, ui)
    calls = list(state.services.client.calls)
    U.handle(session, {"action": "run_confirmed"}, ui)
    assert state.services.client.calls == calls
    U.handle(session, {"action": "key"}, ui)
    session.notice = "Saved key rfc_TESTkey0."
    U.handle(session, {"action": "save_key", "text": "  "}, ui)
    assert session.notice == "Saved key rfc_TESTkey0."


def test_the_native_windows_notes_are_in_the_page(tmp_path):
    state = DialogState(layer_model(four_layer()), [NetClassValues("HS", track_width_nm=200000)],
                        FakeServices(tmp_path))  # no project: the write is unavailable
    classes = U.render_regions(U.Session(state, step="classes"))["main"]
    assert "grounded coplanar waveguide" in classes
    assert "instead of as bare microstrip" in classes  # the solder-mask tooltip
    key = U.render_regions(U.Session(state, panel="key"))["panel"]
    assert f'title="{state.services.key_url}"' in key.replace("&amp;", "&")
    assert "Reading it is free." in key
    state.set_form("HS", selected=True)
    state.run()
    footer = U.render_regions(U.Session(state, step="results"))["footer"]
    mode, reason = state.write_mode()
    assert mode is None and reason and U.e(reason) in footer


def test_badges_warn_out_of_range_and_show_cached_beside_the_verdict():
    """An outside result wore the green "in range" style; a cached one kept only
    "cached" (review 2026-12-05)."""
    from types import SimpleNamespace as Row

    def badges(**kw):
        return U._badges(Row(**{"status": "ok", "range": "inside", "cached": False, **kw}))

    assert badges() == '<span class="badge pass">in range</span>'
    outside = badges(range="outside: traceWidth 0.05 mm below the minimum 0.1 mm", cached=True)
    assert outside == ('<span class="badge warn">out of range</span>'
                       '<span class="badge muted">cached</span>')
    assert badges(status="unreachable").startswith('<span class="badge warn">unreachable')


def test_the_header_counts_with_separators_and_names_the_key(tmp_path):
    state, _ = project_state(tmp_path)
    state.usage = dict(allowance=10000, remaining=9997, used=3, tier="API",
                       resetAt="2027-01-01T00:00:00+00:00")
    header = U.render_regions(U.start(state))["header"]
    assert "9,997 of 10,000" in header and header.count("<i") <= 5 + 1
    assert state.services.settings.key_id in header


# ── The board check step (openspec kicad-board-check) ────────────────────────

def _check_session(tmp_path, board_check=None):
    from tests.support import FakeClient
    from tests.test_checks import board_with_problems

    kicad = FakeKiCad(sample_classes(), version=FIXED_KICAD)
    project = FakeProject(kicad)
    classes = [NetClassValues.from_kipy(nc) for nc in project.get_net_classes()]
    board = board_with_problems()
    board.nets = {"Power": ["PWR"], "HighSpeed": ["RF1"], "Default": ["CLK"]}
    client = FakeClient(board_check=board_check) if board_check else FakeClient()
    services = FakeServices(tmp_path, project=project, board=board, client=client)
    state = DialogState(layer_model(four_layer()), classes, services)
    return U.start(state), state, board


def _fails(checks):
    from tests.test_checks import _failing_current

    return _failing_current(checks)


def test_the_check_step_is_second_and_the_layer_step_leads_to_it(tmp_path):
    session, state, _ = _check_session(tmp_path)
    assert U.STEPS[:2] == ("layers", "check")
    footer = U.render_regions(session)["footer"]
    assert 'data-step="check">Check board →' in footer


def test_opening_the_check_step_spends_nothing(tmp_path):
    session, state, _ = _check_session(tmp_path)
    U.handle(session, {"action": "step", "step": "check"}, FakeUi())
    html = every_region(session)
    assert "A board check uses 1 API call" in html
    assert "No check yet" in html
    assert [c for c in state.services.client.calls if c[0] == "board_check"] == []


def test_check_board_sends_one_request_and_lists_findings_worst_first(tmp_path):
    session, state, _ = _check_session(tmp_path, board_check=_fails)
    ui = FakeUi()
    U.handle(session, {"action": "step", "step": "check"}, ui)
    U.handle(session, {"action": "form", "name": "Power", "field": "current", "value": "2"}, ui)
    update = U.handle(session, {"action": "check_run"}, ui)
    assert "main" in update.regions and ui.finished
    assert len([c for c in state.services.client.calls if c[0] == "board_check"]) == 1
    main = U.render_regions(session)["main"]
    assert main.index("to fix") < main.index("Show on board")
    assert 'data-action="check_write"' in main and "Write to Power…" in main


def test_a_voltage_typed_on_the_check_step_is_kept_and_never_rerenders_main(tmp_path):
    session, state, _ = _check_session(tmp_path)
    update = U.handle(session, {"action": "form", "name": "Power", "field": "voltage",
                                "value": "5"}, FakeUi())
    assert "main" not in update.regions
    assert state.forms["Power"].voltage == "5"
    assert state.check_store.answers(state._project_key())["Power"]["voltage"] == "5"


def test_write_from_a_finding_opens_the_write_preview(tmp_path):
    session, state, _ = _check_session(tmp_path, board_check=_fails)
    ui = FakeUi()
    U.handle(session, {"action": "form", "name": "Power", "field": "current", "value": "2"}, ui)
    U.handle(session, {"action": "check_run"}, ui)
    finding = next(f for f in state.check_findings if f.kind == "current")
    U.handle(session, {"action": "check_write", "id": finding.id}, ui)
    assert session.panel == "write"
    assert [(c.netclass, c.field) for c in session.preview.changes] == [("Power", "track_width")]


def test_show_on_board_selects_and_says_so(tmp_path):
    session, state, board = _check_session(tmp_path, board_check=_fails)
    ui = FakeUi()
    U.handle(session, {"action": "step", "step": "check"}, ui)
    U.handle(session, {"action": "check_run"}, ui)
    finding = next(f for f in state.check_findings if f.kind == "crosstalk")
    U.handle(session, {"action": "check_show", "id": finding.id}, ui)
    assert board.selected
    assert "Selected 2 items" in U.render_regions(session)["main"]


# ── Simulations (openspec kicad-simulations, D4) ─────────────────────────────

def _sim_session(tmp_path, paid=False):
    from rftools_kicad import webui as U
    from tests.test_sim_logic import checked_state

    state, client, key = checked_state(tmp_path)
    if paid:
        state.usage = {"tier": "pro", "remaining": 90}
    session = U.start(state)
    session.step, session.panel = "check", None
    return session, state, client, key


def test_the_field_solver_asks_first_then_runs(tmp_path):
    session, state, client, key = _sim_session(tmp_path)
    main = U.render_regions(session)["main"]
    assert 'data-action="sim_ask"' in main and "Check with the field solver" in main
    U.handle(session, {"action": "sim_ask", "key": key}, FakeUi())
    assert session.panel == "confirm_sim" and "1 API call" in session.notice
    assert [c for c in client.calls if c[0] == "submit_job"] == []
    U.handle(session, {"action": "sim_run", "key": key}, FakeUi())
    assert len([c for c in client.calls if c[0] == "submit_job"]) == 1


def test_a_queued_free_run_shows_its_place_the_reason_and_go_pro(tmp_path):
    session, state, client, key = _sim_session(tmp_path)
    U.handle(session, {"action": "sim_run", "key": key}, FakeUi())
    html = U.run_panel(state, key, True)  # no place reported yet: nobody known ahead
    assert "Waiting to start…" in html and "Go Pro" not in html and "share" not in html
    state.sim_apply(state.sim_read(state.sim_poll_targets()))  # #3 of 5
    html = U.run_panel(state, key, True)
    assert "<b>#3</b> of 5 in the free queue" in html and "share rftools.io" in html
    assert "4-vCPU servers" in html and "pricing/?src=kicad_queue" in html and "Go Pro" in html


def test_a_free_run_at_place_one_is_about_to_start_without_an_offer(tmp_path):
    session, state, client, key = _sim_session(tmp_path)
    U.handle(session, {"action": "sim_run", "key": key}, FakeUi())
    state.sims[key].update(queuePosition=1, queueTotal=1, lane="free")
    html = U.run_panel(state, key, True)
    assert "Waiting to start…" in html and "Go Pro" not in html


def test_a_pro_run_whose_usage_was_not_read_follows_its_lane(tmp_path):
    session, state, client, key = _sim_session(tmp_path)
    state.usage = None  # the allowance read failed
    U.handle(session, {"action": "sim_run", "key": key}, FakeUi())
    state.sims[key].update(lane="paid", queuePosition=3, queueTotal=5)
    html = U.run_panel(state, key, True)
    assert "Starting the run…" in html and "queue" not in html and "Go Pro" not in html


def test_a_paid_run_shows_no_queue(tmp_path):
    session, state, client, key = _sim_session(tmp_path, paid=True)
    U.handle(session, {"action": "sim_run", "key": key}, FakeUi())
    html = U.run_panel(state, key, True)
    assert "Starting the run…" in html and "queue" not in html and "Go Pro" not in html


def test_go_pro_opens_pricing_and_the_run_keeps_waiting(tmp_path):
    session, state, client, key = _sim_session(tmp_path)
    ui = FakeUi()
    U.handle(session, {"action": "sim_run", "key": key}, ui)
    U.handle(session, {"action": "open", "href": "https://rftools.io/pricing/?src=kicad_queue"}, ui)
    assert ui.opened == ["https://rftools.io/pricing/?src=kicad_queue"]
    assert state.sim_poll_targets()


def test_a_tick_replaces_only_its_run_panel(tmp_path):
    session, state, client, key = _sim_session(tmp_path)
    U.handle(session, {"action": "sim_run", "key": key}, FakeUi())
    changed = state.sim_apply(state.sim_read(state.sim_poll_targets()))
    script = U.poll_script(session, changed)
    assert script.startswith("rftoolsPanels(") and "rftoolsUpdate" not in script


def test_a_finished_run_shows_the_solver_beside_the_formula_and_writes(tmp_path):
    session, state, client, key = _sim_session(tmp_path)
    U.handle(session, {"action": "sim_run", "key": key}, FakeUi())
    for _ in range(3):
        state.sim_apply(state.sim_read(state.sim_poll_targets()))
    main = U.render_regions(session)["main"]
    assert "Field solver: width for 50.0 Ω <b>0.318 mm</b> (class now 0.200 mm)" in main
    assert 'data-action="sim_write"' in main


def test_cancel_says_the_run_continues(tmp_path):
    session, state, client, key = _sim_session(tmp_path)
    U.handle(session, {"action": "sim_run", "key": key}, FakeUi())
    update = U.handle(session, {"action": "sim_cancel", "key": key}, FakeUi())
    assert update.panels == (key,)
    assert "next open the plugin" in U.run_panel(state, key, True)
    assert state.sim_poll_targets() == []


def test_power_delivery_answers_never_rerender_main(tmp_path):
    from tests.test_sim_logic import pdn_state

    state, client = pdn_state(tmp_path)
    session = U.start(state)
    session.step, session.panel = "check", None
    main = U.render_regions(session)["main"]
    assert "Power delivery" in main and "Simulate power delivery" in main and "U1" in main
    for field, value in (("load", "U1"), ("current", "2"), ("ripple", "5")):
        update = U.handle(session, {"action": "load", "name": "Power2A", "field": field,
                                    "value": value}, FakeUi())
        assert "main" not in update.regions
    assert state.load_answer("Power2A", "current") == "2"


def test_no_second_run_is_offered_while_one_waits(tmp_path):
    session, state, client, key = _sim_session(tmp_path)
    U.handle(session, {"action": "sim_run", "key": key}, FakeUi())
    assert 'data-action="sim_ask"' not in U.render_regions(session)["main"]
    U.handle(session, {"action": "sim_cancel", "key": key}, FakeUi())
    assert 'data-action="sim_ask"' in U.render_regions(session)["main"]


# ── Welcome calls and "See plans" (openspec free-allowance, D9) ──────────────

PLANS_BUTTON = ('<button type="button" class="btn" data-action="open" '
                'data-href="https://rftools.io/pricing/?src=kicad_quota">See plans</button>')


def _header(tmp_path, **usage):
    state, _ = project_state(tmp_path)
    state.usage = dict(tier="free", resetAt="2027-01-01T00:00:00Z", **usage)
    return U.render_regions(U.start(state))["header"]


def test_a_new_accounts_meter_counts_the_welcome_calls(tmp_path):
    from rftools_kicad.api import normalise_usage
    from tests.support import NEW_ACCOUNT_USAGE

    state, _ = project_state(tmp_path)
    state.usage = normalise_usage(NEW_ACCOUNT_USAGE)
    header = U.render_regions(U.start(state))["header"]
    assert "<strong>30 of 30</strong> left" in header
    assert "5 this month · 25 welcome calls" in header
    assert header.count('<i class="f">') == 5  # full


def test_the_meter_mid_bank_keeps_its_total(tmp_path):
    header = _header(tmp_path, allowance=5, used=5, remaining=20,
                     bank={"granted": 25, "used": 5, "remaining": 20, "spendable": True})
    assert "<strong>20 of 30</strong> left" in header
    assert "0 this month · 20 welcome calls" in header


def test_the_meter_without_a_bank_is_the_months(tmp_path):
    header = _header(tmp_path, allowance=5, used=2, remaining=3, bank=None)
    assert "<strong>3 of 5</strong> left" in header and "welcome" not in header
    spent = _header(tmp_path, allowance=5, used=5, remaining=0,
                    bank={"granted": 25, "used": 25, "remaining": 0, "spendable": True})
    assert "<strong>0 of 5</strong> left" in spent and "welcome" not in spent


def _refused_run(tmp_path, error):
    state, _ = project_state(tmp_path)
    state.services.client.errors = [error, error]
    state.set_form("HighSpeed", selected=True, impedance_target="50")
    state.run()
    return U.Session(state, step="results"), state


def test_a_spent_allowance_in_a_run_offers_see_plans(tmp_path):
    from tests.support import api_error

    session, state = _refused_run(tmp_path, api_error("quota"))
    main = U.render_regions(session)["main"]
    assert main.count(PLANS_BUTTON) == 1
    assert "They reset on 2026-10-01." in main  # the text keeps the reset date
    ui = FakeUi()
    U.handle(session, {"action": "open", "href": "https://rftools.io/pricing/?src=kicad_quota"},
             ui)
    assert ui.opened == ["https://rftools.io/pricing/?src=kicad_quota"]
    from rftools_kicad.report import render

    assert "See plans" not in render(state)  # the report has no controls


def test_other_refusals_offer_no_plans(tmp_path):
    from tests.support import api_error

    for name, error in (("auth", api_error("auth")),
                        ("rate", api_error("rate", retry_after=3600)),
                        ("offline", api_error("offline"))):
        (tmp_path / name).mkdir()
        session, state = _refused_run(tmp_path / name, error)
        assert state.refusals, name
        assert "See plans" not in U.render_regions(session)["main"], name


def test_a_spent_allowance_at_check_board_offers_see_plans(tmp_path):
    from tests.support import api_error

    session, state, _ = _check_session(tmp_path)
    ui = FakeUi()
    U.handle(session, {"action": "step", "step": "check"}, ui)
    U.handle(session, {"action": "form", "name": "Power", "field": "current", "value": "2"}, ui)
    state.services.client.errors = [api_error("quota", overage_url="https://rftools.io/o")]
    U.handle(session, {"action": "check_run"}, ui)
    main = U.render_regions(session)["main"]
    assert main.count(PLANS_BUTTON) == 1
    assert "reset on 2026-10-01" in main and "https://rftools.io/o" in main
    state.services.client.errors = [api_error("auth")]
    U.handle(session, {"action": "check_run"}, ui)
    assert "See plans" not in U.render_regions(session)["main"]
