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
