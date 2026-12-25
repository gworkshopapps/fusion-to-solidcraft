"""What must never go wrong without a word: lost or misplaced geometry, overwritten files, a Fusion
that hangs. Run with: python3 -m unittest discover tests"""

import json
import math
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "ExportToSolidCraft"))

import build  # noqa: E402
import translate  # noqa: E402

I = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
CLI = os.environ.get("SOLIDCRAFT_CLI") or shutil.which("solidcraft-cli")


def fusion_stub():
    """Enough of Fusion's API to import the add-in outside Fusion."""
    def module(name):
        m = types.ModuleType(name)
        m.__getattr__ = lambda k: type(k, (), {"cast": staticmethod(lambda x: x)})
        sys.modules[name] = m
        return m
    if "adsk" not in sys.modules:
        a = module("adsk")
        a.core, a.fusion = module("adsk.core"), module("adsk.fusion")


fusion_stub()
import extract  # noqa: E402
import ExportToSolidCraft as addin  # noqa: E402


def design(steps, occurrences=(), **more):
    return dict({"document": "d", "units": "mm", "parameters": [], "occurrences": list(occurrences), "count": len(steps), "steps": steps}, **more)


def sketch(index, name, points, circle=None):
    flags = {"construction": False, "ref": False, "fixed": False}
    pts = [{"id": "P%d" % i, "at": p, "fixed": False, "ref": False} for i, p in enumerate(points)]
    curves = [dict(flags, id="C%d" % i, kind="line", a="P%d" % i, b="P%d" % ((i + 1) % len(points))) for i in range(len(points))]
    if circle:
        pts, curves = [{"id": "P0", "at": circle[:2], "fixed": False, "ref": False}], [dict(flags, id="C0", kind="circle", center="P0", r=circle[2])]
    return {"index": index, "name": name, "type": "Sketch", "sketch": {
        "name": name, "uid": name, "component": "c", "frame": {"origin": [0, 0, 0], "x_dir": [1, 0, 0], "y_dir": [0, 1, 0]},
        "points": pts, "curves": curves, "constraints": [], "dimensions": []}}


