"""Zones object counts (2026-10-26, owner: "Can we have it showing
there? How many items the object in zone have in them?").

Panel-only counting from status data already on the page:
an object counts for a zone only if its box CENTRE is inside
that zone. A straddling box counts once (centre rule, never
double-counted). Objects in no zone are listed separately, so
per-zone counts + "Not in a zone" always add up to the total.
"""
import json
import os
import subprocess
import tempfile
import unittest


def _src():
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "..", "app", "webui.py"),
              encoding="utf-8") as fh:
        return fh.read()


def _extract(src, start, end):
    a = src.index(start)
    b = src.index(end, a)
    return src[a:b]


DRIVER = """
const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;");
%s
const zones = JSON.parse(process.argv[2]);
const objs = JSON.parse(process.argv[3]);
console.log(JSON.stringify({
  counts: zoneObjectCounts(zones, objs),
  html: zoneObjectCountsHtml(zones, objs),
}));
"""


def _run(zones, objs):
    src = _src()
    fns = "\n".join([
        _extract(src, "function zonePointInPolygon",
                 "function zoneObjectCountsHtml"),
        _extract(src, "function zoneObjectCountsHtml",
                 "function updateZoneCountsEl"),
    ])
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "driver.js")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(DRIVER % fns)
        out = subprocess.run(
            ["node", path, json.dumps(zones), json.dumps(objs)],
            capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


ZONES = [
    {"id": "basking", "name": "Basking", "shape": "rect",
     "points": [[0.55, 0.05], [0.95, 0.45]]},
    {"id": "hide", "name": "Hide", "shape": "rect",
     "points": [[0.02, 0.55], [0.30, 0.95]]},
    {"id": "feed", "name": "Feed", "shape": "rect",
     "points": [[0.40, 0.60], [0.60, 0.95]]},
]


class ZoneObjectCountsTests(unittest.TestCase):
    def test_rect_centre_counts_and_total_reconciles(self):
        objs = [
            {"name": "Rock", "box": [0.60, 0.10, 0.80, 0.30]},   # centre in Basking
            {"name": "Stick", "box": [0.70, 0.20, 0.90, 0.40]},  # centre in Basking
            {"name": "Box Of Supplies", "box": [0.05, 0.60, 0.25, 0.90]},  # Hide
            {"name": "Dish", "box": [0.35, 0.35, 0.45, 0.45]},  # no zone
        ]
        res = _run(ZONES, objs)
        c = res["counts"]
        self.assertEqual(c["total"], 4)
        by = {p["id"]: p["names"] for p in c["perZone"]}
        self.assertEqual(by["basking"], ["Rock", "Stick"])
        self.assertEqual(by["hide"], ["Box Of Supplies"])
        self.assertEqual(by["feed"], [])
        self.assertEqual(c["unzoned"], ["Dish"])
        self.assertEqual(sum(len(p["names"]) for p in c["perZone"]) +
                         len(c["unzoned"]), c["total"])
        self.assertIn("Basking", res["html"])
        self.assertIn("2 objects: Rock, Stick", res["html"])
        self.assertIn("Not in a zone", res["html"])
        self.assertIn("Cage objects total: 4", res["html"])

    def test_straddling_box_counts_once_by_centre(self):
        # Box spans Basking and the middle, but its centre is in
        # Basking — it must count once, there, never twice.
        objs = [{"name": "Rock", "box": [0.50, 0.10, 0.90, 0.50]}]
        res = _run(ZONES, objs)
        c = res["counts"]
        self.assertEqual(c["total"], 1)
        by = {p["id"]: p["names"] for p in c["perZone"]}
        self.assertEqual(by["basking"], ["Rock"])
        self.assertEqual(sum(len(p["names"]) for p in c["perZone"]) +
                         len(c["unzoned"]), 1)

    def test_poly_zone_and_empty(self):
        zones = [{"id": "custom", "name": "Corner", "shape": "poly",
                  "points": [[0.0, 0.0], [0.4, 0.0], [0.0, 0.4]]}]
        objs = [{"name": "Rock", "box": [0.05, 0.05, 0.15, 0.15]},
                {"name": "Stick", "box": [0.30, 0.30, 0.50, 0.50]}]
        res = _run(zones, objs)
        c = res["counts"]
        self.assertEqual(c["perZone"][0]["names"], ["Rock"])
        self.assertEqual(c["unzoned"], ["Stick"])
        empty = _run(ZONES, [])
        self.assertEqual(empty["counts"]["total"], 0)
        self.assertIn("Cage objects total: 0", empty["html"])

    def test_wired_into_zones_drawer(self):
        text = _src()
        self.assertIn('id="zonecounts"', text)
        self.assertIn("zoneCageObjects", text)
        self.assertIn("Cage objects total:", text)


if __name__ == "__main__":
    unittest.main()
