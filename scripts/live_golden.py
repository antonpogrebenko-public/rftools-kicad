#!/usr/bin/env python3
"""The golden cases G1–G3b against the production API, through the plugin's client (task 5.3).

Run by .github/workflows/live-golden.yml weekly, before each release is
published, and on demand, with the ``RFTOOLS_API_KEY`` secret:

    RFTOOLS_API_KEY=rfc_... python scripts/live_golden.py

Each case starts from its stackup in golden/kicad-golden.json, goes through
the plugin's own stackup model and calculator mapping, and is sent through the
plugin's API layer over its own client (``rftools_kicad.client``, urllib and
certifi) — the path a user's run takes, with no result cache:

    G1  one solve: microstrip-impedance traceWidth for 50 Ω on the 0.001 mm grid
        must return the golden grid width, with the forward outputs at it
    G2  one forward call: asymmetric-stripline at the stated width
    G3  one forward call: trace-width-current for 2 A on G1's two-layer board,
        no plane credited: IPC-2152 Figure 5-1 and the rftools thermal model's
        board-specific width for a 1.6 mm board with no plane
    G3b one forward call: trace-width-current for 2 A on a four-layer 1.6 mm
        board, a ½ oz plane 0.2 mm under F.Cu: the board-specific width
        (trace-thermal-model), with the board's thickness, the plane's distance
        and its copper weight as the plugin's mapping sends them

    BC  one board check (``POST /v1/calculate/board-check``, openspec
        kicad-board-check) holding all four cases, as ``impedance`` checks at
        the golden width and ``current`` checks at the board-specific width:
        its figures must be the same golden values

    FS  one field-solver run (openspec kicad-simulations): G1's microstrip
        solved for 50 Ω, the width equal to golden/field-solver.json within the
        solver's uncertainty plus the 0.001 mm grid

That is **at most six metered calls per run**; reading the allowance first
(``GET /v1/usage``) is never metered. Every output is compared with the
golden value to a relative 1e-6, the parity check's tolerance. The exit code
is 1 on any difference, refusal or shortfall.

Without the key the check is skipped with a notice and exits 0, so a
repository without the secret stays green.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugins"))

from rftools_kicad.api import Api, make_client, read_figure  # noqa: E402
from rftools_kicad.mapping import input_spec, single_ended, trace_current  # noqa: E402
from rftools_kicad.settings import public_id  # noqa: E402
from rftools_kicad.solve import run_target, target_request  # noqa: E402
from rftools_kicad.stackup import layer_model  # noqa: E402

GOLDEN = ROOT / "golden" / "kicad-golden.json"
ENV_VAR = "RFTOOLS_API_KEY"
#: G1 one solve; G2, G3 and G3b one forward call each.
#: The four golden cases, one call each, one board check of all four (openspec
#: kicad-board-check 6.2), and one field-solver run (openspec kicad-simulations 6.2).
MAX_CALLS = 6
#: How long the field-solver run may take on any lane before the check fails, s.
FIELD_SOLVER_TIMEOUT_S = 180
REL_TOL = 1e-6


@dataclass
class CaseResult:
    id: str
    calculator: str
    call: str
    ok: bool = True
    lines: list = field(default_factory=list)  # (output, api value, golden value, verdict)
    problems: list = field(default_factory=list)

    def fail(self, message: str) -> None:
        self.ok = False
        self.problems.append(message)


def load_golden(path: Path = GOLDEN) -> dict:
    import json

    return json.loads(Path(path).read_text(encoding="utf-8"))


def request_for(case: dict):
    """The computation the plugin would send for *case*, built from its stackup."""
    model = layer_model(case["stackup"])
    if "planes" in case:
        model = model.with_planes(case["planes"])
    inputs = case["forwardInputs"]
    if case["calculator"] == "trace-width-current":
        return trace_current(model, case["layer"], inputs["current"])
    if "solve" in case:
        solve = case["solve"]
        start = input_spec(case["calculator"], solve["solveFor"])["default"]
        forward = single_ended(model, case["layer"], start)
        return target_request(forward, solve["target"]["value"], grid=solve["grid"])
    return single_ended(model, case["layer"], inputs["traceWidth"])


def run(client, golden: dict, *, key_id: str = "(key)") -> tuple:
    """``(case results, metered requests made)``."""
    api = Api(client, cache=None, key_id=key_id)
    results = []
    usage, refusal = api.usage()
    cases = golden["cases"]
    needed = min(MAX_CALLS, len(cases) + 2)
    if refusal is not None:
        result = CaseResult("usage", "", "usage")
        result.fail(f"the allowance could not be read: {refusal.message}")
        return [result], 0
    remaining = (usage or {}).get("remaining")
    if remaining is not None and remaining < needed:
        result = CaseResult("usage", "", "usage")
        result.fail(
            f"the key's account has {remaining} calls left this month and the check needs "
            f"{needed}; nothing was run"
        )
        return [result], 0

    for case in cases:
        computation = request_for(case)
        result = CaseResult(case["id"], case["calculator"], computation.kind)
        if computation.slug != case["calculator"]:
            result.fail(f"the plugin maps it to {computation.slug}")
            results.append(result)
            continue
        if "solve" in case:
            solved = run_target(api, computation)
            if solved.refusal is not None:
                result.fail(f"refused: {solved.refusal.message}")
                results.append(result)
                continue
            want = case["solve"]["value"]
            verdict = "ok" if solved.value == want and solved.reached else "DIFFERS"
            result.lines.append((f"{case['solve']['solveFor']} (grid)", solved.value, want,
                                 verdict))
            if verdict != "ok":
                result.fail(f"the solve returned {solved.value} (reached {solved.reached}), "
                            f"not the golden grid width {want}")
            sent = computation.with_input(case["solve"]["solveFor"], want).input_dict
            values = solved.values or {}
        else:
            sent = computation.input_dict
            figure = read_figure(api.run(computation))
            if figure.refusal is not None:
                result.fail(f"refused: {figure.refusal.message}")
                results.append(result)
                continue
            values = figure.values or {}
        if sent != case["forwardInputs"]:
            result.fail(f"the forward inputs {sent} are not the golden {case['forwardInputs']}")
        compare(result, values, case["outputs"])
        results.append(result)
    results.append(board_check_case(api, cases))
    results.append(field_solver_case(api, load_field_solver()))
    if api.requests > MAX_CALLS:
        extra = CaseResult("calls", "", "count")
        extra.fail(f"{api.requests} metered calls were made; the check may spend {MAX_CALLS}")
        results.append(extra)
    return results, api.requests


def board_checks(cases: list) -> list:
    """One board check holding every golden case: the impedance cases as ``impedance``
    checks at the golden width, the current cases as ``current`` checks at the
    board-specific width. Its figures must be the golden outputs."""
    checks = []
    for case in cases:
        inputs = dict(case["forwardInputs"])
        if case["calculator"] == "trace-width-current":
            checks.append({"id": case["id"], "kind": "current",
                           "inputs": {**inputs, "presentWidth": case["outputs"]["widthBoardMm"]}})
        else:
            target = (case["solve"]["target"]["value"] if "solve" in case
                      else case["outputs"]["impedance"])
            checks.append({"id": case["id"], "kind": "impedance", "inputs": {
                "slug": case["calculator"], "inputs": inputs, "solveFor": "traceWidth",
                "target": target}})
    return checks


def board_check_case(api: Api, cases: list) -> CaseResult:
    """``POST /v1/calculate/board-check`` on the golden cases: one call."""
    result = CaseResult("BC", "board-check", "board-check")
    answers, refusal = api.board_check(board_checks(cases))
    if refusal is not None:
        result.fail(f"refused: {refusal.message}")
        return result
    by_id = {a.get("id"): a for a in answers or ()}
    for case in cases:
        answer = by_id.get(case["id"]) or {}
        if case["calculator"] == "trace-width-current":
            key, got = "widthBoardMm", (answer.get("limit") or {}).get("value")
            want = case["outputs"]["widthBoardMm"]
        else:
            key, got = "impedance", (answer.get("figure") or {}).get("value")
            want = case["outputs"]["impedance"]
        label = f"{case['id']} {key}"
        if got is None:
            result.lines.append((label, None, want, "MISSING"))
            result.fail(f"{case['id']} has no figure ({answer.get('reason') or 'no answer'})")
            continue
        same = math.isclose(got, want, rel_tol=REL_TOL, abs_tol=0.0)
        result.lines.append((label, got, want, "ok" if same else "DIFFERS"))
        if not same:
            result.fail(f"{label} is {got!r}, golden {want!r}")
    return result


def load_field_solver() -> dict:
    path = Path(__file__).resolve().parent.parent / "golden" / "field-solver.json"
    return json.loads(path.read_text(encoding="utf-8"))["G1"]


def field_solver_case(api: Api, recorded: dict, *, sleep=None, clock=None) -> CaseResult:
    """G1's microstrip through the field solver on production: one submitted run,
    whose solved width must equal the recorded one within the solver's uncertainty
    plus the 0.001 mm grid (openspec kicad-simulations, D7)."""
    result = CaseResult("FS", "impedance_field_solver", "job")
    job, refusal = api.submit_job("impedance_field_solver", recorded["params"])
    if refusal is not None:
        result.fail(f"refused: {refusal.message}")
        return result
    sleep, clock = sleep or time.sleep, clock or time.monotonic
    started = clock()
    while True:
        record, refusal = api.get_job(str(job.get("jobId")))
        if refusal is not None:
            result.fail(f"reading the run was refused: {refusal.message}")
            return result
        if (record or {}).get("status") in ("completed", "failed"):
            break
        if clock() - started > FIELD_SOLVER_TIMEOUT_S:
            result.fail(f"the run did not finish within {FIELD_SOLVER_TIMEOUT_S} s")
            return result
        sleep(2.0)
    if record.get("status") == "failed":
        result.fail(f"the run failed: {record.get('errorMessage') or record.get('error')}")
        return result
    payload, refusal = api.fetch_result(record["resultUrl"])
    if refusal is not None:
        result.fail(f"the result could not be fetched: {refusal.message}")
        return result
    solve = (payload or {}).get("solveFor") or {}
    got = solve.get("value")
    want = recorded["solvedWidthMm"]
    if got is None or not solve.get("reachable", 1):
        result.lines.append(("solved width (mm)", None, want, "MISSING"))
        result.fail("the field solver returned no solved width")
        return result
    got_mm = float(got) * 1e3
    tolerance = want * float(recorded.get("uncertainty") or 0) + 0.001
    same = abs(got_mm - want) <= tolerance
    result.lines.append(("solved width (mm)", got_mm, want, "ok" if same else "DIFFERS"))
    if not same:
        result.fail(f"solved width {got_mm!r} mm, recorded {want!r} mm (tolerance {tolerance:.4g})")
    return result


def compare(result: CaseResult, values: dict, golden: dict) -> None:
    for key, want in golden.items():
        got = values.get(key)
        if got is None:
            result.lines.append((key, None, want, "MISSING"))
            result.fail(f"{key} is missing from the API's result")
            continue
        if isinstance(want, bool) or isinstance(got, bool):
            same = got == want
        else:
            same = math.isclose(got, want, rel_tol=REL_TOL, abs_tol=0.0)
        result.lines.append((key, got, want, "ok" if same else "DIFFERS"))
        if not same:
            relative = abs(got - want) / abs(want) if want else float("inf")
            result.fail(f"{key} is {got!r}, golden {want!r} (relative {relative:.3g})")


def report(results: list, requests: int) -> str:
    lines = ["| Case | Calculator | Output | API | Golden | |", "|---|---|---|---|---|---|"]
    for r in results:
        for key, got, want, verdict in r.lines:
            lines.append(f"| {r.id} | {r.calculator} | {key} | {got!r} | {want!r} | {verdict} |")
        for problem in r.problems:
            lines.append(f"| {r.id} | {r.calculator} | | | | **{problem}** |")
    passed = all(r.ok for r in results)
    lines.append("")
    lines.append(f"{'Passed' if passed else 'FAILED'}: {requests} metered call"
                 f"{'' if requests == 1 else 's'} (at most {MAX_CALLS}), relative tolerance "
                 f"{REL_TOL:g}.")
    return "\n".join(lines)


def main(argv: list | None = None, environ: dict | None = None, client_factory=None) -> int:
    environ = os.environ if environ is None else environ
    key = (environ.get(ENV_VAR) or "").strip()
    if not key:
        print(f"::notice title=Live golden check skipped::The {ENV_VAR} secret is not set, so "
              "G1–G3b were not run against the production API. Add the secret (a free key made "
              "through the key link with client=kicad-plugin) to run them.")
        return 0
    results, requests = run((client_factory or make_client)(key), load_golden(),
                            key_id=public_id(key))
    text = report(results, requests)
    print(text)
    summary = environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("## Live golden cases\n\n" + text + "\n")
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
