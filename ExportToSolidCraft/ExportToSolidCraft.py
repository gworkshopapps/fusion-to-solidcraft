"""Export to SolidCraft: two buttons in Fusion (Utilities > Add-Ins). Export to SolidCraft turns
the open design into a SolidCraft design with its history; Export Project to SolidCraft does the
same for every design of a project."""

import adsk.core
import adsk.fusion
import contextlib
import json
import os
import platform
import shutil
import subprocess
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

CMD_ID = "ExportToSolidCraftCmd"
CMD_ALL_ID = "ExportProjectToSolidCraftCmd"
EVENT_ID = "ExportToSolidCraftJob"
PALETTE_ID = "ExportToSolidCraftStatus"
ALL_PROJECTS = "All projects"
SOLIDCRAFT_URL = "https://github.com/tangency-labs/solidcraft"
ISSUES_URL = "https://github.com/gworkshopapps/fusion-to-solidcraft/issues"
SETTINGS = os.path.join(os.path.expanduser("~"), ".fusion2solidcraft.json")
_handlers = []
_jobs = []
_status = [None]
_event = [None]


class Cancelled(Exception):
    pass


def settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_settings(s):
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=1)


def find_cli(ui):
    """(solidcraft-cli, whether it is a modern one): remembered, next to an installed SolidCraft,
    or picked once. Only one that answers is taken."""
    import build
    s = settings()
    exe = "solidcraft-cli.exe" if os.name == "nt" else "solidcraft-cli"
    candidates = [s.get("cli"),
                  shutil.which("solidcraft-cli"),
                  "/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli",
                  os.path.expanduser("~/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli"),
                  "/opt/homebrew/bin/solidcraft-cli",
                  "/usr/local/bin/solidcraft-cli",
                  os.path.expanduser("~/.local/bin/solidcraft-cli"),
                  os.path.expanduser("~/.cargo/bin/solidcraft-cli")]
    local = os.environ.get("LOCALAPPDATA")
    for root in (os.environ.get("ProgramFiles"), local and os.path.join(local, "Programs"), local):
        if root:
            candidates.append(os.path.join(root, "SolidCraft", exe))
    for c in candidates:
        if c and os.path.isfile(c):
            try:
                return c, build.probe(c)[1]
            except Exception:
                pass
    if ui.messageBox("The export needs SolidCraft, and it was not found on this computer.\n\n"
                     "Install it from %s and click Export again.\n\n"
                     "If it is installed already, click OK and show where it is." % SOLIDCRAFT_URL, "Export to SolidCraft",
                     adsk.core.MessageBoxButtonTypes.OKCancelButtonType) != adsk.core.DialogResults.DialogOK:
        return None, False
    dlg = ui.createFileDialog()
    dlg.title = "Where is SolidCraft?"
    if dlg.showOpen() != adsk.core.DialogResults.DialogOK:
        return None, False
    cli = cli_of(dlg.filename)
    try:
        modern = build.probe(cli)[1]
    except Exception:
        ui.messageBox("This is not a working SolidCraft:\n%s\n\nPick the SolidCraft program itself, or the "
                      "solidcraft-cli that comes with it." % dlg.filename, "Export to SolidCraft")
        return None, False
    s["cli"] = cli
    save_settings(s)
    return cli, modern


def cli_of(path):
    """solidcraft-cli for what the person picked: itself, or the one in the SolidCraft they picked."""
    exe = "solidcraft-cli.exe" if os.name == "nt" else "solidcraft-cli"
    if path.rstrip("/").endswith(".app"):
        return os.path.join(path, "Contents", "MacOS", exe)
    if os.path.basename(path).lower() in ("solidcraft", "solidcraft.exe"):
        return os.path.join(os.path.dirname(path), exe)
    return path


def find_app(cli):
    """The SolidCraft application that goes with this solidcraft-cli."""
    d = os.path.dirname(os.path.realpath(cli))
    if ".app/Contents/MacOS" in d:
        return d[:d.index(".app/") + 4]
    for c in ("SolidCraft.exe", "solidcraft.exe", "solidcraft"):
        if os.path.isfile(os.path.join(d, c)):
            return os.path.join(d, c)
    return "/Applications/SolidCraft.app" if os.path.isdir("/Applications/SolidCraft.app") else None


