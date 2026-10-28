#!/usr/bin/env python3
"""Convert Lucide SVG icons to Android VectorDrawable XML.

Lucide icons are stroke-only artwork on a 24x24 viewport (stroke width 2,
round caps/joins, no fill). VectorDrawable has no <circle>/<rect>/<line>
elements, so shapes are rewritten as equivalent pathData:

  circle  -> two arcs
  ellipse -> two arcs
  rect    -> rectangle path (rounded corners honoured via rx/ry arcs)
  line    -> M/L
  polyline/polygon -> M/L... (polygon closes with Z)

The generated drawables use a white stroke + transparent fill; the app
tints them at runtime (Ui.iconView / compound-drawable helper), so one
drawable serves every colour role.

Usage: svg_to_vector.py <icons-dir> <out-dir> name:drawable [...]
  e.g. svg_to_vector.py ~/design-tools/icons/icons src/main/res/drawable \
         house:ic_home check:ic_check

Licence: Lucide is ISC-licensed (upstream); the icon SVGs in
~/workspace/design-tools/icons are the source of truth — this script only
translates their geometry.
"""
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

NS = "{http://www.w3.org/2000/svg}"


def num(v: str) -> str:
    """Trim a numeric literal for pathData (24.0 -> 24, 0.5 stays)."""
    f = float(v)
    return str(int(f)) if f == int(f) else str(f)


def circle_path(cx: float, cy: float, r: float) -> str:
    return (f"M{num(cx - r)},{num(cy)} "
            f"a{num(r)},{num(r)} 0 1,0 {num(2 * r)},0 "
            f"a{num(r)},{num(r)} 0 1,0 {num(-2 * r)},0")


def ellipse_path(cx: float, cy: float, rx: float, ry: float) -> str:
    return (f"M{num(cx - rx)},{num(cy)} "
            f"a{num(rx)},{num(ry)} 0 1,0 {num(2 * rx)},0 "
            f"a{num(rx)},{num(ry)} 0 1,0 {num(-2 * rx)},0")


def rect_path(x: float, y: float, w: float, h: float,
              rx: float = 0.0, ry: float = 0.0) -> str:
    if rx <= 0 and ry <= 0:
        return f"M{num(x)},{num(y)}h{num(w)}v{num(h)}h{num(-w)}Z"
    rx = rx or ry
    ry = ry or rx
    return (f"M{num(x + rx)},{num(y)}h{num(w - 2 * rx)}"
            f"a{num(rx)},{num(ry)} 0 0,1 {num(rx)},{num(ry)}"
            f"v{num(h - 2 * ry)}"
            f"a{num(rx)},{num(ry)} 0 0,1 {num(-rx)},{num(ry)}"
            f"h{num(-(w - 2 * rx))}"
            f"a{num(rx)},{num(ry)} 0 0,1 {num(-rx)},{num(-ry)}"
            f"v{num(-(h - 2 * ry))}"
            f"a{num(rx)},{num(ry)} 0 0,1 {num(rx)},{num(-ry)}Z")


def element_path(el) -> str:
    tag = el.tag.replace(NS, "")
    a = el.attrib
    if tag == "path":
        return a["d"].strip()
    if tag == "circle":
        return circle_path(float(a["cx"]), float(a["cy"]), float(a["r"]))
    if tag == "ellipse":
        return ellipse_path(float(a["cx"]), float(a["cy"]),
                            float(a["rx"]), float(a["ry"]))
    if tag == "rect":
        return rect_path(float(a["x"]), float(a["y"]),
                         float(a["width"]), float(a["height"]),
                         float(a.get("rx", 0)), float(a.get("ry", 0)))
    if tag == "line":
        return (f"M{num(a['x1'])},{num(a['y1'])}"
                f"L{num(a['x2'])},{num(a['y2'])}")
    if tag in ("polyline", "polygon"):
        pts = a["points"].replace(",", " ").split()
        pairs = list(zip(pts[0::2], pts[1::2]))
        d = "M" + "L".join(f"{num(x)},{num(y)}" for x, y in pairs)
        return d + ("Z" if tag == "polygon" else "")
    raise ValueError(f"unsupported SVG element: {tag}")


def convert(svg_file: Path) -> str:
    root = ET.parse(svg_file).getroot()
    paths = [element_path(el) for el in root if el.tag != NS + "title"]
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        f"<!-- Lucide '{svg_file.stem}' converted by tools/svg_to_vector.py. -->",
        '<vector xmlns:android="http://schemas.android.com/apk/res/android"',
        '    android:width="24dp"',
        '    android:height="24dp"',
        '    android:viewportWidth="24"',
        '    android:viewportHeight="24">',
    ]
    for d in paths:
        lines += [
            "    <path",
            '        android:fillColor="@android:color/transparent"',
            '        android:strokeColor="#FFFFFF"',
            '        android:strokeWidth="2"',
            '        android:strokeLineCap="round"',
            '        android:strokeLineJoin="round"',
            f'        android:pathData="{d}" />',
        ]
    lines.append("</vector>")
    return "\n".join(lines) + "\n"


def main() -> int:
    icons_dir, out_dir = Path(sys.argv[1]), Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    for spec in sys.argv[3:]:
        name, drawable = spec.split(":")
        src = icons_dir / f"{name}.svg"
        xml = convert(src)
        dest = out_dir / f"{drawable}.xml"
        dest.write_text(xml)
        print(f"{name} -> {dest.name} ({len(xml)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