def extrude(index, sk, curves, point, operation, after):
    return {"index": index, "name": "Extrude%d" % index, "type": "ExtrudeFeature", "component": "c", "after": after, "feature": {
        "operation": operation, "one": {"type": "DistanceExtentDefinition", "expr": "5 mm"}, "bodies": ["c/plate"],
        "profiles": [{"sketch": sk, "loops": [{"outer": True, "curves": curves}], "point": point}]}}


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.d = os.path.realpath(self.dir.name)

    def test_two_designs_with_one_name(self):
        done, out = {}, os.path.join(self.d, "Part.sc")
        self.assertEqual(addin.own_path(out, "a", done), out)
        self.assertEqual(addin.own_path(out, "a", done), out)
        self.assertEqual(addin.own_path(os.path.join(self.d, "part.sc"), "b", done), os.path.join(self.d, "part (2).sc"))
        self.assertEqual(addin.own_path(out, "c", done), os.path.join(self.d, "Part (3).sc"))

    def test_a_linked_file_that_may_be_the_wrong_one(self):
        """Used as before, but the report says so."""
        def linked(name, i):
            o = mock.Mock(isReferencedComponent=True)
            o.documentReference.dataFile.name, o.documentReference.dataFile.id = name, i
            return o
        with open(os.path.join(self.d, "Old.sc"), "w"):
            pass
        doc, seen = mock.Mock(), []
        d = doc.products.itemByProductType()
        d.timeline.count = 1
        d.rootComponent.allOccurrences = [linked("New", "1"), linked("New", "1"), linked("New", "2"), linked("Old", "3"), linked("Old", "3")]
        self.assertEqual(addin.linked_names(d), ["New", "Old"])
        with mock.patch.object(addin, "open_document", return_value=(mock.Mock(), True)), mock.patch.object(addin, "convert_any") as sub, \
                mock.patch.object(extract, "read_design", return_value={"steps": []}), mock.patch.object(extract, "whole_timeline"), mock.patch.object(addin, "settings", return_value={}), \
                mock.patch.object(build, "build", side_effect=lambda data, *a, **k: seen.extend(data["notes"])):
            addin.convert(mock.Mock(), doc, os.path.join(self.d, "Main.sc"), "cli", True, mock.Mock(), {}, mock.Mock(), title="t")
        self.assertEqual(sub.call_count, 1)
        self.assertEqual([n.split(":")[0] for n in seen], ["linked design New", "linked design Old"])
        self.assertEqual(sorted(os.listdir(self.d)), ["Old.sc"])  # the working files are gone

    def test_a_folder_that_is_there_is_left_alone(self):
        base = os.path.join(self.d, "Box")
        os.makedirs(base + ".fusion")
        self.assertEqual(addin.work_folder(base), base + ".fusion-2")

    def test_wrong_program_as_cli(self):
        """Never answers, or isn't solidcraft-cli: refused, and not remembered."""
        if os.name == "nt":
            self.skipTest("needs a shell script")
        silent, echo = os.path.join(self.d, "silent"), os.path.join(self.d, "echo")
        for path, text in ((silent, "exec sleep 30"), (echo, "exec cat")):
            with open(path, "w") as f:
                f.write("#!/bin/sh\n%s\n" % text)
            os.chmod(path, 0o755)
        with mock.patch.object(build, "START_SECONDS", 1):
            for path in (silent, echo):
                self.assertRaises(Exception, build.probe, path)
            ui = mock.Mock()
            ui.createFileDialog().filename = silent
            ui.createFileDialog().showOpen.return_value = ui.messageBox.return_value = "ok"
            with mock.patch.object(addin, "settings", return_value={"cli": echo}), mock.patch.object(addin, "save_settings") as save, \
                    mock.patch.object(addin.shutil, "which", return_value=None), mock.patch.object(addin.os.path, "isfile", lambda p: p == echo), \
                    mock.patch.object(addin.adsk.core, "MessageBoxButtonTypes", mock.Mock(), create=True), \
                    mock.patch.object(addin.adsk.core, "DialogResults", mock.Mock(DialogOK="ok"), create=True):
                self.assertEqual(addin.find_cli(ui), (None, False))
                # the person is told what is missing before any file window, and may stop there
                self.assertIn("needs SolidCraft", ui.messageBox.call_args_list[0][0][0])
                self.assertIn("not a working SolidCraft", ui.messageBox.call_args_list[1][0][0])
                ui.messageBox.return_value, shown = "cancel", ui.createFileDialog().showOpen.call_count
                self.assertEqual(addin.find_cli(ui), (None, False))
                self.assertEqual(ui.createFileDialog().showOpen.call_count, shown)
            save.assert_not_called()

    def test_solidcraft_itself_picked_instead_of_its_cli(self):
        exe = "solidcraft-cli.exe" if os.name == "nt" else "solidcraft-cli"
        self.assertEqual(addin.cli_of("/Apps/SolidCraft.app"), os.path.join("/Apps/SolidCraft.app", "Contents", "MacOS", exe))
        self.assertEqual(addin.cli_of(os.path.join("x", "SolidCraft.exe")), os.path.join("x", exe))
        self.assertEqual(addin.cli_of(os.path.join("x", "solidcraft-cli")), os.path.join("x", "solidcraft-cli"))

    def test_a_failed_export_says_so_in_plain_words(self):
        """One sentence and what to do; the traceback goes into a file beside the export."""
        trace = "Traceback (most recent call last):\n  File x\nRuntimeError: SolidCraft stopped\n"
        text, path = addin.failure({"kind": "one", "out": os.path.join(self.d, "part.sc")}, trace)
        self.assertEqual(path, os.path.join(self.d, "part.error.txt"))
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), trace)
        self.assertNotIn("Traceback", text)
        self.assertIn("RuntimeError: SolidCraft stopped", text)
        self.assertIn(path, text)
        text, path = addin.failure({"kind": "all", "folder": os.path.join(self.d, "not there")}, trace)
        self.assertIsNone(path)
        self.assertIn("did not finish", text)

    def test_the_result_in_plain_words(self):
        self.assertEqual(addin.verdict(["", "", "", "final bodies: all match Fusion"]), "Every body matches Fusion (volume and centre of mass).")
        self.assertIn("Check in SolidCraft: c/plate missing.", addin.verdict(["", "", "", "final bodies: c/plate missing"]))

    def test_a_rolled_back_timeline_is_said(self):
        tl = mock.Mock(markerPosition=2, count=5)
        tl.item = lambda i: types.SimpleNamespace(name="Fillet%d" % i)
        self.assertIn("before Fillet2", addin.marker_note(mock.Mock(timeline=tl))[0])
        tl.markerPosition = 5
        self.assertEqual(addin.marker_note(mock.Mock(timeline=tl)), [])

    def test_the_window_closed_during_the_export_comes_back_with_the_result(self):
        st = addin.Status.__new__(addin.Status)
        st.ready, st.palette = True, mock.Mock(isVisible=False)
        with mock.patch.object(addin.adsk, "doEvents", create=True):
            st.show(phase="Reading")
            self.assertFalse(st.palette.isVisible)
            st.show(phase="Done", done=True)
        self.assertTrue(st.palette.isVisible)

    def test_linked_designs_are_asked_about_in_the_commands_own_panel(self):
        """Not in a message box, which can open behind another Fusion window. No links: no panel."""
        def occ(name):
            return mock.Mock(isReferencedComponent=True, **{"documentReference.dataFile.name": name})
        for names, env, want in ((["Bolt", "Nut"], {}, True), ([], {}, False), (["Bolt"], {"F2S_OUT": "x"}, False)):
            design = mock.Mock(**{"rootComponent.allOccurrences": [occ(n) for n in names]})
            app, cmd = mock.Mock(**{"activeDocument.products.itemByProductType.return_value": design}), mock.Mock()
            with mock.patch.dict(os.environ, env):
                addin.ask_links(app, cmd)
            self.assertEqual(cmd.commandInputs.addBoolValueInput.called, want)
            if want:
                self.assertEqual(cmd.commandInputs.addBoolValueInput.call_args[0][0], "links")
                self.assertIn("Bolt, Nut", cmd.commandInputs.addTextBoxCommandInput.call_args[0][2])
        app.userInterface.messageBox.assert_not_called()

    def hanging(self, mode):
        """A solidcraft-cli that starts well and then hangs."""
        path = os.path.join(self.d, mode)
        with open(path, "w") as f:
            f.write("#!%s\n" % sys.executable + """import json, sys, time
mode = %r
for line in iter(sys.stdin.readline, ""):
    m = json.loads(line)
    if "id" not in m:
        if mode == "deaf":
            continue
    elif m["method"] == "initialize":
        r = {}
    elif m["method"] == "tools/list":
        r = {"tools": [{"name": n} for n in ("call_command", "pending")]}
        if mode == "deaf":
            print(json.dumps({"id": m["id"], "result": r}), flush=True)
            time.sleep(60)
    elif mode == "pending":
        r = {"isError": True, "content": [{"text": "still running: x"}]}
    elif mode == "import" and m["params"]["arguments"]["id"] != "file.insert_step":
        r = {"content": [{"text": json.dumps({"component": 1})}]}
    else:
        time.sleep(60)
    if "id" in m:
        print(json.dumps({"id": m["id"], "result": r}), flush=True)
""" % mode)
        os.chmod(path, 0o755)
        return path

    def test_on_windows_the_program_behind_the_cli_is_stopped_too(self):
        s = mock.Mock(spec=build.Session)
        s.p = mock.Mock(pid=4321)
        with mock.patch.object(build.os, "name", "nt"), mock.patch.object(build.subprocess, "run") as run:
            build.Session.stop(s)
        self.assertEqual(run.call_args[0][0], ["taskkill", "/T", "/F", "/PID", "4321"])
        s.p.kill.assert_called_once()

    @unittest.skipIf(os.name == "nt", "a script stands in for solidcraft-cli")
    def test_solidcraft_hangs_in_the_middle(self):
        """It is stopped after a while, also when it says it is still running for ever, or no
        longer reads what it is sent."""
        for mode, params in (("silent", {}), ("pending", {}), ("deaf", {"points": "x" * 1000000})):
            with self.subTest(mode), mock.patch.object(build, "ANSWER_SECONDS", 1):
                s, t = build.Session(self.hanging(mode), self.d), time.monotonic()
                with self.assertRaisesRegex(RuntimeError, "no answer for 1 seconds"):
                    s.execute("solid.fillet", params)
                s.close()
                self.assertLess(time.monotonic() - t, 5)
                self.assertIsNotNone(s.p.poll())

    @unittest.skipIf(os.name == "nt", "a script stands in for solidcraft-cli")
    def test_cancel_while_solidcraft_hangs(self):
        calls = []

        def idle():
            calls.append(1)
            if len(calls) > 5:
                raise addin.Cancelled()
        for mode in ("silent", "pending"):
            with self.subTest(mode):
                calls.clear()
                s, t = build.Session(self.hanging(mode), self.d), time.monotonic()
                s.idle = idle
                self.assertRaises(addin.Cancelled, s.execute, "solid.fillet", {})
                s.close()
                self.assertLess(time.monotonic() - t, 5)
                self.assertIsNotNone(s.p.poll())

    @unittest.skipIf(os.name == "nt", "a script stands in for solidcraft-cli")
    def test_cancel_and_hang_during_an_import(self):
        """What stopped the import comes through, not the failure of what is tidied up after it."""
        def cancel():
            raise addin.Cancelled()
        for idle, limit, error, text in ((cancel, 60, addin.Cancelled, ""), (None, 0.5, RuntimeError, "no answer for 0.5 seconds .file.insert_step")):
            s = build.Session(self.hanging("import"), self.d)
            s.idle, s.limit = idle, limit
            with self.assertRaisesRegex(error, text):
                s.insert_step("x.step", "x", I)
            s.close()

    def test_a_step_file_fusion_could_not_write(self):
        """Said at once, while SolidCraft's own version of the body is still there."""
        d, _ = self.exporter(["A"])
        d.exportManager.execute = lambda options: False
        with mock.patch.object(extract, "occ_transform", return_value=mock.Mock(asArray=lambda: list(I))):
            self.assertRaisesRegex(RuntimeError, "STEP", extract.export_step, d, None, ["A"], self.d)

    def run_all(self, files, convert, archive=False):
        """A project export of `files` {name: id} with Fusion and the conversion played by mocks: (summary, status, archived)."""
        app, job = mock.Mock(), {"cli": "c", "folder": self.d, "modern": True, "project": None, "skip": True, "archive": archive}
        app.data.dataProjects.count = 1
        app.data.dataProjects.item(0).name = "P"
        app.userInterface.createProgressDialog().wasCancelled = False
        fs = []
        for n, i in files.items():
            fs.append(mock.Mock(id=i))
            fs[-1].name = n
        archived = []
        with mock.patch.object(addin, "Status") as status, mock.patch.object(addin, "designs", return_value=[((), f) for f in fs]), \
                mock.patch.object(addin, "open_document", side_effect=lambda a, f: (f, True)), mock.patch.object(addin, "convert_any", side_effect=convert), \
                mock.patch.object(addin, "archive", side_effect=lambda doc, base: archived.append(doc.name) or []):
            addin.run_all(app, job)
        with open(os.path.join(self.d, "export-summary.txt"), encoding="utf-8") as f:
            return f.read(), status().show.call_args[1], archived

    def test_project_design_already_there_as_a_link(self):
        """Bolt came out with Assembly, which links it: it still gets its line and its copies."""
        def convert(app, doc, out, cli, modern, progress, done, status, title=None):
            for name in [doc.name] + (["Bolt"] if doc.name == "Assembly" else []):
                p = os.path.join(os.path.dirname(out), name + ".sc")
                done.setdefault(addin.file_key(p), "2" if name == "Bolt" else "1")
                open(p, "w").close()
            return ["", "", "0 failed", "all match"], "with history"
        text, _, archived = self.run_all({"Assembly": "1", "Bolt": "2"}, convert, archive=True)
        self.assertIn("2 with history, 0 geometry only, 0 skipped", text)
        self.assertEqual(archived, ["Assembly", "Bolt"])
        self.assertIn("2 skipped", self.run_all({"Assembly": "1", "Bolt": "2"}, convert)[0])  # the next run

    def test_cancelled_project_is_not_called_done(self):
        _, shown, _ = self.run_all({"A": "1"}, mock.Mock(side_effect=addin.Cancelled))
        self.assertTrue(shown["phase"].startswith("Cancelled"), shown["phase"])

    def exporter(self, names):
        """extract.export_step with Fusion's own part played by files that hold the component's name."""
        class Component:
            def __init__(self, name, bodies=()):
                self.name, self.bRepBodies = name, list(bodies)
        comps = {n: Component(n) for n in names}
        d = mock.Mock()
        d.allComponents = list(comps.values())
        d.rootComponent.allOccurrencesByComponent = lambda c: []
        d.exportManager.createSTEPExportOptions = lambda path, comp: (path, comp.name)

        def execute(options):
            with open(options[0], "w") as f:
                f.write(options[1])
        d.exportManager.execute = execute
        return d, comps

    def test_similar_component_names_get_their_own_file(self):
        names = ["Side-1", "Side 1", "Side_1"]
        d, _ = self.exporter(names)
        with mock.patch.object(extract, "occ_transform", return_value=mock.Mock(asArray=lambda: list(I))):
            for f in extract.export_step(d, None, names, self.d):
                with open(f["path"]) as g:
                    self.assertEqual(g.read(), f["component"])

    def test_hidden_bodies_are_hidden_again(self):
        """Also when Fusion refuses to show one of them."""
        class Body:
            isVisible, on, refuses = True, False, False
            isLightBulbOn = property(lambda self: self.on)

            @isLightBulbOn.setter
            def isLightBulbOn(self, v):
                if self.refuses:
                    raise RuntimeError("no")
                self.on = v
        d, comps = self.exporter(["A"])
        comps["A"].bRepBodies = bodies = [Body(), Body()]
        bodies[1].refuses = True
        self.assertRaises(RuntimeError, extract.export_step, d, None, ["A"], self.d)
        self.assertEqual([b.on for b in bodies], [False, False])


    def test_names_that_would_be_mixed_up(self):
        class Comp:
            name, bRepBodies = "1/4 bolt", []
        class Body:
            nativeObject, parentComponent = None, Comp

            def __init__(self, name):
                self.name = name
                Comp.bRepBodies.append(self)
        keys = [extract.body_key(b) for b in (Body("Lid"), Body("Pin"), Body("Lid"))]
        self.assertEqual(keys, ["1\u22154 bolt/Lid", "1\u22154 bolt/Pin", "1\u22154 bolt/Lid (2)"])

    def test_an_own_component_named_like_one_in_a_linked_design(self):
        """It would count as linked: never checked, and Fusion's result for it left out."""
        class Comp:
            def __init__(self, name):
                self.name, self.bRepBodies = name, []

        class Occ:
            def __init__(self, comp, linked=False, parent=None):
                self.component, self.isReferencedComponent, self.assemblyContext = comp, linked, parent
                self.fullPathName, self.isVisible, self.documentReference = comp.name, True, None
                self.transform2 = mock.Mock(asArray=lambda: list(I))
        root, own, bolt, inner = Comp("root"), Comp("Component1"), Comp("Bolt"), Comp("Component1")
        link = Occ(bolt, True)
        d = mock.Mock(rootComponent=root, allComponents=[root, own, bolt, inner])
        root.allOccurrences = [Occ(own), link, Occ(inner, parent=link)]
        self.addCleanup(extract._twins.clear)
        extract.read_twins(d)
        self.assertEqual([extract.cname(c) for c in (own, bolt, inner)], ["Component1", "Bolt", "Component1 (linked)"])
        t = translate.Translator(design([], extract.components(d)))
        self.assertEqual(t.linked_components(), {"Bolt", "Component1 (linked)"})

    def test_timeline_is_put_back(self):
        """Also when the export fails: the marker, and the groups that were collapsed."""
        class Group:
            def __init__(self, c):
                self.isCollapsed = c
        groups = [Group(True), Group(False)]
        tl = mock.Mock(markerPosition=2, count=5, timelineGroups=groups)
        tl.moveToEnd = lambda: setattr(tl, "markerPosition", 5)
        with self.assertRaises(KeyError), extract.whole_timeline(mock.Mock(timeline=tl)):
            self.assertEqual((tl.markerPosition, [g.isCollapsed for g in groups]), (5, [False, False]))
            raise KeyError
        self.assertEqual((tl.markerPosition, [g.isCollapsed for g in groups]), (2, [True, False]))

    def test_a_design_without_history_has_no_parameters(self):
        """Fusion raises when asked for them."""
        class Direct:
            designType = "direct"

            @property
            def userParameters(self):
                raise RuntimeError("3 : this is not a parametric design")
        kinds = mock.Mock(DirectDesignType="direct")
        with mock.patch.object(extract.adsk.fusion, "DesignTypes", kinds, create=True):
            self.assertEqual(extract.parameters(Direct()), [])

    def test_drift_on_a_freeform_body(self):
        """Numbers of a real guitar shaped plate: noise in SolidCraft's centre is no difference,
        a hole that is missing or in the wrong place is."""
        box = [[-125.15, -79.93, 0], [125.15, 80.01, 6]]

        def flagged(volume, centre, sc_volume, sc_centre, before=181015.87):
            s = mock.Mock(residuals={"g": (-0.2372, [0, 0, 0], before)})
            s.bodies.return_value = {"g": {"volume_mm3": sc_volume, "center_of_mass": sc_centre}}
            return build.drifted(s, {"g": {"volume": volume, "center": centre, "bbox": box}})
        c = [-0.000745, 2.505455, 2.992186]
        self.assertEqual(flagged(180463.39, c, 180463.21, [c[0] + 7.8e-4, c[1], c[2]]), [])
        self.assertEqual(flagged(180463.39, c, 180505.8, c, 180505.8), ["g"])  # 42 mm3 hole missing
        moved = 42.41 * 20 / 180463.39  # the same hole, 20 mm off
        self.assertEqual(flagged(180463.39, c, 180463.15, [c[0] + moved, c[1], c[2]], 180505.8), ["g"])


