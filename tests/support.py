"""Fixtures shared by the tests: stackups, kicad-python messages, a fake API client."""
from __future__ import annotations

import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "golden" / "kicad-golden.json"

#: Keys used in the suite. None may appear in a log record beyond its first 12
#: characters (conftest.py checks every record of every test).
KEY = "rfc_TESTkey0" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"
OTHER_KEY = "rfc_OTHERkey" + "Zz9Yy8Xx7Ww6Vv5Uu4Tt3Ss2Rr1Qq0"
TEST_KEYS = (KEY, OTHER_KEY)


def golden() -> dict:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def golden_case(case_id: str) -> dict:
    return next(c for c in golden()["cases"] if c["id"] == case_id)


# ── Stackups (neutral dicts), top to bottom ──────────────────────────────────


def _mask(name, thickness=10000, er=3.3):
    return {"name": name, "type": "soldermask", "thicknessNm": thickness, "epsilonR": er}


def _cu(name, thickness=35000, role=None):
    layer = {"name": name, "type": "copper", "thicknessNm": thickness}
    if role is not None:
        layer["role"] = role
    return layer


def _diel(name, *plies):
    return {
        "name": name,
        "type": "dielectric",
        "sublayers": [
            {"material": m, "thicknessNm": t, "epsilonR": er, "lossTangent": 0.02}
            for m, t, er in plies
        ],
    }


def two_layer() -> dict:
    """KiCad 10's default board: 1.51 mm FR4 at εr 4.5, 35 µm copper, 10 µm mask."""
    return {
        "boardThicknessNm": 1600000,
        "layers": [
            _mask("F.Mask"),
            _cu("F.Cu"),
            _diel("dielectric 1", ("FR4", 1510000, 4.5)),
            _cu("B.Cu"),
            _mask("B.Mask"),
        ],
    }


def four_layer(roles: bool = True) -> dict:
    """Signal / GND / PWR / signal, 1.6 mm. With ``roles`` the planes are typed power."""
    plane = "power" if roles else None
    signal = "signal" if roles else None
    return {
        "boardThicknessNm": 1600000,
        "layers": [
            _mask("F.Mask"),
            _cu("F.Cu", role=signal),
            _diel("dielectric 1", ("7628 prepreg", 200000, 4.4)),
            _cu("In1.Cu", role=plane),
            _diel("dielectric 2", ("FR4 core", 1040000, 4.6)),
            _cu("In2.Cu", role=plane),
            _diel("dielectric 3", ("7628 prepreg", 200000, 4.4)),
            _cu("B.Cu", role=signal),
            _mask("B.Mask"),
        ],
    }


def six_layer() -> dict:
    """Signal / GND / signal / signal / PWR / signal (dual stripline), 1.6 mm.

    F.Cu sits on a two-ply prepreg (1080 + 2116) over In1.Cu; In2.Cu is a
    stripline between In1.Cu (a core above) and In4.Cu (a prepreg and a core
    below, with In3.Cu's copper between them).
    """
    return {
        "boardThicknessNm": 1600000,
        "layers": [
            _mask("F.Mask"),
            _cu("F.Cu", role="signal"),
            _diel("dielectric 1", ("1080 prepreg", 75000, 4.0), ("2116 prepreg", 115000, 4.2)),
            _cu("In1.Cu", 17500, role="power"),
            _diel("dielectric 2", ("FR4 core", 415000, 4.6)),
            _cu("In2.Cu", 17500, role="signal"),
            _diel("dielectric 3", ("7628 prepreg", 230000, 4.4)),
            _cu("In3.Cu", 17500, role="signal"),
            _diel("dielectric 4", ("FR4 core", 415000, 4.6)),
            _cu("In4.Cu", 17500, role="power"),
            _diel("dielectric 5", ("2116 prepreg", 115000, 4.2), ("1080 prepreg", 75000, 4.0)),
            _cu("B.Cu", role="signal"),
            _mask("B.Mask"),
        ],
    }


def missing_er() -> dict:
    """The four-layer board without roles, its core's εr not stated."""
    stackup = four_layer(roles=False)
    core = stackup["layers"][4]
    assert core["name"] == "dielectric 2"
    core["sublayers"][0]["epsilonR"] = None
    return stackup


