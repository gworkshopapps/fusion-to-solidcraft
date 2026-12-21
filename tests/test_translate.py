"""Run with: python3 -m unittest discover tests

The build test needs solidcraft-cli (on PATH, or SOLIDCRAFT_CLI); it is skipped without it."""

import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "ExportToSolidCraft"))

import build  # noqa: E402
import translate  # noqa: E402

DEMO = os.path.join(ROOT, "examples", "Demo-box.fusion.json")


def demo():
    with open(DEMO, encoding="utf-8") as f:
        return json.load(f)


class Expressions(unittest.TestCase):
    def test_feet_and_inches(self):
        self.assertEqual(translate.feet_inches("0'- 1/4\""), "(0' + 1/4\")")
        self.assertEqual(translate.feet_inches("1'-6 1/2\""), "(1' + 6 1/2\")")
        self.assertEqual(translate.feet_inches("width - 2 in"), "width - 2 in")
        # names are left alone
        self.assertEqual(translate.feet_inches({"name": "1'-2\""}), {"name": "1'-2\""})

    def test_file_name(self):
        self.assertEqual(build.file_name('plate 3/4" v2: final?'), "plate 3_4_ v2_ final_")
        self.assertEqual(build.file_name(" . "), "design")

    def test_merged_point_ids(self):
        self.assertEqual(build.renamed({"a": "P68", "b": ["C1", "P68"], "n": 2}, {"P68": "C21.end"}),
                         {"a": "C21.end", "b": ["C1", "C21.end"], "n": 2})

    def test_zero(self):
        for e in (None, "0 in", "0.0 mm", "0"):
            self.assertTrue(translate.is_zero(e), e)
        self.assertFalse(translate.is_zero("2 mm"))


    def test_model_parameters(self):
        model = {"d40": "d41 / 2", "d41": "width - 2 mm", "d7": "d7 + 1", "d0": "0 mm"}
        self.assertEqual(translate.expand("d40", model), "(width - 2 mm) / 2")
        self.assertEqual(translate.expand("3 * d41", model), "3 * (width - 2 mm)")
        self.assertEqual(translate.expand("d400 + width", model), "d400 + width")
        self.assertEqual(translate.expand("d7", model), "d7 + 1")  # no endless loop
        self.assertTrue(translate.is_zero(translate.expand("d0", model)))
        self.assertIsNone(translate.expand(None, model))

    def test_long_spline_keeps_its_ends(self):
        pts = [[i, 0] for i in range(1234)]
        t = translate.thin(pts)
        self.assertEqual((len(t), t[0], t[-1]), (500, pts[0], pts[-1]))
        self.assertLessEqual(max(b[0] - a[0] for a, b in zip(t, t[1:])), 3)
        self.assertEqual(translate.thin(pts[:20]), pts[:20])


