#!/usr/bin/env python3
"""
Build KiCad projects for the manual install test (docs/manual-tests.md, "Install
from the custom repository"): one per golden stackup in golden/kicad-golden.json,
with net classes that hold real nets (tracks), so the golden cases and the
net-class write and restore can be run without drawing a board by hand.

    python3 scripts/make_golden_boards.py [out_dir]     # default golden/boards

Projects:
  g1-g3   G1's two-layer board. Classes Z50 (track 0.2 mm, nets RF1 and RF2 on
          F.Cu: G1 and the write test) and Power2A (0.5 mm, net PWR on F.Cu: G3).
  g2      G2's six-layer board. Class Z_In2 (0.15 mm, net SIG on In2.Cu).
  g3b     G3b's four-layer board. Class Power2A (0.5 mm, net PWR on F.Cu).
  check   G2's six-layer board with problems the board check finds (openspec
          kicad-board-check 6.1): Power2A (0.5 mm, net PWR, 50 mm on F.Cu: too
          narrow for 2 A), Z50's RF1 and Clock's CLK side by side on F.Cu at
          0.15 mm edge spacing for 38 mm, and Fast's HS leaving a through via on
          In2.Cu (a stub down to B.Cu); U1, a bare load at (140, 130) for the
          power delivery simulation (kicad-simulations).

The board format is KiCad 9's (20241229); KiCad 10 opens and upgrades it. The
plane layers are written as KiCad "power" layers, though KiCad's API reports no
layer types, so the plugin still asks which layers are planes.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
GOLDEN = json.loads((HERE / "golden" / "kicad-golden.json").read_text())
CASES = {c["id"]: c for c in GOLDEN["cases"]}

USER_LAYERS = """\t\t(9 "F.Adhes" user "F.Adhesive")
\t\t(11 "B.Adhes" user "B.Adhesive")
\t\t(13 "F.Paste" user)
\t\t(15 "B.Paste" user)
\t\t(5 "F.SilkS" user "F.Silkscreen")
\t\t(7 "B.SilkS" user "B.Silkscreen")
\t\t(1 "F.Mask" user)
\t\t(3 "B.Mask" user)
\t\t(17 "Dwgs.User" user "User.Drawings")
\t\t(19 "Cmts.User" user "User.Comments")
\t\t(25 "Edge.Cuts" user)
\t\t(27 "Margin" user)
\t\t(31 "F.CrtYd" user "F.Courtyard")
\t\t(29 "B.CrtYd" user "B.Courtyard")
\t\t(35 "F.Fab" user)
\t\t(33 "B.Fab" user)"""


def mm(nm: float) -> str:
    return f"{nm / 1e6:.6g}"


def copper_ids(names: list[str]) -> dict[str, int]:
    """KiCad 9+ ordinals: F.Cu 0, B.Cu 2, In<n>.Cu 2 + 2n."""
    ids = {}
    for name in names:
        ids[name] = 0 if name == "F.Cu" else 2 if name == "B.Cu" else 2 + 2 * int(name[2:-3])
    return ids


def stackup(layers: list[dict]) -> str:
    out = [
        "\t\t(stackup",
        '\t\t\t(layer "F.SilkS" (type "Top Silk Screen"))',
        '\t\t\t(layer "F.Paste" (type "Top Solder Paste"))',
    ]
    for layer in layers:
        kind = layer["type"]
        if kind == "soldermask":
            top = layer["name"].startswith("F.")
            out.append(
                f'\t\t\t(layer "{layer["name"]}" (type "{"Top" if top else "Bottom"} Solder Mask") '
                f'(color "Green") (thickness {mm(layer["thicknessNm"])}) '
                f'(epsilon_r {layer["epsilonR"]}))'
            )
        elif kind == "copper":
            out.append(
                f'\t\t\t(layer "{layer["name"]}" (type "copper") '
                f'(thickness {mm(layer["thicknessNm"])}))'
            )
        else:
            parts = []
            for i, sub in enumerate(layer["sublayers"]):
                fields = (
                    f'(thickness {mm(sub["thicknessNm"])}) (material "{sub["material"]}") '
                    f"(epsilon_r {sub['epsilonR']}) (loss_tangent {sub['lossTangent']})"
                )
                parts.append(fields if i == 0 else f"addsublayer {fields}")
            dtype = "prepreg" if "prepreg" in layer["sublayers"][0]["material"].lower() else "core"
            out.append(f'\t\t\t(layer "{layer["name"]}" (type "{dtype}") {" ".join(parts)})')
    out += [
        '\t\t\t(layer "B.Paste" (type "Bottom Solder Paste"))',
        '\t\t\t(layer "B.SilkS" (type "Bottom Silk Screen"))',
        '\t\t\t(copper_finish "None")',
        "\t\t\t(dielectric_constraints no)",
        "\t\t)",
    ]
    return "\n".join(out)


def board(case_id: str, tracks: list[tuple], vias: tuple = (), footprints: tuple = ()) -> str:
    """*tracks*: (net, copper layer, width mm), drawn as parallel 40 mm segments, or
    (net, layer, width, (x1, y1, x2, y2)) at those coordinates. *vias*: (net, x, y),
    through vias of 0.6 mm pad and 0.3 mm drill."""
    st = CASES[case_id]["stackup"]
    coppers = [layer["name"] for layer in st["layers"] if layer["type"] == "copper"]
    roles = {
        layer["name"]: layer.get("role", "signal")
        for layer in st["layers"]
        if layer["type"] == "copper"
    }
    ids = copper_ids(coppers)
    layer_lines = "\n".join(
        f'\t\t({ids[n]} "{n}" {"power" if roles[n] == "power" else "signal"})' for n in coppers
    )
    nets = sorted({t[0] for t in tracks} | {v[0] for v in vias})
    net_no = {n: i + 1 for i, n in enumerate(nets)}
    lines = [
        "(kicad_pcb",
        "\t(version 20241229)",
        '\t(generator "pcbnew")',
        '\t(generator_version "9.0")',
        "\t(general",
        f"\t\t(thickness {mm(st['boardThicknessNm'])})",
        "\t\t(legacy_teardrops no)",
        "\t)",
        '\t(paper "A4")',
        f'\t(title_block (title "rftools-kicad golden {case_id}") '
        '(comment 1 "From golden/kicad-golden.json; see docs/manual-tests.md"))',
        "\t(layers",
        layer_lines,
        USER_LAYERS,
        "\t)",
        "\t(setup",
        stackup(st["layers"]),
        "\t\t(pad_to_mask_clearance 0)",
        "\t\t(allow_soldermask_bridges_in_footprints no)",
        "\t\t(tenting front back)",
        "\t)",
        '\t(net 0 "")',
    ]
    lines += [f'\t(net {net_no[n]} "{n}")' for n in nets]
    x0, y0, x1, y1 = 100, 100, 160, 140
    for a, b in (
        ((x0, y0), (x1, y0)),
        ((x1, y0), (x1, y1)),
        ((x1, y1), (x0, y1)),
        ((x0, y1), (x0, y0)),
    ):
        lines.append(
            f"\t(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) "
            "(stroke (width 0.05) (type default)) "
            f'(layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))'
        )
    for i, (net, layer, width, *at) in enumerate(tracks):
        y = y0 + 8 + 8 * i
        sx, sy, ex, ey = at[0] if at else (x0 + 10, y, x1 - 10, y)
        lines.append(
            f"\t(segment (start {sx} {sy}) (end {ex} {ey}) "
            f'(width {width}) (layer "{layer}") '
            f'(net {net_no[net]}) (uuid "{uuid.uuid4()}"))'
        )
    for ref, x, y in footprints:  # a bare load, for power delivery (kicad-simulations)
        lines.append(
            f'\t(footprint "rftools:LOAD" (layer "F.Cu") (uuid "{uuid.uuid4()}") (at {x} {y})\n'
            f'\t\t(property "Reference" "{ref}" (at 0 -2.5 0) (layer "F.SilkS") '
            f'(uuid "{uuid.uuid4()}") (effects (font (size 1 1) (thickness 0.15))))\n'
            f'\t\t(property "Value" "LOAD" (at 0 2.5 0) (layer "F.Fab") '
            f'(uuid "{uuid.uuid4()}") (effects (font (size 1 1) (thickness 0.15))))\n'
            f'\t\t(fp_rect (start -1.5 -1.5) (end 1.5 1.5) (stroke (width 0.12) (type default)) '
            f'(fill none) (layer "F.SilkS") (uuid "{uuid.uuid4()}"))\n\t)'
        )
    for net, x, y in vias:
        lines.append(
            f'\t(via (at {x} {y}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") '
            f'(net {net_no[net]}) (uuid "{uuid.uuid4()}"))'
        )
    lines.append(")")
    return "\n".join(lines) + "\n"


def netclass(name: str, track: float, priority: int) -> dict:
    return {
        "bus_width": 12,
        "clearance": 0.2,
        "diff_pair_gap": 0.25,
        "diff_pair_via_gap": 0.25,
        "diff_pair_width": 0.2,
        "line_style": 0,
        "microvia_diameter": 0.3,
        "microvia_drill": 0.1,
        "name": name,
        "pcb_color": "rgba(0, 0, 0, 0.000)",
        "priority": priority,
        "schematic_color": "rgba(0, 0, 0, 0.000)",
        "track_width": track,
        "via_diameter": 0.6,
        "via_drill": 0.3,
        "wire_width": 6,
    }


def project(name: str, classes: list[tuple[str, float, list[str]]]) -> dict:
    """*classes*: (class, track width mm, nets)."""
    return {
        "board": {"design_settings": {}},
        "meta": {"filename": f"{name}.kicad_pro", "version": 3},
        "net_settings": {
            "classes": [netclass("Default", 0.2, 2147483647)]
            + [netclass(c, w, i) for i, (c, w, _) in enumerate(classes)],
            "meta": {"version": 4},
            "net_colors": None,
            "netclass_assignments": None,
            "netclass_patterns": [
                {"netclass": c, "pattern": n} for c, _, nets in classes for n in nets
            ],
        },
        "pcbnew": {"last_paths": {}, "page_layout_descr_file": ""},
        "sheets": [],
        "text_variables": {},
    }


PROJECTS = {
    "g1-g3": (
        "G1",
        [("RF1", "F.Cu", 0.2), ("RF2", "F.Cu", 0.2), ("PWR", "F.Cu", 0.5)],
        [("Z50", 0.2, ["RF1", "RF2"]), ("Power2A", 0.5, ["PWR"])],
    ),
    "g2": ("G2", [("SIG", "In2.Cu", 0.15)], [("Z_In2", 0.15, ["SIG"])]),
    "g3b": ("G3b", [("PWR", "F.Cu", 0.5)], [("Power2A", 0.5, ["PWR"])]),
    "check": (
        "G2",
        [
            ("PWR", "F.Cu", 0.5, (105, 135, 155, 135)),
            ("RF1", "F.Cu", 0.2, (110, 110, 148, 110)),
            ("CLK", "F.Cu", 0.2, (110, 110.35, 148, 110.35)),
            ("HS", "F.Cu", 0.2, (110, 120, 130, 120)),
            ("HS", "In2.Cu", 0.2, (130, 120, 150, 120)),
        ],
        [("Z50", 0.2, ["RF1"]), ("Clock", 0.2, ["CLK"]), ("Power2A", 0.5, ["PWR"]),
         ("Fast", 0.2, ["HS"])],
        [("HS", 130, 120)],
        [("U1", 140, 130)],
    ),
}


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "golden" / "boards"
    for name, (case_id, tracks, classes, *vias) in PROJECTS.items():
        d = out / f"rftools-golden-{name}"
        d.mkdir(parents=True, exist_ok=True)
        stem = f"rftools-golden-{name}"
        (d / f"{stem}.kicad_pcb").write_text(board(case_id, tracks, *vias))  # vias, footprints
        (d / f"{stem}.kicad_pro").write_text(json.dumps(project(stem, classes), indent=2) + "\n")
        print(d)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