def open_in_solidcraft(cli, out):
    appl = find_app(cli)
    if platform.system() == "Darwin":
        if appl and appl.endswith(".app"):
            subprocess.Popen(["open", "-a", appl, out])
        elif appl:
            subprocess.Popen([appl, out], start_new_session=True)
        else:
            subprocess.Popen(["open", out])
    elif appl:
        subprocess.Popen([appl, out])
    elif os.name == "nt":
        os.startfile(out)
    else:
        subprocess.Popen(["xdg-open", out])


def show_file(path):
    """A text file in the system's editor."""
    if platform.system() == "Darwin":
        subprocess.Popen(["open", "-t", path])
    elif os.name == "nt":
        subprocess.Popen(["notepad", path])
    else:
        subprocess.Popen(["xdg-open", path])


def reveal(path):
    path = os.path.normpath(path)  # Explorer takes no forward slashes
    if platform.system() == "Darwin":
        subprocess.Popen(["open", path] if os.path.isdir(path) else ["open", "-R", path])
    elif os.name != "nt":
        subprocess.Popen(["xdg-open", path if os.path.isdir(path) else os.path.dirname(path)])
    elif os.path.isdir(path):
        subprocess.Popen(["explorer", path])
    else:
        subprocess.Popen(["explorer", "/select,", path])


class StatusHandler(adsk.core.HTMLEventHandler):
    def notify(self, args):
        a = adsk.core.HTMLEventArgs.cast(args)
        st = _status[0]
        try:
            if st is None:
                pass
            elif a.action == "ready":
                st.ready = True
            elif a.action == "open" and st.out:
                open_in_solidcraft(st.cli, st.out)
            elif a.action == "report" and st.report:
                show_file(st.report)
            elif a.action == "folder" and st.folder:
                reveal(st.out or st.folder)
            a.returnData = "OK"
        except Exception:
            a.returnData = traceback.format_exc()


class Status:
    """The status window: what the export is doing, what came in as Fusion's result, and at the
    end buttons to open the result. It stays open after the export."""

    def __init__(self, ui, cli):
        self.ui, self.cli, self.ready = ui, cli, False
        self.out = self.report = self.folder = None
        self.seen, self.fusion, self.failed = set(), 0, 0
        _status[0] = self
        pal = ui.palettes.itemById(PALETTE_ID)
        if pal:
            self.ready = True
        else:
            # Forward slashes: Fusion on Windows refuses the page's path with backslashes.
            pal = ui.palettes.add(PALETTE_ID, "Export to SolidCraft", os.path.join(HERE, "status.html").replace("\\", "/"),
                                  True, True, True, 380, 520)
            pal.dockingState = adsk.core.PaletteDockingStates.PaletteDockStateFloating
            h = StatusHandler()
            pal.incomingFromHTML.add(h)
            _handlers.append(h)
        self.palette = pal
        pal.isVisible = True
        import time
        t = time.time()
        while not self.ready and time.time() - t < 5:  # the page loads in the background
            adsk.doEvents()
            time.sleep(0.02)
        self.ready = True  # if it never said so, send anyway
        self.show(reset=True)

    def show(self, **m):
        if m.get("done"):
            try:  # closed while the export ran: the result and its buttons are in it
                self.palette.isVisible = True
            except Exception:
                pass
        if self.ready:
            try:
                self.palette.sendInfoToHTML("show", json.dumps(m))
            except Exception:
                pass
        adsk.doEvents()

    def line(self, kind, text):
        if kind == "fusion":
            self.fusion += 1
        elif kind == "failed":
            self.failed += 1
        self.show(lines=[[kind, text]], fusion=self.fusion, failed=self.failed,
                  kept=max(len(self.seen) - self.fusion, 0))


class Exporter:
    """Fusion's own result of a step, for steps SolidCraft can't rebuild the same. `final`: the
    design as it is now, whatever the step (a design brought over without its history)."""

    def __init__(self, design, folder, final=False):
        self.design, self.folder, self.final = design, folder, final

    def export(self, index, components):
        import extract
        return extract.export_step(self.design, None if self.final else index, components, self.folder)


def open_document(app, data_file):
    """(document, whether the person had it open already) for a design in Fusion's data panel.
    Fusion also loads linked designs, hidden, with the assembly that uses them."""
    for d in app.documents:
        try:
            if d.dataFile and d.dataFile.id == data_file.id:
                return d, d.isVisible
        except Exception:
            pass
    return app.documents.open(data_file, True), False


