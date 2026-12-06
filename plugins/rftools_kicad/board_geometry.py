"""What the board check reads from the board's tracks and vias (openspec
kicad-board-check, design D4).

Pure functions over plain tuples, so the tests need no KiCad;
:func:`read_board` is the adapter from kicad-python 0.8 objects. All lengths
are nanometres, as KiCad gives them.

- :func:`narrowest_widths`: per class, the narrowest routed track longer than
  1 mm, which the current check judges.
- :func:`parallel_runs`: per pair of classes (a class with itself included),
  on outer layers only, the closest parallel run between tracks of different
  nets, a diff pair's own halves excepted.
- :func:`via_stubs`: per class, the via with the longest stub, from the
  stackup's real thicknesses.
- :func:`power_nets`: per net, the total routed length and the effective width
  that gives the series resistance of its tracks; nets with a zone are pours.

Names (nets, classes) and KIIDs stay here and in the check's local map: only
numbers reach the request.
"""
from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

NM_PER_MM = 1_000_000

#: Tracks shorter than this are pads' necks and stubs, not routing (D4).
MIN_TRACK_NM = 1 * NM_PER_MM
#: Two segments are parallel under this angle, degrees.
MAX_ANGLE_DEG = 5.0
#: A parallel run counts from this much side-by-side length.
MIN_OVERLAP_NM = 1 * NM_PER_MM
#: Coupling is negligible for the model beyond this many dielectric heights.
MAX_SPACING_HEIGHTS = 3.0
#: Segment pairs within this share of a net pair's closest spacing add to its run.
RUN_SPACING_SLACK = 0.10
#: Vias whose stub is within this of the longest are shown with it.
STUB_GROUP_NM = 50_000
#: The crosstalk scan stops after this long (D4).
SCAN_BUDGET_S = 5.0


@dataclass(frozen=True)
class Seg:
    net: str
    layer: str  # the stackup's copper name
    x1: float
    y1: float
    x2: float
    y2: float
    width: float
    item: Any = None  # the KiCad item, for Show on board

    @property
    def length(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)


@dataclass(frozen=True)
class Via:
    net: str
    x: float
    y: float
    diameter: float
    start: str  # copper names of the via's span
    end: str
    item: Any = None


@dataclass(frozen=True)
class Board:
    segments: tuple = ()
    vias: tuple = ()
    zone_nets: frozenset = frozenset()
    #: net -> class
    net_class: Mapping = field(default_factory=dict)


@dataclass(frozen=True)
class Run:
    """The closest parallel run between two classes on one outer layer."""

    classes: tuple  # (class a, class b), sorted
    nets: tuple
    layer: str
    spacing_nm: float
    length_nm: float
    width_nm: float
    items: tuple = ()


@dataclass(frozen=True)
class Stub:
    netclass: str
    stub_nm: float
    items: tuple = ()


@dataclass(frozen=True)
class PowerNet:
    net: str
    netclass: str
    length_nm: float
    effective_width_nm: float
    layer: str  # the layer most of its length is on
    pour: bool
    items: tuple = ()


# ── Diff pairs ───────────────────────────────────────────────────────────────

_PAIR = re.compile(r"^(.*?)(_?)(P|N|\+|-)$")


def pair_stem(net: str) -> tuple | None:
    """``(stem, polarity)`` by KiCad's own diff-pair rule, or None."""
    match = _PAIR.match(net)
    if not match or not match.group(1):
        return None
    polarity = match.group(3)
    return match.group(1) + match.group(2), "P" if polarity in ("P", "+") else "N"


def is_pair(a: str, b: str) -> bool:
    """Whether nets *a* and *b* are the two halves of one diff pair."""
    pa, pb = pair_stem(a), pair_stem(b)
    return bool(pa and pb and pa[0] == pb[0] and pa[1] != pb[1])


# ── Narrowest width ──────────────────────────────────────────────────────────

def narrowest_widths(board: Board) -> dict:
    """``{class: (width nm, items of that width)}`` for classes with routed tracks."""
    out: dict = {}
    for seg in board.segments:
        cls = board.net_class.get(seg.net)
        if cls is None or seg.length < MIN_TRACK_NM:
            continue
        width, items = out.get(cls, (math.inf, ()))
        if seg.width < width - 1:
            out[cls] = (seg.width, (seg.item,))
        elif abs(seg.width - width) <= 1:
            out[cls] = (width, items + (seg.item,))
    return out