def with_role(stackup: dict, name: str, role: str) -> dict:
    stackup = copy.deepcopy(stackup)
    for layer in stackup["layers"]:
        if layer.get("name") == name:
            layer["role"] = role
    return stackup


# ── kicad-python messages ────────────────────────────────────────────────────


def kipy_stackup(stackup: dict, *, with_soldermask_details: bool = True):
    """The ``board_pb2.BoardStackup`` KiCad 10.0.6 would send for a neutral stackup.

    Silkscreen and paste entries with no thickness are added at both ends, as
    KiCad reports them; copper layers carry no role (KiCad exposes none).
    """
    from kipy.proto.board import board_pb2
    from kipy.proto.board.board_types_pb2 import BoardLayer

    message = board_pb2.BoardStackup()

    def add(kind, layer_name=None, user_name=""):
        layer = message.layers.add()
        layer.type = kind
        layer.layer = BoardLayer.Value(layer_name) if layer_name else BoardLayer.BL_UNDEFINED
        layer.user_name = user_name
        return layer

    add(board_pb2.BSLT_SILKSCREEN, "BL_F_SilkS", "F.Silkscreen")
    add(board_pb2.BSLT_SOLDERPASTE, "BL_F_Paste", "F.Paste")
    for entry in stackup["layers"]:
        if entry["type"] == "soldermask":
            side = "F" if entry["name"].startswith("F") else "B"
            layer = add(board_pb2.BSLT_SOLDERMASK, f"BL_{side}_Mask", entry["name"])
            layer.thickness.value_nm = entry["thicknessNm"] or 0
            if with_soldermask_details:
                layer.soldermask.epsilon_r = entry["epsilonR"] or 0
                layer.soldermask.thickness.value_nm = entry["thicknessNm"] or 0
        elif entry["type"] == "copper":
            layer = add(
                board_pb2.BSLT_COPPER, "BL_" + entry["name"].replace(".", "_"), entry["name"]
            )
            layer.enabled = True
            layer.material_name = "copper"
            layer.thickness.value_nm = entry["thicknessNm"] or 0
        else:
            layer = add(board_pb2.BSLT_DIELECTRIC)
            layer.dielectric.type = board_pb2.BSDT_PREPREG
            total = 0
            for ply in entry["sublayers"]:
                p = layer.dielectric.layer.add()
                p.material_name = ply["material"]
                p.thickness.value_nm = ply["thicknessNm"] or 0
                p.epsilon_r = ply["epsilonR"] or 0
                p.loss_tangent = ply["lossTangent"]
                total += ply["thicknessNm"] or 0
            layer.thickness.value_nm = total
    add(board_pb2.BSLT_SOLDERPASTE, "BL_B_Paste", "B.Paste")
    add(board_pb2.BSLT_SILKSCREEN, "BL_B_SilkS", "B.Silkscreen")
    return message


def kipy_netclass(
    name: str,
    *,
    track: int | None = 200000,
    diff_width: int | None = None,
    diff_gap: int | None = None,
    clearance: int | None = 200000,
    via_diameter: int | None = 600000,
    via_drill: int | None = 300000,
):
    """A ``kipy.project_types.NetClass`` as KiCad 10.0 returns it (NCT_IMPLICIT)."""
    from kipy.project_types import NetClass
    from kipy.proto.common.types import project_settings_pb2

    message = project_settings_pb2.NetClass()
    message.name = name
    message.type = project_settings_pb2.NetClassType.NCT_IMPLICIT
    message.constituents.append(name)
    board = message.board
    if track is not None:
        board.track_width.value_nm = track
    if diff_width is not None:
        board.diff_pair_track_width.value_nm = diff_width
    if diff_gap is not None:
        board.diff_pair_gap.value_nm = diff_gap
    if clearance is not None:
        board.clearance.value_nm = clearance
    if via_diameter is not None:
        board.via_stack.copper_layers.add().size.x_nm = via_diameter
    if via_drill is not None:
        board.via_stack.drill.diameter.x_nm = via_drill
    return NetClass(message)


# ── A fake API client ────────────────────────────────────────────────────────

PROVENANCE = {
    "method": "calculator",
    "version": "api@0123456789ab",
    "formulaRef": "Hammerstad & Jensen (1980)",
    "assumptions": [],
    "validRange": {"status": "inside", "bounds": {}, "outside": []},
    "computedAt": "2026-09-25T12:00:00.000Z",
    "inputs": {},
    "seed": None,
    "elapsedSeconds": 0.001,
}