def file_key(path):
    """The same for two paths that are one file on a disk that ignores case."""
    return os.path.normpath(path).lower()


def own_path(out, file_id, done):
    """`out`, numbered when another design has that file in this run: Fusion allows the same name
    twice in a folder."""
    base, ext = os.path.splitext(out)
    n = 1
    while done.get(file_key(out), file_id) != file_id:
        n += 1
        out = "%s (%d)%s" % (base, n, ext)
    done[file_key(out)] = file_id
    return out


def work_folder(base):
    """A new folder for the working files: one that is there already may be the person's own."""
    n = 1
    while True:
        work = base + (".fusion" if n == 1 else ".fusion-%d" % n)
        try:
            os.makedirs(work)
            return work
        except FileExistsError:
            n += 1


def linked_names(design):
    """The names of the designs this one links."""
    names = set()
    for occ in design.rootComponent.allOccurrences:
        try:
            if occ.isReferencedComponent and occ.documentReference:
                names.add(occ.documentReference.dataFile.name)
        except Exception:  # a link Fusion can't follow
            pass
    return sorted(names)


def marker_note(design):
    """What the report says when the person had rolled the timeline back."""
    try:
        tl = design.timeline
        if tl.markerPosition < tl.count:
            return ["the timeline was rolled back to before %s: all its steps are exported, also the ones after the marker" % tl.item(tl.markerPosition).name]
    except Exception:  # a note less, the export itself is the same
        pass
    return []


def verdict(report):
    """The report's line on the final bodies, in plain words for the status window."""
    line = report[3][len("final bodies: "):]
    if line == "all match Fusion":
        return "Every body matches Fusion (volume and centre of mass)."
    return "Not everything matches Fusion. Check in SolidCraft: %s.\nThe report has the details." % line


def failure(job, text):
    """(sentence for the person, file with the details or None) for an export that raised `text`."""
    base = os.path.splitext(job["out"])[0] if job["kind"] == "one" else os.path.join(job["folder"], "export")
    path = base + ".error.txt"
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        path = None
    return ("The export did not finish:\n%s\n\nYour Fusion design was only read, nothing in it was saved.\n\n"
            "%sIf it happens again, please report it at %s"
            % (text.strip().splitlines()[-1], "The details are in %s\n" % path if path else "", ISSUES_URL)), path