class Documents(unittest.TestCase):
    def test_a_design_fusion_loaded_hidden_was_not_open(self):
        for visible in (True, False):
            doc = mock.Mock(isVisible=visible)
            doc.dataFile.id = "bolt"
            self.assertEqual(addin.open_document(mock.Mock(documents=[doc]), mock.Mock(id="bolt")), (doc, visible))


class Commands(unittest.TestCase):
    def test_each_placement_of_a_linked_design(self):
        occ = [{"component": "Bolt", "occurrence": "Bolt:%d" % i, "linked": "Bolt", "matrix": I[:3] + [x] + I[4:]} for i, x in enumerate((0, 5, 7))]
        occ.append(dict(occ[0], component="Nut", linked="Nut", inside_linked=True))  # comes with the design it is in
        steps = [{"index": i, "name": "Bolt:%d" % i, "type": "Occurrence", "component": "Bolt", "linked": "Bolt", "after": {}} for i in (0, 1)]
        got = [(c["params"]["name"], c["params"]["translate"][0]) for c in translate.Translator(design(steps, occ)).run()
               if c["command"] == "component.insert_design"]
        self.assertEqual(got, [("Bolt", "0 mm"), ("Bolt", "50 mm"), ("Bolt", "70 mm")])
        t = translate.Translator(design(steps, occ, no_links=True))
        self.assertEqual([c for c in t.run() if c["command"] == "component.insert_design"], [])
        self.assertEqual(t.left_out, {"Bolt"})

    def test_a_thread_that_changes_nothing_costs_no_history(self):
        after = {"c/rod": {"volume": 100.0, "center": [0, 0, 0]}}
        t = translate.Translator(design([{"index": 0, "name": "E", "type": "Geometry", "after": after},
                                         {"index": 1, "name": "Thread1", "type": "ThreadFeature", "feature": {"bodies": ["c/rod"]}, "after": after}]))
        self.assertEqual([c["params"]["bodies"] for c in t.run() if c["command"] == "fusion.fallback"], [["c/rod"], []])
        self.assertIn("left out", t.notes[-1][1])

    def test_a_captured_position_moves_the_bodies(self):
        """Dragging a component and capturing its position keeps the history of its bodies."""
        before, after = {"c/rod": {"volume": 100.0, "center": [5, 5, 5]}}, {"c/rod": {"volume": 100.0, "center": [55, 5, 5]}}
        t = translate.Translator(design([{"index": 0, "name": "E", "type": "Geometry", "after": before},
                                         {"index": 1, "name": "Position1", "type": "Snapshot", "feature": {"bodies": []}, "after": after,
                                          "placements_before": {"c": I}, "placements_after": {"c": I[:3] + [5] + I[4:]}}]))
        moves = [c["params"] for c in t.run() if c["step"] == 1]
        self.assertEqual([(m["bodies"], m["translate"]) for m in moves], [(["c/rod"], ["50 mm", "0 mm", "0 mm"])])

    def test_a_twisted_sweep_comes_in_as_fusions_result(self):
        """A bar twisted about its own middle has the volume and centre of a straight one."""
        def commands(**more):
            prof = {"sketch": "A", "loops": [{"outer": True, "curves": ["C0"]}], "point": [0, 0]}
            f = dict({"operation": "new", "profiles": [prof], "path_sketch": "B", "path": ["C0"], "bodies": ["c/bar"]}, **more)
            after = {"c/bar": {"volume": 100.0, "center": [0, 0, 5]}}
            t = translate.Translator(design([{"index": 0, "name": "Sweep1", "type": "SweepFeature", "feature": f, "after": after}]))
            return [c["command"] for c in t.run() if c["step"] == 0]
        self.assertEqual(commands(), ["solid.sweep"])
        self.assertEqual(commands(twist="90 deg"), ["fusion.fallback"])

    def test_a_pattern_all_the_way_round_is_built_once(self):
        """The other way round is only another way for part of a circle."""
        def tries(angle):
            f = {"inputs": ["c/rod"], "axis": {"origin": [0, 0, 0], "dir": [0, 0, 1]}, "count": "6", "angle": angle, "bodies": []}
            t = translate.Translator(design([{"index": 0, "name": "P", "type": "CircularPatternFeature", "feature": f, "after": {}}]))
            return [c.get("tries") for c in t.run() if c["command"] == "solid.pattern.circular"]
        self.assertEqual(tries("360 deg"), [None])
        self.assertEqual(tries("90 deg")[0][0]["axis"]["dir"], [0, 0, -1])