class Splines(unittest.TestCase):
    N = {"points": [[0, 0], [5, 12], [15, 12], [25, 5], [30, 0]], "degree": 3, "knots": [2, 2, 2, 2, 3, 4, 4, 4, 4], "weights": None}

    def test_exact(self):
        self.assertEqual(translate.exact_spline(self.N), {k: self.N[k] for k in ("points", "degree", "knots")})
        self.assertNotIn("weights", translate.exact_spline(dict(self.N, weights=[2] * 5)))
        conic = {"points": [[1, 0], [1, 1], [0, 1]], "degree": 2, "knots": [0, 0, 0, 1, 1, 1], "weights": [1, 0.7, 1]}
        self.assertEqual(translate.exact_spline(conic)["weights"], [1, 0.7, 1])

    def test_closed(self):
        n = {"points": [[0, 0], [9, 0], [9, 9], [0, 9], [0, 0]], "degree": 3, "knots": [0, 0, 0, 0.5, 1], "weights": None}
        self.assertEqual(translate.exact_spline(n)["knots"], [0, 0, 0, 0, 0.5, 1, 1, 1, 1])
        self.assertIsNone(translate.exact_spline(dict(n, points=n["points"][:4] + [[1, 0]])))
        self.assertIsNone(translate.exact_spline(dict(n, knots=[0, 0.2, 0.4, 0.5, 1])))

    def test_not_exact(self):
        for change in ({"weights": [1, 2, 1, 1, 1]}, {"knots": [0, 1, 2, 3, 4, 5, 6, 7, 8]}, {"knots": [0, 0, 0, 1, 1, 1]},
                       {"knots": [1] * 9}, {"degree": 10}):
            self.assertIsNone(translate.exact_spline(dict(self.N, **change)), change)
        self.assertIsNone(translate.exact_spline(None))

    def test_names(self):
        names = {"Logo": {"C5": "s1", "C6": ["C6_0", "C6_1"]}}
        self.assertEqual(build.curve_names({"sketch": "Logo", "name": "C5", "profiles": [{"curves": ["C5", "C1", "C6"]}]}, names),
                         {"sketch": "Logo", "name": "C5", "profiles": [{"curves": ["s1", "C1", "C6_0", "C6_1"]}]})
        self.assertEqual(build.curve_names({"sketch": "A", "profiles": [{"curves": ["C5"]}], "path_sketch": "Logo", "path": ["C5"]}, names),
                         {"sketch": "A", "profiles": [{"curves": ["C5"]}], "path_sketch": "Logo", "path": ["s1"]})


class Names:
    """Stands in for SolidCraft's session: refuses a name another body has."""

    def __init__(self, bodies):
        self.b, self.offsets = bodies, {}

    def bodies(self):
        return {k: dict(v) for k, v in self.b.items()}

    def execute(self, command, p):
        if p["name"] in self.b or p["body"] not in self.b:
            return False, "another body is called `%s`" % p["name"]
        self.b[p["name"]] = self.b.pop(p["body"])
        return True, {}


class Renames(unittest.TestCase):
    A = {"volume_mm3": 10.0, "center_of_mass": [0, 0, 0]}
    B = {"volume_mm3": 20.0, "center_of_mass": [9, 0, 0]}
    AFTER = {"a": {"volume": 20.0, "center": [9, 0, 0]}, "b": {"volume": 10.0, "center": [0, 0, 0]}}

    def test_swap(self):
        s, log = Names({"a": self.A, "b": self.B}), []
        build.name_new_bodies(s, ["a", "b"], ["a", "b"], self.AFTER, log)
        self.assertEqual((s.b, log), ({"a": self.B, "b": self.A}, []))

    def test_chain_and_failure(self):
        s = Names({"a": 1, "b": 2, "z": 3})
        self.assertEqual(build.rename_bodies(s, [("a", "b"), ("b", "c")]), [])
        self.assertEqual(s.b, {"b": 1, "c": 2, "z": 3})
        # b can't become z, so c can't become b: both keep their names
        self.assertEqual([f[:2] for f in build.rename_bodies(s, [("b", "z"), ("c", "b")])], [("b", "z"), ("c", "b")])
        self.assertEqual(s.b, {"b": 1, "c": 2, "z": 3})

    def test_strays_that_swapped(self):
        s, wrong, extra = Names({"a": self.A, "b": self.B}), ["a", "b"], []
        build.rename_strays(s, self.AFTER, wrong, extra)
        self.assertEqual((s.b, wrong, extra), ({"a": self.B, "b": self.A}, [], []))


class Translate(unittest.TestCase):
    def test_demo_commands(self):
        data = demo()
        t = translate.Translator(data)
        cmds = t.run()
        kinds = [c["command"] for c in cmds]
        self.assertEqual(kinds.count("solid.extrude"), 4)
        self.assertEqual(kinds.count("solid.shell"), 1)
        self.assertNotIn("fusion.fallback", kinds)
        self.assertEqual(t.notes, [])

    def test_half_turn_axis(self):
        t = translate.Translator({"document": "d", "parameters": [], "steps": [], "occurrences": []})
        # 180 degrees about (1, 1, 0)
        t.move(["b"], [0, 1, 0, 0, 1, 0, 0, 0, 0, 0, -1, 0, 0, 0, 0, 1], [])
        axis = t.out[-1]["params"]["axis"]
        self.assertAlmostEqual(abs(axis[0]), abs(axis[1]))
        self.assertGreater(axis[0] * axis[1], 0)


IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]


@unittest.skipUnless(os.environ.get("SOLIDCRAFT_CLI") or shutil.which("solidcraft-cli"), "needs solidcraft-cli")
class Build(unittest.TestCase):
    def setUp(self):
        # SolidCraft names the folder by its real path: /tmp is a link on macOS.
        self.dir = tempfile.TemporaryDirectory()
        self.d = os.path.realpath(self.dir.name)
        self.modern = build.probe(build.DEFAULT_CLI)[1]
        self.ext = ".sc" if self.modern else ".solidcraft"

    def tearDown(self):
        self.dir.cleanup()

    def test_demo_matches_fusion(self):
        data = demo()
        report = build.build(data, os.path.join(self.d, "demo" + self.ext), build.DEFAULT_CLI)
        text = "\n".join(report)
        self.assertIn("0 failed", text)
        self.assertIn("all match Fusion", text)

    def test_geometry_only(self):
        """A design without history: every body comes in as Fusion's result."""
        if not self.modern:
            self.skipTest("needs file.export_step")
        data = demo()
        out = os.path.join(self.d, "demo.sc")
        build.build(data, out, build.DEFAULT_CLI)
        step = os.path.join(self.d, "all.step")
        s = build.Session(build.DEFAULT_CLI, self.d)
        try:
            self.assertTrue(s.execute("doc.open", {"path": out})[0])
            self.assertTrue(s.execute("file.export_step", {"path": step})[0])
        finally:
            s.close()

        class Whole:
            def export(self, index, components):
                return [{"component": c, "path": step, "matrix": IDENTITY} for c in components]

        geometry = dict(data, count=0, steps=[{"index": 0, "name": "Geometry", "type": "Geometry", "suppressed": False,
                                               "after": data["steps"][-1]["after"]}])
        text = "\n".join(build.build(geometry, os.path.join(self.d, "geometry.sc"), build.DEFAULT_CLI, exporter=Whole()))
        self.assertIn("0 failed", text)
        self.assertIn("1 steps brought in as Fusion's result", text)
        self.assertIn("all match Fusion", text)

    def spline_design(self, **change):
        """A 5 mm plate between a line and a spline, as extract.py reads it. The spline is a cubic Bezier."""
        P = [[0, 0], [0, 40], [60, 40], [60, 0]]
        at = [[sum(c * p[i] for c, p in zip(((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3), P)) for i in (0, 1)]
              for t in (j / 20 for j in range(21))]
        flags = {"construction": False, "ref": False, "fixed": False}
        nurbs = dict({"points": P, "degree": 3, "knots": [0, 0, 0, 0, 1, 1, 1, 1], "weights": None}, **change)
        sketch = {"name": "Logo", "uid": "c/Logo#0", "component": "c", "frame": {"origin": [0, 0, 0], "x_dir": [1, 0, 0], "y_dir": [0, 1, 0]},
                  "points": [{"id": "P0", "at": [0.0, 0.0], "fixed": False, "ref": False}, {"id": "P1", "at": [60.0, 0.0], "fixed": False, "ref": False}],
                  "curves": [dict(flags, id="C0", kind="line", a="P1", b="P0"),
                             dict(flags, id="C1", kind="SketchFittedSpline", samples=at, nurbs=nurbs, a="P0", b="P1")],
                  "constraints": [{"kind": "Horizontal", "line": "C0"}],
                  "dimensions": [{"kind": "Linear", "driving": True, "expr": "width", "orientation": 1, "entityOne": "P0", "entityTwo": "P1"}]}
        # area under the spline: 1440 mm2, its centre at (30, 90 / 7)
        after = {"c/logo": {"volume": 7200.0, "center": [30, 90 / 7, 2.5], "bbox": [[0, 0, 0], [60, 30, 5]]}}
        extrude = {"operation": "new", "two_sided": False, "symmetric": False, "one": {"type": "DistanceExtentDefinition", "expr": "5 mm"},
                   "bodies": ["c/logo"], "profiles": [{"sketch": "c/Logo#0", "loops": [{"outer": True, "curves": ["C0", "C1"]}], "point": [30, 10]}]}
        return {"document": "d", "units": "mm", "parameters": [{"name": "width", "expression": "60 mm"}], "occurrences": [], "count": 2, "steps": [
            {"index": 0, "name": "Logo", "type": "Sketch", "sketch": sketch, "after": {}},
            {"index": 1, "name": "Extrude1", "type": "ExtrudeFeature", "component": "c", "feature": extrude, "after": after}]}

    def test_spline_is_exact(self):
        text = "\n".join(build.build(self.spline_design(), os.path.join(self.d, "spline" + self.ext), build.DEFAULT_CLI))
        self.assertIn(" 0 failed, 0 optional dropped", text)
        self.assertIn("all match Fusion", text)
        self.assertNotIn("straight pieces", text)

    def test_spline_follows_a_parameter(self):
        out = os.path.join(self.d, "spline" + self.ext)
        build.build(self.spline_design(), out, build.DEFAULT_CLI)
        s = build.Session(build.DEFAULT_CLI, self.d)
        try:
            self.assertTrue(s.execute("doc.open", {"path": out})[0])
            ok, r = s.execute("parameters.change", {"name": "width", "expression": "70 mm"})
            self.assertTrue(ok, r)
            self.assertFalse(r.get("errors"), r)
            (body,) = s.bodies().values()
            self.assertGreater(body["volume_mm3"], 7300)
        finally:
            s.close()

    def test_spline_as_lines(self):
        """Not exact in SolidCraft (translate.py), or refused by it (build.py): straight pieces, still one closed profile."""
        for change in ({"weights": [1, 2, 1, 1]}, {"points": [[0, 0], [0, 40], [60, 40], [float("1e300"), 0]]}):
            text = "\n".join(build.build(self.spline_design(**change), os.path.join(self.d, "lines" + self.ext), build.DEFAULT_CLI))
            self.assertIn("20 straight pieces", text)
            self.assertIn(" 0 failed, 0 optional dropped", text)

    def test_regions_one_at_a_time(self):
        """Two touching regions extruded one by one, then joined into the one body Fusion has."""
        s = build.Session(build.DEFAULT_CLI, self.d)
        try:
            self.assertTrue(s.execute("sketch.create", {"plane": "XY", "name": "S"})[0])
            self.assertTrue(s.execute("sketch.line", {"points": [[0, 0], [10, 0], [10, 10], [0, 10]], "closed": True})[0])
            self.assertTrue(s.execute("sketch.line", {"points": [[10, 0], [20, 0], [20, 10], [10, 10]]})[0])
            self.assertTrue(s.execute("sketch.finish", {})[0])
            ok, r = build.by_region(s, {"sketch": "S", "profiles": [{"point": [5, 5]}, {"point": [15, 5]}],
                                        "distance": "5 mm", "operation": "new", "name": "E"})
            self.assertTrue(ok, r)
            self.assertEqual(len(r["created_bodies"]), 2)
            after = {"c/plate": {"volume": 1000.0, "center": [10, 5, 2.5], "bbox": [[0, 0, 0], [20, 10, 5]]}}
            log = []
            build.name_new_bodies(s, r["created_bodies"], ["c/plate"], after, log)
            self.assertEqual(log, [])
            bodies = s.bodies()
            self.assertEqual(list(bodies), ["c/plate"])
            self.assertAlmostEqual(bodies["c/plate"]["volume_mm3"], 1000.0, places=3)
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()