def convert(app, doc, out, cli, modern, progress, done, status, history=True, title=None, links=True):
    """Convert one document (its linked designs first, unless `links` is off) to `out`; returns the report lines.
    `done`: file -> id of the Fusion design it is of, for the files of this run."""
    import extract
    import build
    if app.activeDocument != doc:
        doc.activate()
    design = adsk.fusion.Design.cast(doc.products.itemByProductType("DesignProductType"))
    folder, ext = os.path.dirname(out), os.path.splitext(out)[1]
    notes = marker_note(design) if history else []
    # Linked designs become SolidCraft designs next to this one, linked the same way.
    for occ in design.rootComponent.allOccurrences if links else ():
        if occ.isReferencedComponent and occ.documentReference:
            name = occ.documentReference.dataFile.name
            target = os.path.join(folder, build.file_name(name) + ext)
            key, file_id = file_key(target), occ.documentReference.dataFile.id
            fresh = key not in done
            if fresh:
                done[key] = file_id
                if os.path.exists(target):
                    done["old", key] = True
            if done[key] != file_id:
                notes.append("linked design %s: %s is of another design with that name, so the wrong one is linked" % (name, os.path.basename(target)))
            elif ("old", key) in done:
                notes.append("linked design %s: linked to the %s that was already there, which may be older than Fusion's" % (name, os.path.basename(target)))
            if not fresh or ("old", key) in done:
                continue
            sub, was_open = open_document(app, occ.documentReference.dataFile)
            try:
                convert_any(app, sub, target, cli, modern, progress, done, status)
            finally:
                doc.activate()
                if not was_open:
                    sub.close(False)
    # The steps keep these numbers until their results have been exported too.
    with extract.whole_timeline(design) if history else contextlib.nullcontext():
        title = title or doc.name
        count = max(design.timeline.count, 1) if history else 1
        status.seen, status.fusion, status.failed = set(), 0, 0
        status.show(title=title, phase="Reading the timeline…" if history else "Reading the bodies…",
                    value=0, max=1, kept="–", fusion=0, failed=0)
        progress.maximumValue = count

        def on_step(i, name):
            progress.message = "%s: reading step %d of %d" % (title, i + 1, count)
            progress.progressValue = i
            status.show(phase="Reading step %d of %d: %s" % (i + 1, count, name), value=i, max=2 * count)
            if progress.wasCancelled:
                raise Cancelled()

        data = extract.read_design(design, doc.name, on_step=on_step, history=history)
        data["notes"] = data.get("notes", []) + list(dict.fromkeys(notes))
        if not links:
            data["no_links"] = True
        for m in data["notes"]:
            status.line("note", m)
        for st in data["steps"]:
            if st.get("error"):
                status.line("note", "%s: couldn't read it (%s)" % (st["name"], st["error"]))
        # What Fusion says and its own results of single steps are only needed while building.
        work = work_folder(os.path.splitext(out)[0])
        with open(os.path.join(work, "design.json"), "w", encoding="utf-8") as f:
            json.dump(data, f)
        progress.message = "%s: building in SolidCraft…" % title
        status.show(phase="Building in SolidCraft…")

        def idle():
            adsk.doEvents()
            if progress.wasCancelled:
                raise Cancelled()

        def tick(i, n, name):
            if name:
                status.seen.add(name)
            if i % 10 == 0:
                progress.maximumValue = max(n, 1)
                progress.progressValue = i
                progress.message = "%s: building in SolidCraft (%d of %d)" % (title, i, n)
                status.show(phase="Building in SolidCraft: %s" % (name or "finishing"), value=count + count * i / max(n, 1),
                            max=2 * count, kept=max(len(status.seen) - status.fusion, 0))
                if progress.wasCancelled:
                    raise Cancelled()

        try:
            report = build.build(data, out, cli, exporter=Exporter(design, work, final=not history), tick=tick, event=status.line, idle=idle)
        finally:
            if modern and not settings().get("keep_working_files"):
                shutil.rmtree(work, ignore_errors=True)
        status.show(value=1, max=1, kept=max(len(status.seen) - status.fusion, 0))
        return report


def convert_any(app, doc, out, cli, modern, progress, done, status, title=None, links=True):
    """(report, how): with its history where the design has one and it converts, else its
    geometry only."""
    design = adsk.fusion.Design.cast(doc.products.itemByProductType("DesignProductType"))
    if design is None:
        raise RuntimeError("not a design")
    why = "it has no timeline (direct modelling)"
    if design.designType == adsk.fusion.DesignTypes.ParametricDesignType:
        try:
            return convert(app, doc, out, cli, modern, progress, done, status, title=title, links=links), "with history"
        except Cancelled:
            raise
        except Exception:
            why = "its history could not be converted (%s)" % traceback.format_exc().strip().splitlines()[-1]
    status.line("note", "Geometry only: " + why)
    report = convert(app, doc, out, cli, modern, progress, done, status, history=False, title=title, links=links)
    note = "NOTE geometry only: " + why
    with open(os.path.splitext(out)[0] + ".report.txt", "a", encoding="utf-8") as f:
        f.write(note + "\n")
    return report + [note], "geometry only"


def start_one(app, out=None, links=True):
    """Export the open design: ask where to (unless `out` says), then run outside the command.
    `links`: the person's answer on linked designs (see CreatedHandler)."""
    ui = app.userInterface
    doc = app.activeDocument
    design = adsk.fusion.Design.cast(doc.products.itemByProductType("DesignProductType")) if doc else None
    if design is None:
        ui.messageBox("Open a design first.")
        return
    cli, modern = find_cli(ui)
    if not cli:
        return
    import build
    ext = ".sc" if modern else ".solidcraft"
    if out is None:
        dlg = ui.createFileDialog()
        dlg.title = "Export to SolidCraft"
        dlg.filter = "SolidCraft design (*%s)" % ext
        dlg.initialFilename = build.file_name(doc.name) + ext
        s = settings()
        if s.get("folder") and os.path.isdir(s["folder"]):
            dlg.initialDirectory = s["folder"]
        if dlg.showSave() != adsk.core.DialogResults.DialogOK:
            return
        out = dlg.filename
        if not out.endswith((".sc", ".solidcraft")):
            out += ext
        s["folder"] = os.path.dirname(out)
        save_settings(s)
    _jobs.append({"kind": "one", "out": out, "cli": cli, "modern": modern, "links": links})
    app.fireCustomEvent(EVENT_ID, "")