USAGE = {
    "tier": "free",
    "period": "2026-09",
    "resetAt": "2026-10-01T00:00:00Z",
    "allowance": 50,
    "used": 10,
    "remaining": 40,
}

#: ``GET /usage`` for a new free account with its welcome calls (openspec
#: free-allowance, D8): ``remaining`` counts the bank's calls too.
NEW_ACCOUNT_USAGE = {
    "tier": "free",
    "period": "2026-12",
    "resetAt": "2027-01-01T00:00:00Z",
    "allowance": 5,
    "used": 0,
    "remaining": 30,
    "bank": {"granted": 25, "used": 0, "remaining": 25, "spendable": True},
}


def calc_response(slug: str, inputs: dict, values: dict) -> dict:
    provenance = dict(PROVENANCE, inputs=dict(inputs))
    return {"slug": slug, "values": values, "warnings": [], "errors": [], "provenance": provenance}


def solve_response(
    slug, inputs, solve_for, output, target, value, unrounded=None, reached=True,
    achieved=None, grid=0.001,
) -> dict:
    forward_inputs = dict(inputs, **{solve_for: value})
    return {
        "slug": slug,
        "solveFor": solve_for,
        "target": {"output": output, "value": target},
        "grid": grid,
        "value": value,
        "unrounded": value if unrounded is None else unrounded,
        "reached": reached,
        "evaluations": 23,
        "warnings": [] if reached else ["The target was not reached."],
        "result": calc_response(
            slug, forward_inputs, {output: target if achieved is None else achieved}
        ),
    }


class FakeClient:
    """``client.Client`` without HTTP: records what it is asked, answers from
    callables, raises what it is told to.

    ``calls`` holds ``(method, body)`` with the body as the service would
    receive it (as ``client.Client`` builds it), so a test can assert exactly
    what would be sent.
    """

    def __init__(self, *, calculate=None, solve=None, usage=None, board_check=None,
                 job_script=None):
        self.calls: list = []
        self.job_script = dict(job_script or {})
        self.errors: list = []  # raised, in order, by the next metered calls
        self.usage_error = None
        self._calculate = calculate or self._default_calculate
        self._solve = solve or self._default_solve
        self._usage = dict(USAGE) if usage is None else usage
        self._board_check = board_check or self._default_board_check

    @property
    def metered(self) -> list:
        return [c for c in self.calls if c[0] != "usage"]

    def usage(self):
        self.calls.append(("usage", {}))
        if self.usage_error is not None:
            raise self.usage_error
        return self._usage

    def calculate(self, slug, inputs):
        self.calls.append(("calculate", {"slug": slug, "inputs": dict(inputs)}))
        if self.errors:
            raise self.errors.pop(0)
        return self._calculate(slug, inputs)

    def solve(self, slug, inputs, solve_for, target_output, target_value, grid=None, range=None):  # noqa: A002
        body = {
            "slug": slug,
            "inputs": dict(inputs),
            "solveFor": solve_for,
            "target": {"output": target_output, "value": target_value},
        }
        if grid is not None:
            body["grid"] = grid
        if range is not None:
            body["range"] = list(range)
        self.calls.append(("solve", body))
        if self.errors:
            raise self.errors.pop(0)
        return self._solve(slug, inputs, solve_for, target_output, target_value, grid, range)

    # ── Simulations (openspec kicad-simulations) ─────────────────────────────
    # ``job_script[job_type]`` lists the states successive reads of a run return;
    # the last one repeats. A state ``{"status": "completed", "result": {...}}``
    # makes its result fetchable from the run's ``resultUrl``.

    job_script: dict = {}

    def estimate_job(self, job_type, params):
        self.calls.append(("estimate_job", {"jobType": job_type, "params": dict(params)}))
        return {"turnaroundSeconds": {"estimate": 3.4, "low": 2.4, "high": 10.9},
                "wallSeconds": {"estimate": 3.3}, "credits": None, "lane": "free"}

    def submit_job(self, job_type, params):
        self.calls.append(("submit_job", {"jobType": job_type, "params": dict(params),
                                          "inputFileKeys": []}))
        if self.errors:
            raise self.errors.pop(0)
        job_id = f"job{sum(1 for c in self.calls if c[0] == 'submit_job')}"
        states = list(self.job_script.get(job_type) or [{"status": "completed", "result": {}}])
        self._jobs = getattr(self, "_jobs", {})
        self._jobs[job_id] = {"type": job_type, "states": states}
        return {"jobId": job_id, "status": "queued", "tier": "free"}

    def get_job(self, job_id):
        self.calls.append(("get_job", {"jobId": job_id}))
        job = getattr(self, "_jobs", {}).get(job_id)
        if job is None:
            from rftools_kicad.client import NotFound

            raise NotFound("rftools.io answered HTTP 404: not found", status_code=404)
        state = job["states"].pop(0) if len(job["states"]) > 1 else job["states"][0]
        out = {"jobId": job_id, "jobType": job["type"], **{k: v for k, v in state.items()
                                                          if k != "result"}}
        if state.get("status") == "completed":
            out["resultUrl"] = f"https://results.test/{job_id}.json"
            job["result"] = state.get("result", {})
        return out

    def fetch_result(self, url):
        self.calls.append(("fetch_result", {"url": url}))
        job_id = url.rsplit("/", 1)[-1].removesuffix(".json")
        return getattr(self, "_jobs", {})[job_id].get("result", {})

    def board_check(self, checks):
        self.calls.append(("board_check", {"checks": [dict(c) for c in checks]}))
        if self.errors:
            raise self.errors.pop(0)
        return self._board_check(checks), None

    @staticmethod
    def _default_board_check(checks):
        """Every check passes, with a figure, a limit and no fix."""
        return [{"id": c["id"], "kind": c["kind"], "verdict": "pass",
                 "figure": {"value": 1.0, "unit": "", "label": ""},
                 "limit": {"value": 2.0, "unit": "", "label": ""},
                 "margin": 0.5, "fix": None, "reason": None, "notes": [], "results": []}
                for c in checks]

    @staticmethod
    def _default_calculate(slug, inputs):
        from rftools_kicad.mapping import PRIMARY_OUTPUT

        return calc_response(slug, inputs, {PRIMARY_OUTPUT[slug]: 50.0})

    @staticmethod
    def _default_solve(slug, inputs, solve_for, output, target, grid, range_):
        return solve_response(slug, inputs, solve_for, output, target, value=0.321, grid=grid)