# ── Parallel runs ────────────────────────────────────────────────────────────

def _pair_geometry(a: Seg, b: Seg) -> tuple | None:
    """``(edge spacing, overlap length)`` for two near-parallel segments, or None."""
    ax, ay = a.x2 - a.x1, a.y2 - a.y1
    bx, by = b.x2 - b.x1, b.y2 - b.y1
    la, lb = math.hypot(ax, ay), math.hypot(bx, by)
    if la == 0 or lb == 0:
        return None
    cos = abs(ax * bx + ay * by) / (la * lb)
    if cos < math.cos(math.radians(MAX_ANGLE_DEG)):
        return None
    ux, uy = ax / la, ay / la
    # b's ends projected on a's line.
    t1 = (b.x1 - a.x1) * ux + (b.y1 - a.y1) * uy
    t2 = (b.x2 - a.x1) * ux + (b.y2 - a.y1) * uy
    lo, hi = max(0.0, min(t1, t2)), min(la, max(t1, t2))
    overlap = hi - lo
    if overlap < MIN_OVERLAP_NM:
        return None
    # Centre-line distance at the overlap's middle.
    mid = (lo + hi) / 2
    px, py = a.x1 + ux * mid, a.y1 + uy * mid
    t_mid = ((px - b.x1) * bx + (py - b.y1) * by) / (lb * lb)
    qx, qy = b.x1 + bx * t_mid, b.y1 + by * t_mid
    centre = math.hypot(px - qx, py - qy)
    edge = centre - (a.width + b.width) / 2
    if edge <= 0:
        return None  # touching or overlapping: same copper, or DRC's business
    return edge, overlap