def run_one(app, job):
    ui = app.userInterface
    doc = app.activeDocument
    status = Status(ui, job["cli"])
    progress = ui.createProgressDialog()
    progress.isCancelButtonShown = True
    progress.show("Export to SolidCraft", "Starting…", 0, 1, 0)
    try:
        done = {file_key(job["out"]): doc.dataFile.id if doc.dataFile else None}
    except Exception:  # never saved
        done = {file_key(job["out"]): None}
    try:
        report, how = convert_any(app, doc, job["out"], job["cli"], job["modern"], progress, done, status, links=job.get("links", True))
    finally:
        progress.hide()
    out = job["out"]
    status.out, status.folder, status.report = out, os.path.dirname(out), os.path.splitext(out)[0] + ".report.txt"
    status.show(title=doc.name, phase="Done (%s). Saved to %s" % (how, out),
                summary=verdict(report), done=True, buttons=["open", "report", "folder"])


def designs(project):
    """Every design of a project in Fusion's data panel: [(folder names, DataFile)]."""
    found = []

    def walk(folder, path):
        for i in range(folder.dataFiles.count):
            f = folder.dataFiles.item(i)
            if f.fileExtension == "f3d":
                found.append((path, f))
        for i in range(folder.dataFolders.count):
            sub = folder.dataFolders.item(i)
            walk(sub, path + (sub.name,))

    walk(project.rootFolder, ())
    return found


def archive(doc, base):
    """Fusion's own archive and a STEP of the whole design beside the SolidCraft one; the
    names of what could not be written."""
    design = adsk.fusion.Design.cast(doc.products.itemByProductType("DesignProductType"))
    em = design.exportManager
    missed = []
    for ext, options in ((".f3d", em.createFusionArchiveExportOptions), (".step", em.createSTEPExportOptions)):
        try:
            if not em.execute(options(base + ext, design.rootComponent)):
                missed.append(ext)
        except Exception:
            missed.append(ext)
    return missed


def run_all(app, job):
    """Every design of a project (or of all projects), each opened, exported and closed again
    without saving, into folders that mirror Fusion's. One line per design goes to
    export-summary.txt, written as it goes."""
    import build
    ui = app.userInterface
    cli, root = job["cli"], job["folder"]
    ext = ".sc" if job["modern"] else ".solidcraft"
    status = Status(ui, cli)
    status.folder = root
    status.report = summary = os.path.join(root, "export-summary.txt")
    progress = ui.createProgressDialog()
    progress.isCancelButtonShown = True
    progress.show("Export Project to SolidCraft", "Listing designs…", 0, 1, 0)
    cancelled = False
    lines, counts = [], {"with history": 0, "geometry only": 0, "skipped": 0, "failed": 0}

    def write():
        head = "%d with history, %d geometry only, %d skipped, %d failed" % (
            counts["with history"], counts["geometry only"], counts["skipped"], counts["failed"])
        with open(summary, "w", encoding="utf-8") as f:
            f.write("\n".join([head, ""] + lines) + "\n")
        return head

    try:
        todo, done = [], {}
        for i in range(app.data.dataProjects.count):
            p = app.data.dataProjects.item(i)
            if job["project"] in (None, p.name):
                status.show(title="Export Project to SolidCraft", phase="Listing %s…" % p.name)
                todo += [(p.name, path, f) for path, f in designs(p)]
        todo = todo[:job.get("limit")]  # a trial run of the first few
        for n, (project, path, f) in enumerate(todo):
            if progress.wasCancelled:
                cancelled = True
                break
            label = "/".join((project,) + path + (f.name,))
            folder = os.path.join(root, *[build.file_name(x) for x in (project,) + path])
            known = set(done)
            out = own_path(os.path.join(folder, build.file_name(f.name) + ext), f.id, done)
            # One that this run made because another design links it still gets its line and its copies.
            fresh = file_key(out) in known and ("old", file_key(out)) not in done
            if job["skip"] and os.path.exists(out) and not fresh:
                counts["skipped"] += 1
                lines.append("skipped (already exported): " + label)
                continue
            title = "%d of %d: %s" % (n + 1, len(todo), f.name)
            status.show(title=title, phase="Opening…", lines=[["note", title]])
            doc = was_open = None
            try:
                os.makedirs(folder, exist_ok=True)
                doc, was_open = open_document(app, f)
                report, how = convert_any(app, doc, out, cli, job["modern"], progress, done, status, title=title)
                missed = archive(doc, os.path.splitext(out)[0]) if job["archive"] else []
                counts[how] += 1
                lines.append("%s: %s | %s | %s%s" % (how, label, report[2], report[3],
                                                    " | not written: " + ", ".join(missed) if missed else ""))
            except Cancelled:
                cancelled = True
                break
            except Exception:
                counts["failed"] += 1
                lines.append("FAILED: %s | %s" % (label, traceback.format_exc().strip().splitlines()[-1]))
                status.line("failed", "%s: %s" % (f.name, traceback.format_exc().strip().splitlines()[-1]))
            finally:
                if doc is not None and not was_open:
                    try:
                        doc.close(False)  # never saved: the timeline was only read
                    except Exception:
                        pass
                write()
    finally:
        progress.hide()
    status.out = None
    status.show(title="Export Project to SolidCraft", phase=("Cancelled. What is finished is in " if cancelled else "Done. Saved to ") + root, summary=write(),
                value=1, max=1, done=True, buttons=["report", "folder"])