# ── rftools.io on 127.0.0.1 ──────────────────────────────────────────────────


class Received:
    """One request as the fake service received it."""

    def __init__(self, method: str, path: str, headers: dict, body: bytes):
        self.method = method
        self.path = path
        self.headers = headers  # lower-case names
        self.body = body

    @property
    def json(self):
        return json.loads(self.body.decode("utf-8")) if self.body else None


class FakeService:
    """An HTTP server on 127.0.0.1 standing in for rftools.io, for the real client.

    Answers come from :meth:`answer` in order, then from ``handler(received)``
    when set; each is ``(status, body, headers)`` with *body* a dict or list
    (sent as JSON), or bytes/str (sent as they are, as an HTML page).
    ``requests`` records everything received; ``delay`` holds each answer back.
    """

    def __init__(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        service = self
        self.requests: list = []
        self.answers: list = []
        self.handler = None
        self.delay = 0.0

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _serve(self):
                import time

                length = int(self.headers.get("Content-Length") or 0)
                received = Received(
                    self.command, self.path,
                    {k.lower(): v for k, v in self.headers.items()},
                    self.rfile.read(length) if length else b"",
                )
                service.requests.append(received)
                if service.answers:
                    status, body, headers = service.answers.pop(0)
                elif service.handler is not None:
                    status, body, headers = service.handler(received)
                else:
                    status, body, headers = 500, {"detail": "no answer queued"}, {}
                if service.delay:
                    time.sleep(service.delay)
                if isinstance(body, (dict, list)):
                    payload, kind = json.dumps(body).encode("utf-8"), "application/json"
                else:
                    payload = body.encode("utf-8") if isinstance(body, str) else (body or b"")
                    kind = "text/html; charset=utf-8"
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(payload)))
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = _serve

            def log_message(self, *args):  # quiet
                pass

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):  # a client that gave up
                pass

        self._server = Server(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/api/py/v1"

    def answer(self, status: int, body=None, headers=None) -> None:
        self.answers.append((status, body, headers or {}))

    def client(self, key: str = KEY, **kwargs):
        from rftools_kicad.client import Client

        kwargs.setdefault("max_retries", 0)
        return Client(key, base_url=self.base_url, **kwargs)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


# ── The client's errors, as it builds them from an answer ─────────────────────

#: The 402 body production sends (backend/src/services/metering.py refusal_body).
QUOTA_BODY = {
    "detail": "This account's 5 API calls for September are used. They reset on 2026-10-01.",
    "errorKind": "rate_limited",
    "reason": "allowance",
    "limit": 5,
    "used": 5,
    "upgradeUrl": "https://rftools.io/pricing",
    "overageUrl": None,
    "resetAt": "2026-10-01T00:00:00Z",
}


def answer_error(status: int, body=None, headers=None):
    """What ``client.Client`` raises for an HTTP answer (*body*: a dict, bytes or None)."""
    from rftools_kicad import client

    raw = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    return client.error_for_response(status, headers or {}, raw)


def api_error(kind: str, **fields):
    """The error ``client.Client`` raises for *kind*, built from the answer that causes it."""
    import urllib.error

    from rftools_kicad import client

    if kind == "quota":
        body = dict(QUOTA_BODY, resetAt=fields.get("reset_at", QUOTA_BODY["resetAt"]),
                    upgradeUrl=fields.get("upgrade_url", QUOTA_BODY["upgradeUrl"]),
                    overageUrl=fields.get("overage_url"))
        if fields.get("bank"):  # the welcome calls (openspec free-allowance, D8)
            body["bank"] = dict(fields["bank"])
            body["detail"] = ("This account's 5 API calls for September and its "
                              f"{fields['bank']['granted']} welcome calls are used. "
                              "The monthly calls reset on 2026-10-01.")
        return answer_error(402, body, {"Retry-After": str(fields.get("retry_after", 3600))})
    if kind == "auth":
        body = {"detail": "This API key is not valid. It may have been revoked.",
                "errorKind": "invalid_request"}
        if fields.get("key_url"):
            body["keyUrl"] = fields["key_url"]
        return answer_error(fields.get("status", 401), body)
    if kind == "rate":
        body = {"detail": "Too many requests.", "errorKind": "rate_limited", "limit": 30,
                "windowSeconds": 60}
        return answer_error(429, body, {"Retry-After": str(fields.get("retry_after", 2))})
    if kind == "offline":
        return client.transport_error(urllib.error.URLError(ConnectionRefusedError(61, "refused")))
    if kind == "server":
        return answer_error(503, {"detail": "Could not check the API key. Nothing was charged; "
                                            "try again shortly.", "errorKind": "transient"})
    if kind == "invalid":
        return answer_error(400, {"detail": "Input 'traceWidth' is not a finite number.",
                                  "errorKind": "invalid_request", "inputs": ["traceWidth"]})
    if kind == "not_found":
        return answer_error(404, {"detail": "Calculator 'nope' not found",
                                  "errorKind": "invalid_request"})
    raise ValueError(kind)


# ── A fake KiCad project for net-class writes ────────────────────────────────


def netclass_proto(name: str, **kwargs):
    """The ``project_settings_pb2.NetClass`` KiCad 10.0 reports (NCT_IMPLICIT)."""
    return kipy_netclass(name, **kwargs).proto


#: KiCad 10.0.6, whose API corrupts a net class it is sent (spike, 2026-09-25).
BROKEN_KICAD = (10, 0, 6)
#: The first release after it, which the tests take to carry commit d622c37a.
FIXED_KICAD = (10, 0, 7)

#: Nets per class in the fakes (the spike's 100ohm class had 26).
NETS_PER_CLASS = 26


class FakeKiCad:
    """KiCad for the net-class writer: its version, and ``SetNetClasses`` as it answers it.

    It is both the ``KiCad`` object (``get_version()``) and the project's
    command channel (``send()``). ``version`` picks the behaviour, from
    KiCad's source (``NETCLASS::Serialize``/``Deserialize`` and
    ``handleSetNetClasses``, before and after commit d622c37a):

    * 10.0.6 and earlier: a class reads back NCT_IMPLICIT while it has
      constituents and NCT_EXPLICIT without. An implicit class sent is dropped
      and the command still answers success; an explicit one is taken whole
      and left with **no** constituents, so its nets are lost (spike).
    * later: a class with at most one constituent reads back NCT_EXPLICIT. An
      implicit class sent is refused (AS_BAD_REQUEST) after the classes before
      it were taken; an explicit one is taken whole and keeps itself as its one
      constituent.

    ``MMM_MERGE`` replaces a named class whole. ``nets`` is ``{class: number
    of nets}`` for :class:`FakeBoard` (default :data:`NETS_PER_CLASS` each).
    ``ignore`` drops every class (a KiCad that answers success and applies
    nothing); ``refuse`` is raised instead of answering; ``version=None``
    makes ``get_version()`` fail.
    """

    def __init__(self, classes, *, version=FIXED_KICAD, nets=None, ignore=False, refuse=None,
                 on_send=None):
        from kipy.proto.common.types import project_settings_pb2

        self.version = version
        self.classes = {}
        for proto in classes:
            copy = project_settings_pb2.NetClass()
            copy.CopyFrom(proto)
            copy.type = self._reported_type(copy)
            self.classes[copy.name] = copy
        self.nets = dict(nets) if nets is not None else {n: NETS_PER_CLASS for n in self.classes}
        self.sent = []  # every command received, as sent
        self.ignore = ignore
        self.refuse = refuse
        self.on_send = on_send

    @property
    def broken(self) -> bool:
        return self.version is not None and tuple(self.version) <= BROKEN_KICAD

    def get_version(self):
        from kipy.errors import ApiError
        from kipy.kicad import KiCadVersion

        if self.version is None:
            raise ApiError("GetVersion is not answered")
        major, minor, patch = self.version
        return KiCadVersion(major, minor, patch, f"{major}.{minor}.{patch}")

    def _reported_type(self, proto):
        from kipy.proto.common.types import project_settings_pb2

        types = project_settings_pb2.NetClassType
        if self.broken:
            return types.NCT_IMPLICIT if proto.constituents else types.NCT_EXPLICIT
        return types.NCT_EXPLICIT if len(proto.constituents) <= 1 else types.NCT_IMPLICIT

    def send(self, command, response_type):
        from kipy.errors import ApiError
        from kipy.proto.common.commands import project_commands_pb2
        from kipy.proto.common.types import MapMergeMode, project_settings_pb2

        copy = type(command)()
        copy.CopyFrom(command)
        self.sent.append(copy)
        if self.on_send is not None:
            self.on_send(copy)
        if self.refuse is not None:
            raise self.refuse
        assert isinstance(command, project_commands_pb2.SetNetClasses)
        assert command.merge_mode == MapMergeMode.MMM_MERGE
        for sent in command.net_classes:
            if self.ignore:
                continue
            if sent.type == project_settings_pb2.NetClassType.NCT_IMPLICIT:
                if self.broken:
                    continue  # dropped, and the command answers success
                raise ApiError(f"could not unpack netclass '{sent.name}'")
            stored = project_settings_pb2.NetClass()
            stored.CopyFrom(sent)
            del stored.constituents[:]
            if not self.broken:
                stored.constituents.append(sent.name)
            stored.type = self._reported_type(stored)
            self.classes[sent.name] = stored
        return response_type()

    def serialized(self) -> dict:
        return {n: p.SerializeToString(deterministic=True) for n, p in self.classes.items()}


class FakeBoard:
    """kicad-python's ``Board.get_nets(netclass_filter=...)`` over a :class:`FakeKiCad`.

    As KiCad's ``GetNets`` does, a net is in a class when its class lists that
    class among its constituents: a class left with none holds no nets.
    ``refuse`` is raised instead of answering.
    """

    def __init__(self, kicad: FakeKiCad, refuse=None):
        self.kicad = kicad
        self.refuse = refuse
        self.calls = []

    def get_nets(self, netclass_filter=None):
        self.calls.append(netclass_filter)
        if self.refuse is not None:
            raise self.refuse
        proto = self.kicad.classes.get(netclass_filter)
        if proto is None or netclass_filter not in proto.constituents:
            return []
        return [object() for _ in range(self.kicad.nets.get(netclass_filter, 0))]


class FakeProject:
    """``kipy.project.Project`` over a :class:`FakeKiCad` (kicad-python 0.8: no set_net_classes)."""

    def __init__(self, kicad: FakeKiCad, path: str = "/work/rf-board", name: str = "rf-board"):
        self._kicad = kicad
        self.path = path
        self.name = name

    def get_net_classes(self):
        from kipy.project_types import NetClass
        from kipy.proto.common.types import project_settings_pb2

        out = []
        for proto in self._kicad.classes.values():
            copy = project_settings_pb2.NetClass()
            copy.CopyFrom(proto)
            out.append(NetClass(copy))
        return out


class FakeProject09(FakeProject):
    """kicad-python 0.9's ``Project.set_net_classes`` over the same channel."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.set_calls = []

    def set_net_classes(self, net_classes, merge_mode=None):
        from google.protobuf.empty_pb2 import Empty
        from kipy.proto.common.commands import project_commands_pb2

        self.set_calls.append((list(net_classes), merge_mode))
        command = project_commands_pb2.SetNetClasses()
        command.merge_mode = merge_mode
        command.net_classes.extend([nc.proto for nc in net_classes])
        self._kicad.send(command, Empty)


def sample_classes():
    """Four classes as a real project reports them, with fields the plugin must not touch."""
    default = netclass_proto(
        "Default", track=150000, diff_width=178000, diff_gap=250000, clearance=130000,
        via_diameter=450000, via_drill=300000,
    )
    default.priority = 2147483647
    default.board.diff_pair_via_gap.value_nm = 250000
    default.schematic.wire_width.value_nm = 1524
    default.schematic.bus_width.value_nm = 3048
    high = netclass_proto(
        "HighSpeed", track=200000, diff_width=130000, diff_gap=250000, clearance=200000,
    )
    high.priority = 0
    high.board.color.r = 1.0
    high.board.color.b = 1.0
    high.board.color.a = 1.0
    high.schematic.wire_width.value_nm = 1524
    usb = netclass_proto(
        "USB", track=147000, diff_width=140000, diff_gap=154000, clearance=200000,
    )
    usb.priority = 1
    power = netclass_proto("Power", track=500000, clearance=250000)
    power.priority = 2
    return [default, high, usb, power]


# ── The services main.py hands the presentation layer ────────────────────────


class FakeServices:
    """``main.Services`` over a :class:`FakeClient`, with every file under *tmp_path*."""

    def __init__(self, tmp_path, *, client=None, key=KEY, project=None, grid=0.001,
                 options=None, kicad=None, board=None):
        from rftools_kicad.cache import ResultCache
        from rftools_kicad.mapping import Options
        from rftools_kicad.settings import KEY_URL, SOURCE_SETTINGS, Settings

        self.version = "0.1.0"
        self.settings = Settings(
            api_key=key, key_source=SOURCE_SETTINGS if key else None, options={},
            path=tmp_path / "config" / "rftools-kicad" / "settings.json",
        )
        self.options = options or Options()
        self.grid = grid
        self.cache = ResultCache(tmp_path / "cache" / "results.json")
        self.key_url = KEY_URL
        self.history_path = tmp_path / "config" / "rftools-kicad" / "history.json"
        self.checks_path = tmp_path / "config" / "rftools-kicad" / "checks.json"
        self.client = client or FakeClient()
        self.project = project
        # A FakeProject's FakeKiCad is also the KiCad object and backs the board.
        channel = getattr(project, "_kicad", None)
        self.kicad = kicad if kicad is not None else channel
        if board is None and isinstance(channel, FakeKiCad):
            board = FakeBoard(channel)
        self.board = board

    @property
    def has_key(self):
        return bool(self.settings.api_key)

    def api(self):
        from rftools_kicad.api import Api

        if not self.settings.api_key:
            raise RuntimeError("No API key is set. Get a free key at " + self.key_url)
        return Api(self.client, self.cache, key_id=self.settings.key_id, sleep=lambda s: None)

    def save_key(self, key):
        from rftools_kicad.settings import load_settings, save_key

        usage = save_key(key, lambda k: self.client, path=self.settings.path)
        self.settings = load_settings(self.settings.path, environ={})
        return usage

    def forget_key(self):
        from rftools_kicad.settings import forget_key, load_settings

        forget_key(self.settings.path)
        self.settings = load_settings(self.settings.path, environ={})