@unittest.skipUnless(CLI, "needs solidcraft-cli")
class Geometry(unittest.TestCase):
    W, H, R = 300, 200, 2.5
    AT = (100, 60)
    refuses = ()  # steps Fusion can't export

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.d = os.path.realpath(cls.dir.name)
        s = build.Session(CLI, cls.d)
        try:
            if not s.modern:
                raise unittest.SkipTest("needs file.export_step")
            cls.step = os.path.join(cls.d, "holed.step")
            for c, p in (("sketch.create", {"plane": "XY", "name": "S"}),
                         ("sketch.line", {"points": [[0, 0], [cls.W, 0], [cls.W, cls.H], [0, cls.H]], "closed": True}),
                         ("sketch.circle.center", {"center": cls.AT, "radius": cls.R, "id": "H"}), ("sketch.finish", {}),
                         ("solid.extrude", {"sketch": "S", "profiles": [{"point": [200, 150]}], "distance": "5 mm", "operation": "new", "name": "E"})):
                ok, r = s.execute(c, p)
                assert ok, r
            s.execute("body.rename", {"body": list(s.bodies())[0], "name": "plate"})
            assert s.execute("file.export_step", {"path": cls.step})[0]
        finally:
            s.close()
        v, h = cls.W * cls.H * 5.0, math.pi * cls.R ** 2 * 5
        cls.full = {"c/plate": {"volume": v, "center": [cls.W / 2, cls.H / 2, 2.5]}}
        cls.holed = {"c/plate": {"volume": v - h, "center": [(cls.W / 2 * v - cls.AT[0] * h) / (v - h), (cls.H / 2 * v - cls.AT[1] * h) / (v - h), 2.5]}}

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def plate(self):
        return [dict(sketch(0, "S0", [[0, 0], [self.W, 0], [self.W, self.H], [0, self.H]]), after={}),
                extrude(1, "S0", ["C0", "C1", "C2", "C3"], [200, 150], "new", self.full)]

    def run_build(self, *steps, **more):
        """(report, the steps Fusion was asked for, the saved bodies' volumes)"""
        asked, out = [], os.path.join(self.d, "out.sc")

        class Exporter:
            refuses = self.refuses

            def export(self, index, components):
                if index in self.refuses:
                    raise RuntimeError("no")
                asked.append(index)
                return [{"component": c, "path": Geometry.step, "matrix": I} for c in components]
        text = "\n".join(build.build(design(self.plate() + list(steps), **more), out, CLI, exporter=Exporter()))
        s = build.Session(CLI, self.d)
        try:
            s.execute("doc.open", {"path": out})
            return text, asked, {k: b["volume_mm3"] for k, b in s.bodies().items()}
        finally:
            s.close()

    def test_small_hole_in_a_large_plate(self):
        """Less than 0.2 % of the body, and SolidCraft has no command for it."""
        text, asked, bodies = self.run_build({"index": 2, "name": "Hole1", "type": "HoleFeature", "component": "c",
                                              "feature": {"bodies": ["c/plate"]}, "after": self.holed})
        self.assertEqual(asked, [2], text)
        self.assertAlmostEqual(list(bodies.values())[0], self.holed["c/plate"]["volume"], places=2)

    def test_small_cut(self):
        """Built where Fusion has it: kept. Built elsewhere, or refused: Fusion's result."""
        for x, y, r, curves, want in ((100, 60, 2.5, ["C0"], []), (100, 66, 2.5, ["C0"], [3]), (100, 60, 2.2, ["C0"], [3]), (100, 60, 2.5, ["C9"], [3])):
            cut = extrude(3, "S2", curves, [x, y] if curves == ["C0"] else None, "cut", self.holed)
            text, asked, _ = self.run_build(dict(sketch(2, "S2", [], (x, y, r)), after=self.full), cut)
            self.assertEqual(asked, want, text)
            self.assertIn("all match Fusion", text)

    def test_small_step_that_could_not_be_read_or_translated(self):
        """What it did is known: Fusion's result."""
        for broken in ({"error": "RuntimeError: x"}, {"feature": {}}, {"type": None, "error": "RuntimeError: x"}):
            text, asked, _ = self.run_build(dict({"index": 2, "name": "E9", "type": "ExtrudeFeature", "component": "c", "after": self.holed}, **broken))
            self.assertEqual(asked, [2], text)

    def test_small_step_fusion_could_not_export(self):
        """The hole is missing, far within what the last check allows: not called a match."""
        hole = {"index": 2, "name": "Hole1", "type": "HoleFeature", "component": "c", "feature": {"bodies": ["c/plate"]}, "after": self.holed}
        with mock.patch.object(Geometry, "refuses", (2,)):
            text, _, _ = self.run_build(hole)
            self.assertNotIn("all match Fusion", text)
            self.assertIn("final bodies: plate is not quite Fusion's since Hole1", text)
            # a later step brings the whole body in
            moved = {"c/plate": dict(self.holed["c/plate"], volume=self.holed["c/plate"]["volume"] * 0.9)}
            text, asked, _ = self.run_build(dict(hole, after=moved), dict(hole, index=3, name="Hole2"))
            self.assertEqual(asked, [3], text)
            self.assertIn("all match Fusion", text)

    def test_one_hole_of_many_missing(self):
        """In the middle of a plate around the origin, where it doesn't move the centre: 2.4 % of what the step cut."""
        at = [(12.5 + 25 * i, 20 + 40 * j) for i in range(-5, 5) for j in range(-2, 2)]
        h, v = math.pi * self.R ** 2 * 5, self.W * self.H * 5.0
        x, y = self.W / 2, self.H / 2
        asked = []

        class Exporter:
            def export(self, index, components):
                asked.append(index)
                raise RuntimeError("no")
        for holes, want in ((40, []), (41, [3])):
            asked.clear()
            circles = sketch(2, "S2", [], (0, 0, self.R))
            flags = circles["sketch"]["curves"][0]
            circles["sketch"].update(points=[{"id": "P%d" % i, "at": p, "fixed": False, "ref": False} for i, p in enumerate(at)],
                                     curves=[dict(flags, id="C%d" % i, center="P%d" % i) for i in range(len(at))])
            full = {"c/plate": {"volume": v, "center": [0, 0, 2.5]}}
            cut = extrude(3, "S2", ["C0"], at[0], "cut", {"c/plate": {"volume": v - holes * h, "center": [0, 0, 2.5]}})
            cut["feature"]["profiles"] = [{"sketch": "S2", "loops": [{"outer": True, "curves": ["C%d" % i]}], "point": p} for i, p in enumerate(at)]
            text = "\n".join(build.build(design([dict(sketch(0, "S0", [[-x, -y], [x, -y], [x, y], [-x, y]]), after={}),
                                                 extrude(1, "S0", ["C0", "C1", "C2", "C3"], [0, 0], "new", full), dict(circles, after=full), cut]),
                                         os.path.join(self.d, "many.sc"), CLI, exporter=Exporter()))
            self.assertIn(" 0 failed", text)
            self.assertEqual(asked, want, text)

    def test_a_surface_body_comes_in_once_and_is_checked_by_its_area(self):
        """It has no volume to compare. Fusion's result of it came in again at every later step."""
        s = build.Session(CLI, self.d)
        step = os.path.join(self.d, "skin.step")
        try:
            for z in (20, 30):
                for c, p in (("sketch.create", {"plane": {"origin": [0, 0, z], "x_dir": [1, 0, 0], "y_dir": [0, 1, 0]}, "name": "L%d" % z}),
                             ("sketch.line", {"points": [[0, 0], [20, 0]], "ids": ["C0"]}), ("sketch.finish", {})):
                    assert s.execute(c, p)[0]
            ok, r = s.execute("surface.loft", {"sections": [{"sketch": "L20", "curves": ["C0"]}, {"sketch": "L30", "curves": ["C0"]}]})
            assert ok, r
            s.execute("body.rename", {"body": r["created_bodies"][0], "name": "skin"})
            assert s.execute("file.export_step", {"path": step})[0]
        finally:
            s.close()
        for area, match in ((200.0, True), (260.0, False)):
            both = dict(self.full, **{"c/skin": {"volume": 0.0, "area": area}})
            steps = [{"index": 2, "name": "Patch1", "type": "PatchFeature", "component": "c", "feature": {}, "after": both}]
            steps += [dict(sketch(i, "S%d" % i, [[0, 0], [10, 0], [10, 10]]), after=both) for i in (3, 4)]
            with mock.patch.object(Geometry, "step", step):
                text, asked, bodies = self.run_build(*steps)
            self.assertIn("skin", bodies)
            if match:
                self.assertEqual(asked, [2], text)
                self.assertIn("all match Fusion", text)
            else:
                self.assertEqual(asked, [2], text)  # Fusion's own, measured otherwise: said, not brought in again and again
                self.assertIn("skin can't be checked, SolidCraft measures Fusion's own surface 23% off", text)

    def test_unreadable_last_step_is_not_called_a_match(self):
        text, _, _ = self.run_build({"index": 2, "name": "E9", "type": "ExtrudeFeature", "error": "RuntimeError: x"})
        self.assertNotIn("all match Fusion", text)

    def test_a_design_that_could_not_be_saved(self):
        with mock.patch.object(build.Session, "save", return_value=(False, "disk full")):
            self.assertRaisesRegex(RuntimeError, "disk full", self.run_build)

    def test_a_chamfer_built_the_wrong_way_round(self):
        """Its two distances swapped move the plate's centre by a thousandth of a millimetre, which
        the check after the step allows: the way nearest Fusion's is kept."""
        edge, sizes = [self.W, self.H / 2, 5], {"distance": "1 mm", "distance2": "3 mm"}
        s, truth = build.Session(CLI, self.d), {}
        try:
            for c, p in (("sketch.create", {"plane": "XY", "name": "S"}),
                         ("sketch.line", {"points": [[0, 0], [self.W, 0], [self.W, self.H], [0, self.H]], "closed": True}), ("sketch.finish", {}),
                         ("solid.extrude", {"sketch": "S", "profiles": [{"point": [200, 150]}], "distance": "5 mm", "operation": "new"})):
                ok, r = s.execute(c, p)
                assert ok, r
            for flip in (False, True):
                ok, r = s.execute("solid.chamfer", dict(sizes, edges=[edge], body=list(s.bodies())[0], flip=flip))
                assert ok, r
                b = list(s.bodies().values())[0]
                truth[flip] = {"volume": b["volume_mm3"], "center": b["center_of_mass"]}
                s.undo()
        finally:
            s.close()
        self.assertGreater(math.dist(truth[False]["center"], truth[True]["center"]), 5e-4)
        for flip in (False, True):
            chamfer = {"index": 2, "name": "Chamfer1", "type": "ChamferFeature", "component": "c", "after": {"c/plate": truth[flip]},
                       "feature": {"bodies": ["c/plate"], "sets": [{"kind": "TwoDistancesChamferEdgeSet", "edges": [edge], "edge_bodies": ["c/plate"],
                                                                    "distanceOne": "1 mm", "distanceTwo": "3 mm"}]}}
            text = "\n".join(build.build(design(self.plate() + [chamfer]), os.path.join(self.d, "out.sc"), CLI))
            self.assertIn(" 0 failed", text)
            s = build.Session(CLI, self.d)
            try:
                s.execute("doc.open", {"path": os.path.join(self.d, "out.sc")})
                got = list(s.bodies().values())[0]["center_of_mass"]
            finally:
                s.close()
            self.assertLess(math.dist(got, truth[flip]["center"]), 1e-5, text)

    def test_a_copy_that_is_missing_is_not_called_a_match(self):
        occ = [{"component": "c", "occurrence": "c:1", "matrix": I}, {"component": "c", "occurrence": "c:2", "matrix": I[:3] + [50] + I[4:]}]
        text, _, bodies = self.run_build(occurrences=occ)
        self.assertIn("all match Fusion", text)
        self.assertEqual(len(bodies), 2)
        real = build.Session.execute
        with mock.patch.object(build.Session, "execute", lambda s, c, p: (False, "no") if c == "occurrence.copy" else real(s, c, p)):
            text, _, bodies = self.run_build(occurrences=occ)
        self.assertEqual(len(bodies), 1)
        self.assertIn("final bodies: a copy of c is missing or not in its place", text)

        def silent(s, c, p):  # the copy is made, but SolidCraft doesn't say which placement it is
            ok, r = real(s, c, p)
            return (ok, {k: v for k, v in r.items() if k != "occurrence"}) if c == "occurrence.copy" else (ok, r)
        with mock.patch.object(build.Session, "execute", silent):
            text, _, bodies = self.run_build(occurrences=occ)
        self.assertIn("final bodies: a copy of c is missing or not in its place", text)

    def test_a_small_change_by_a_step_fusion_does_not_show(self):
        """A step Fusion's API gives no feature for, which changes less than 0.2 % of a body."""
        for kind in ("NoneType", "Occurrence"):
            text, asked, bodies = self.run_build({"index": 2, "name": "Emboss1", "type": kind, "component": "c", "after": self.holed})
            self.assertEqual(asked, [2], text)
            self.assertIn("FUSION RESULT (no history) step 2 Emboss1", text)
            self.assertAlmostEqual(list(bodies.values())[0], self.holed["c/plate"]["volume"], places=2)

    def test_a_joint_on_a_linked_design_is_no_failure(self):
        moved = I[:3] + [50] + I[4:]
        joint = {"index": 2, "name": "Rigid1", "type": "Joint", "feature": {"bodies": []}, "placements_before": {"Plate": I}, "placements_after": {"Plate": moved}}
        text, bodies = self.linked([moved], name="joint.sc", extra=joint)
        self.assertIn(" 0 failed", text)
        self.assertIn("all match Fusion", text)
        self.assertNotIn("Rigid1", text)
        self.assertEqual(sorted(round(b["center_of_mass"][0]) for b in bodies.values()), [-15, 150, 650])

    def linked(self, matrices, exporter=None, name="both.sc", make=True, extra=None, **more):
        """A design with its own plate and one placement of a linked one per matrix: (report, bodies of the saved file)."""
        self.run_build()
        if os.path.exists(os.path.join(self.d, "Plate.sc")):
            os.remove(os.path.join(self.d, "Plate.sc"))
        if make:
            shutil.copy(os.path.join(self.d, "out.sc"), os.path.join(self.d, "Plate.sc"))
        occ = [{"component": "Plate", "occurrence": "Plate:%d" % i, "linked": "Plate", "matrix": m} for i, m in enumerate(matrices)]
        own = [dict(sketch(0, "S0", [[0, 0], [self.W, 0], [self.W, self.H], [0, self.H]]), after={}),
               extrude(1, "S0", ["C0", "C1", "C2", "C3"], [200, 150], "new", self.full)]
        after = dict(self.full, **{"Plate/plate": {"volume": 1.0, "center": [0, 0, 0]}})
        steps = own + [{"index": 2 + i, "name": "Plate:%d" % i, "type": "Occurrence", "component": "Plate", "linked": "Plate", "after": after} for i in range(len(occ))]
        if extra:  # a step that moves the linked design
            steps[-1]["after"] = dict(self.full, **{"Plate/plate": {"volume": 1.0, "center": [-500, 0, 0]}})
            steps.append(dict(extra, index=len(steps), after=after))
        # and a step after them, so that they are checked
        n = len(steps)
        after = dict(after, **{"c/late": {"volume": 500.0, "center": [-15, 5, 2.5]}})
        steps += [dict(sketch(n, "S9", [[-20, 0], [-10, 0], [-10, 10], [-20, 10]]), after=steps[-1]["after"]),
                  extrude(n + 1, "S9", ["C0", "C1", "C2", "C3"], [-15, 5], "new", after)]
        text = "\n".join(build.build(design(steps, occ, **more), os.path.join(self.d, name), CLI, exporter=exporter))
        s = build.Session(CLI, self.d)
        try:
            s.execute("doc.open", {"path": os.path.join(self.d, name)})
            return text, s.bodies()
        finally:
            s.close()

    def test_linked_designs_stay_and_are_in_their_place(self):
        """One moved, one also turned a quarter about z: beside the design's own bodies, which Fusion checks."""
        class Exporter:
            def export(self, index, components):
                raise AssertionError("nothing to bring in")
        turned = [0, -1, 0, 100, 1, 0, 0, 0, 0, 0, 1, 7, 0, 0, 0, 1]  # cm
        text, bodies = self.linked([I[:3] + [50] + I[4:], turned], Exporter())
        self.assertIn(" 0 failed, 0 optional dropped, 0 steps", text)
        self.assertIn("all match Fusion", text)
        centres = sorted([round(x, 3) for x in b["center_of_mass"]] for b in bodies.values())
        self.assertEqual(centres, [[-15, 5, 2.5], [150, 100, 2.5], [650, 100, 2.5], [900, 150, 72.5]])

    def test_linked_designs_left_out_by_choice(self):
        text, bodies = self.linked([I], name="without.sc", no_links=True)
        self.assertIn(" 0 failed", text)
        self.assertIn("final bodies: linked design Plate left out, as chosen", text)
        self.assertEqual(len(bodies), 2)  # its own two, no linked plate

    def test_a_missing_linked_design_is_not_called_a_match(self):
        text, _ = self.linked([I], name="missing.sc", make=False)
        self.assertNotIn("all match Fusion", text)


if __name__ == "__main__":
    unittest.main()