class JobHandler(adsk.core.CustomEventHandler):
    """The export itself, outside any command: it opens and closes documents and rolls the
    timeline, which a command's own transaction does not allow."""

    def notify(self, args):
        app = adsk.core.Application.get()
        ui = app.userInterface
        while _jobs:
            job = _jobs.pop(0)
            try:
                (run_one if job["kind"] == "one" else run_all)(app, job)
            except Cancelled:
                if _status[0]:
                    _status[0].show(phase="Cancelled.")
            except Exception:
                text, path = failure(job, traceback.format_exc())
                st = _status[0]
                if st:
                    st.out, st.report, st.folder = None, path, os.path.dirname(path) if path else None
                    st.show(phase="The export did not finish.", lines=[["failed", text.splitlines()[1]]], done=True,
                            buttons=["report", "folder"] if path else [])
                ui.messageBox(text, "Export to SolidCraft")


class ExecuteHandler(adsk.core.CommandEventHandler):
    def notify(self, args):
        app = adsk.core.Application.get()
        try:
            box = adsk.core.CommandEventArgs.cast(args).command.commandInputs.itemById("links")
            start_one(app, os.environ.pop("F2S_OUT", None), box.value if box else True)
        except Exception:
            app.userInterface.messageBox("Export to SolidCraft could not start:\n" + traceback.format_exc())


def ask_links(app, cmd):
    """A design with linked designs gets a panel with a tick box for them and an Export button.
    Fusion shows a command's own panel in front; a message box can open behind another window.
    Without inputs the command runs at once."""
    doc = app.activeDocument
    design = adsk.fusion.Design.cast(doc.products.itemByProductType("DesignProductType")) if doc else None
    names = linked_names(design) if design else []
    if not names or "F2S_OUT" in os.environ:
        return
    shown = ", ".join(names[:8]) + (" and %d more" % (len(names) - 8) if len(names) > 8 else "")
    cmd.okButtonText = "Export"
    cmd.commandInputs.addBoolValueInput("links", "Export linked designs too", True, "", True)
    cmd.commandInputs.addTextBoxCommandInput("about", "", "This design uses linked designs: %s. Each becomes its own SolidCraft "
                                             "design next to this one. Without the tick they are left out, and the report "
                                             "says so." % shown, 4, True)


class CreatedHandler(adsk.core.CommandCreatedEventHandler):
    def notify(self, args):
        cmd = adsk.core.CommandCreatedEventArgs.cast(args).command
        try:
            ask_links(adsk.core.Application.get(), cmd)
        except Exception:  # then the export runs with them, as it did before there was a question
            pass
        h = ExecuteHandler()
        cmd.execute.add(h)
        _handlers.append(h)