def parallel_runs(
    board: Board,
    heights: Mapping,  # outer copper layer -> dielectric height to its plane, nm
    *,
    budget_s: float = SCAN_BUDGET_S,
    clock: Callable[[], float] = time.monotonic,
) -> tuple:
    """``(runs, finished)``: the closest run per class pair per layer, and whether the
    scan finished inside its budget (D4)."""
    started = clock()
    by_layer: dict = {}
    for seg in board.segments:
        if seg.layer in heights and seg.net in board.net_class and seg.length > 0:
            by_layer.setdefault(seg.layer, []).append(seg)
    # net pair -> [(spacing, overlap, a, b)]
    found: dict = {}
    for layer, segs in by_layer.items():
        reach = MAX_SPACING_HEIGHTS * heights[layer]
        cell = max(reach + max(s.width for s in segs), 1.0)
        grid: dict = {}
        for index, seg in enumerate(segs):
            x0, x1 = sorted((seg.x1, seg.x2))
            y0, y1 = sorted((seg.y1, seg.y2))
            for gx in range(int(x0 // cell), int(x1 // cell) + 1):
                for gy in range(int(y0 // cell), int(y1 // cell) + 1):
                    grid.setdefault((gx, gy), []).append(index)
        seen: set = set()
        for (gx, gy), members in grid.items():
            if clock() - started > budget_s:
                return _closest(found), False
            near = []
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    near.extend(grid.get((gx + dx, gy + dy), ()))
            for i in members:
                a = segs[i]
                for j in near:
                    if j <= i or (i, j) in seen:
                        continue
                    seen.add((i, j))
                    b = segs[j]
                    if a.net == b.net or is_pair(a.net, b.net):
                        continue
                    geometry = _pair_geometry(a, b)
                    if geometry is None or geometry[0] > reach:
                        continue
                    key = (layer,) + tuple(sorted((a.net, b.net)))
                    found.setdefault(key, []).append((geometry[0], geometry[1], a, b))
    return _closest(found), True


def _closest(found: Mapping) -> dict:
    """Per (class pair, layer), the net pair with the smallest spacing and its run."""
    net_runs = []
    for (layer, net_a, net_b), pairs in found.items():
        spacing = min(p[0] for p in pairs)
        within = [p for p in pairs if p[0] <= spacing * (1 + RUN_SPACING_SLACK)]
        length = sum(p[1] for p in within)
        width = min(min(p[2].width, p[3].width) for p in within)
        items = tuple({id(x): x for p in within for x in (p[2].item, p[3].item)}.values())
        net_runs.append((layer, net_a, net_b, spacing, length, width, items))
    return net_runs


def runs_by_class(net_runs: Iterable, net_class: Mapping) -> dict:
    """``{(class a, class b): Run}``, the closest over every layer and net pair."""
    out: dict = {}
    for layer, net_a, net_b, spacing, length, width, items in net_runs:
        classes = tuple(sorted((net_class[net_a], net_class[net_b])))
        best = out.get(classes)
        if best is None or (spacing, -length) < (best.spacing_nm, -best.length_nm):
            out[classes] = Run(classes, (net_a, net_b), layer, spacing, length, width, items)
    return out


# ── Via stubs ────────────────────────────────────────────────────────────────

def copper_z(stackup: Mapping) -> dict:
    """``{copper name: (top z, thickness)}`` from the neutral stackup dict, nm from the top."""
    z = 0.0
    out: dict = {}
    for layer in stackup.get("layers") or ():
        kind = layer.get("type")
        if kind == "copper":
            thickness = float(layer.get("thicknessNm") or 0)
            out[str(layer["name"])] = (z, thickness)
            z += thickness
        elif kind == "dielectric":
            z += sum(float(s.get("thicknessNm") or 0) for s in layer.get("sublayers") or ())
        # soldermask lies outside the copper span: not counted
    return out


def via_stubs(board: Board, z: Mapping) -> dict:
    """``{class: Stub}``: per class, the longest stub of a via its tracks leave."""
    ends: dict = {}
    for seg in board.segments:
        ends.setdefault(seg.net, []).append(seg)
    stubs: dict = {}
    for via in board.vias:
        cls = board.net_class.get(via.net)
        if cls is None or via.start not in z or via.end not in z:
            continue
        radius = via.diameter / 2
        layers = {
            seg.layer
            for seg in ends.get(via.net, ())
            if seg.layer in z and any(
                math.hypot(x - via.x, y - via.y) <= radius + seg.width / 2
                for x, y in ((seg.x1, seg.y1), (seg.x2, seg.y2))
            )
        }
        if not layers:
            continue
        top_z = z[via.start][0]
        bottom_z = z[via.end][0] + z[via.end][1]
        if top_z > bottom_z:
            top_z, bottom_z = z[via.end][0], z[via.start][0] + z[via.start][1]
        upper = min(z[name][0] for name in layers)
        lower = max(z[name][0] + z[name][1] for name in layers)
        stub = max(upper - top_z, bottom_z - lower, 0.0)
        stubs.setdefault(cls, []).append((stub, via.item))
    out: dict = {}
    for cls, found in stubs.items():
        longest = max(s for s, _ in found)
        items = tuple(item for s, item in found if longest - s <= STUB_GROUP_NM)
        out[cls] = Stub(cls, longest, items)
    return out


# ── Power nets ───────────────────────────────────────────────────────────────

def power_nets(board: Board, classes: Iterable, thickness: Mapping) -> dict:
    """``{net: PowerNet}`` for the nets of *classes*; *thickness* is copper per layer, nm.

    The effective width is ``L / Σ(Lᵢ · t / (wᵢ · tᵢ))`` with t the main layer's
    copper, so a single-width resistance on the main layer equals the series sum
    over the net's tracks (D4). The length is total routed length: an upper
    bound for a branched net."""
    wanted = set(classes)
    per_net: dict = {}
    for seg in board.segments:
        cls = board.net_class.get(seg.net)
        if cls in wanted and seg.length > 0 and seg.layer in thickness:
            per_net.setdefault(seg.net, []).append(seg)
    out: dict = {}
    for net, segs in per_net.items():
        by_layer: dict = {}
        for seg in segs:
            by_layer[seg.layer] = by_layer.get(seg.layer, 0.0) + seg.length
        main = max(by_layer, key=by_layer.get)
        t_main = float(thickness[main])
        total = sum(seg.length for seg in segs)
        series = sum(seg.length * t_main / (seg.width * float(thickness[seg.layer]))
                     for seg in segs if seg.width > 0 and thickness[seg.layer])
        width = total / series if series else 0.0
        out[net] = PowerNet(net, board.net_class[net], total, width, main,
                            net in board.zone_nets, tuple(s.item for s in segs))
    for net in board.zone_nets:
        cls = board.net_class.get(net)
        if cls in wanted and net not in out:
            out[net] = PowerNet(net, cls, 0.0, 0.0, "", True, ())
    return out


# ── The KiCad adapter ────────────────────────────────────────────────────────

def read_board(board: Any, class_names: Iterable, copper_by_id: Mapping) -> Board:
    """A :class:`Board` from a kicad-python 0.8 board. *copper_by_id* maps KiCad's layer
    names (``F.Cu``) to the stackup's copper names. Arcs are taken as their chords."""
    from rftools_kicad.stackup import kicad_layer_name

    net_class: dict = {}
    for name in class_names:
        for net in board.get_nets(netclass_filter=name):
            if net.name:  # KiCad lists the unconnected "no net" under Default
                net_class.setdefault(net.name, name)

    segments = []
    for track in board.get_tracks():
        net = getattr(track.net, "name", None)
        layer = copper_by_id.get(kicad_layer_name(track.layer))
        if not net or layer is None:
            continue
        segments.append(Seg(net, layer, float(track.start.x), float(track.start.y),
                            float(track.end.x), float(track.end.y), float(track.width), track))

    vias = []
    for via in board.get_vias():
        net = getattr(via.net, "name", None)
        if not net:
            continue
        drill = via.padstack.drill
        start = copper_by_id.get(kicad_layer_name(drill.start_layer))
        end = copper_by_id.get(kicad_layer_name(drill.end_layer))
        if start is None or end is None:
            continue
        try:
            diameter = float(via.diameter)
        except Exception:  # noqa: BLE001 — a padstack the mode cannot size
            diameter = float(drill.diameter.x)
        vias.append(Via(net, float(via.position.x), float(via.position.y), diameter,
                        start, end, via))

    zone_nets = set()
    for zone in board.get_zones():
        net = getattr(getattr(zone, "net", None), "name", None)
        if net:
            zone_nets.add(net)

    return Board(tuple(segments), tuple(vias), frozenset(zone_nets), net_class)


# ── For power delivery (openspec kicad-simulations, D3) ──────────────────────


@dataclass(frozen=True)
class Footprint:
    reference: str
    x: float
    y: float
    item: Any = None


def outline(board: Any) -> tuple | None:
    """``((xmin, ymin, xmax, ymax), rectangular)`` of the shapes on Edge.Cuts, or None."""
    from kipy.proto.board.board_types_pb2 import BoardLayer

    shapes = [s for s in board.get_shapes() if getattr(s, "layer", None) == BoardLayer.BL_Edge_Cuts]
    if not shapes:
        return None
    boxes = [b for b in board.get_item_bounding_box(shapes) if b is not None]
    if not boxes:
        return None
    xmin = min(b.pos.x for b in boxes)
    ymin = min(b.pos.y for b in boxes)
    xmax = max(b.pos.x + b.size.x for b in boxes)
    ymax = max(b.pos.y + b.size.y for b in boxes)
    kinds = {type(s).__name__ for s in shapes}
    rectangular = kinds <= {"BoardSegment", "BoardRectangle"} and (
        "BoardRectangle" in kinds or len(shapes) == 4)
    return (float(xmin), float(ymin), float(xmax), float(ymax)), rectangular


def footprints(board: Any) -> list:
    """The board's footprints, ICs (references beginning U) first, then by reference."""
    out = []
    for fp in board.get_footprints():
        try:
            ref = fp.reference_field.text.value
        except Exception:  # noqa: BLE001 — a footprint without a reference field
            continue
        out.append(Footprint(str(ref), float(fp.position.x), float(fp.position.y), fp))
    return sorted(out, key=lambda f: (not f.reference.upper().startswith("U"),
                                      _natural(f.reference)))


def _natural(text: str) -> tuple:
    return tuple(int(t) if t.isdigit() else t for t in re.split(r"(\d+)", text))


def selected_footprint(board: Any) -> str | None:
    """The reference of the first footprint selected in the PCB editor, or None."""
    for item in board.get_selection():
        ref = getattr(getattr(getattr(item, "reference_field", None), "text", None), "value", None)
        if ref:
            return str(ref)
    return None


def zone_layers(board: Any, copper_by_id: Mapping) -> dict:
    """``{net: {copper layer names it has a zone on}}``: where a rail's pour is (D3)."""
    from rftools_kicad.stackup import kicad_layer_name

    out: dict = {}
    for zone in board.get_zones():
        net = getattr(getattr(zone, "net", None), "name", None)
        if not net:
            continue
        for layer in getattr(zone, "layers", ()) or ():
            name = copper_by_id.get(kicad_layer_name(layer))
            if name:
                out.setdefault(net, set()).add(name)
    return out