class AllExecuteHandler(adsk.core.CommandEventHandler):
    def notify(self, args):
        app = adsk.core.Application.get()
        ui = app.userInterface
        try:
            inputs = adsk.core.CommandEventArgs.cast(args).command.commandInputs
            project = inputs.itemById("project").selectedItem.name
            cli, modern = find_cli(ui)
            if not cli:
                return
            dlg = ui.createFolderDialog()
            dlg.title = "Folder for the SolidCraft designs"
            s = settings()
            if s.get("all_folder") and os.path.isdir(s["all_folder"]):
                dlg.initialDirectory = s["all_folder"]
            if dlg.showDialog() != adsk.core.DialogResults.DialogOK:
                return
            s["all_folder"] = dlg.folder
            save_settings(s)
            _jobs.append({"kind": "all", "folder": dlg.folder, "cli": cli, "modern": modern,
                          "project": None if project == ALL_PROJECTS else project,
                          "skip": inputs.itemById("skip").value, "archive": inputs.itemById("archive").value})
            app.fireCustomEvent(EVENT_ID, "")
        except Exception:
            ui.messageBox("Export Project to SolidCraft failed:\n" + traceback.format_exc())


class AllCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def notify(self, args):
        app = adsk.core.Application.get()
        try:
            cmd = adsk.core.CommandCreatedEventArgs.cast(args).command
            cmd.okButtonText = "Export"
            inputs = cmd.commandInputs
            dd = inputs.addDropDownCommandInput("project", "Project", adsk.core.DropDownStyles.TextListDropDownStyle)
            try:  # Fusion raises while its Data Panel is still loading the projects
                active = app.data.activeProject
            except RuntimeError:
                active = None
            try:
                names = [app.data.dataProjects.item(i).name for i in range(app.data.dataProjects.count)]
            except RuntimeError:
                names = []
            if not names:
                app.userInterface.messageBox("Fusion hasn't loaded your projects yet. Open the Data Panel, "
                                             "wait for the list, then try again.")
                return
            for name in names:
                dd.listItems.add(name, bool(active and name == active.name))
            dd.listItems.add(ALL_PROJECTS, not (active and active.name in names))
            inputs.addBoolValueInput("skip", "Skip designs already exported", True, "", True)
            inputs.addBoolValueInput("archive", "Also save .f3d and .step copies", True, "", False)
            inputs.addTextBoxCommandInput("about", "", "Each design is opened, exported with its history and closed again "
                                          "without saving. Fusion is busy until it finishes.", 3, True)
            h = AllExecuteHandler()
            cmd.execute.add(h)
            _handlers.append(h)
        except Exception:
            app.userInterface.messageBox("Export Project to SolidCraft could not start:\n" + traceback.format_exc())


BUTTONS = ((CMD_ID, "Export to SolidCraft", "Export this design to SolidCraft with its timeline as editable history.", CreatedHandler),
           (CMD_ALL_ID, "Export Project to SolidCraft", "Export every design of a project to SolidCraft, each with its history.",
            AllCreatedHandler))


def run(context):
    app = adsk.core.Application.get()
    ui = app.userInterface
    try:
        for m in ("build", "extract", "translate"):  # an updated add-in, without restarting Fusion
            sys.modules.pop(m, None)
        app.unregisterCustomEvent(EVENT_ID)
        _event[0] = app.registerCustomEvent(EVENT_ID)
        h = JobHandler()
        _event[0].add(h)
        _handlers.append(h)
        panel = ui.allToolbarPanels.itemById("SolidScriptsAddinsPanel")
        for cmd_id, label, tip, handler in BUTTONS:
            cmd = ui.commandDefinitions.itemById(cmd_id) or ui.commandDefinitions.addButtonDefinition(cmd_id, label, tip)
            h = handler()
            cmd.commandCreated.add(h)
            _handlers.append(h)
            if panel and not panel.controls.itemById(cmd_id):
                panel.controls.addCommand(cmd).isPromoted = cmd_id == CMD_ID
    except Exception:
        ui.messageBox("Export to SolidCraft could not start:\n" + traceback.format_exc())


def stop(context):
    app = adsk.core.Application.get()
    ui = app.userInterface
    app.unregisterCustomEvent(EVENT_ID)
    pal = ui.palettes.itemById(PALETTE_ID)
    if pal:
        pal.deleteMe()
    panel = ui.allToolbarPanels.itemById("SolidScriptsAddinsPanel")
    for cmd_id in (CMD_ID, CMD_ALL_ID):
        c = panel.controls.itemById(cmd_id) if panel else None
        if c:
            c.deleteMe()
        d = ui.commandDefinitions.itemById(cmd_id)
        if d:
            d.deleteMe()
