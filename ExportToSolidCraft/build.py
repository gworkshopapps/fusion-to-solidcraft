"""Build a SolidCraft design from extract.py's JSON.

    python3 build.py design.json out.solidcraft [--cli PATH]

Runs the translated commands one at a time in a headless SolidCraft session, names the bodies
as Fusion does, checks every body's volume against Fusion's after each step, and saves the
design. A report (out.report.txt) lists what was dropped, approximated or doesn't match.
"""

import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time

import translate

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CLI = os.environ.get("SOLIDCRAFT_CLI") or shutil.which("solidcraft-cli") or "solidcraft-cli"
HOLDER = "From Fusion (no history)"
START_SECONDS = 60
ANSWER_SECONDS = 600  # one command that takes longer than this is taken for a hang
REGIONS_FIRST = os.environ.get("F2S_REGIONS", "first") == "first"


class Session:
    def __init__(self, cli, folder, idle=None):
        """`idle()` is called ten times a second while SolidCraft works. What it raises (a cancel)
        stops SolidCraft."""
        self.idle = idle
        self.p = subprocess.Popen([cli, "mcp", "--headless", "--allow-path", folder], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.n = 0
        self.holder = None  # the component Fusion's results come into (see insert_step)
        # body -> (volume, centre) SolidCraft measures more than Fusion for Fusion's own result
        # of it: SolidCraft's volume of some freeform faces is off. Later steps compare changes.
        self.offsets = {}
        self.area_off = {}  # surface -> the area SolidCraft measures more than Fusion for Fusion's own result of it
        self.residuals = {}  # body -> how far SolidCraft was from Fusion after the last checked step (see drifted)
        self.linked = set()  # bodies of linked designs: theirs to check and name, never this design's
        self.limit = START_SECONDS  # another program picked as solidcraft-cli may never answer
        try:
            self.start()
        except Exception:
            self.stop()
            self.close()
            raise
        self.limit = ANSWER_SECONDS

    def stop(self):
        """End SolidCraft at once. On Windows solidcraft-cli only starts the program that does the
        work and waits for it: that one has to go too."""
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.p.pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.p.kill()

    def start(self):
        info = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "fusion2solidcraft", "version": "1"}})
        self.version = info.get("result", {}).get("serverInfo", {}).get("version", "")
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        # SolidCraft's tools were renamed along the way: `execute` became `call_command`, and
        # `save` and `undo` became the commands file.save and edit.undo.
        self.tools = {t["name"] for t in self.rpc("tools/list", {}).get("result", {}).get("tools", [])}
        if not self.tools:
            raise RuntimeError("not solidcraft-cli")

    def send(self, m):
        self.p.stdin.write(json.dumps(m) + "\n")
        self.p.stdin.flush()

    def rpc(self, method, params, since=None):
        """SolidCraft's answer. Writing and reading block for as long as SolidCraft hangs, so a
        thread does both, and Fusion stays alive meanwhile."""
        self.n += 1
        got = []

        def ask():
            try:
                self.send({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params})
                while True:
                    line = self.p.stdout.readline()
                    if not line:
                        raise RuntimeError("SolidCraft stopped")
                    m = json.loads(line)
                    if m.get("id") == self.n:
                        return got.append(m)
            except Exception as e:
                got.append(e)
        since = since or time.monotonic()
        t = threading.Thread(target=ask, daemon=True)
        t.start()
        try:
            while True:
                t.join(0.1)
                if not t.is_alive():
                    break
                self.wait(since, params.get("arguments", {}).get("id") or params.get("name") or method)
        except BaseException:
            self.stop()
            t.join(5)
            raise
        if isinstance(got[0], Exception):
            raise got[0]
        return got[0]

    def wait(self, since, what):
        """Between two looks at whether SolidCraft is done: Fusion's turn, and the time limit."""
        if self.idle:
            self.idle()
        if time.monotonic() - since > self.limit:
            raise RuntimeError("SolidCraft gave no answer for %g seconds (%s)" % (self.limit, what))

    def tool(self, name, args):
        since = time.monotonic()
        res = self.rpc("tools/call", {"name": name, "arguments": args}).get("result", {})
        text = "".join(c.get("text", "") for c in res.get("content", []))
        try:
            body = json.loads(text)
        except ValueError:
            body = text
        while isinstance(body, str) and body.startswith("still running:") and "pending" in self.tools:
            # A long step is not cancelled when its call returns early: wait for its result.
            try:
                self.wait(since, args.get("id") or name)
            except BaseException:
                self.stop()
                raise
            time.sleep(0.05)  # `pending` may answer at once
            res = self.rpc("tools/call", {"name": "pending", "arguments": {}}, since).get("result", {})
            text = "".join(c.get("text", "") for c in res.get("content", []))
            try:
                body = json.loads(text)
            except ValueError:
                body = text
            if isinstance(body, dict) and body.get("done") is False:
                body = "still running:"
        return not res.get("isError"), body

    def execute(self, command, params):
        if "execute" in self.tools:
            return self.tool("execute", {"command": command, "params": params})
        return self.tool("call_command", {"id": command, "params": params})

    def undo(self):
        if "undo" in self.tools:
            return self.tool("undo", {})[0]
        return self.execute("edit.undo", {})[0]

    def save(self, path):
        if "save" in self.tools:
            return self.tool("save", {"path": path})
        return self.execute("file.save", {"path": path, "overwrite": True})

    @property
    def modern(self):
        """SolidCraft since the tools were renamed: designs are .sc, imports come in as components."""
        return "call_command" in self.tools

    def insert_step(self, path, name, matrix):
        """Fusion's result of a step, as bodies named as in the file."""
        params = {"path": path, "name": name, "matrix": matrix, "names": "solid"}
        if not self.modern:
            return self.execute("file.insert_step", params)
        # An import is a component of its own now, placed in the active one: keep them all in
        # one component so the browser shows one entry, not one per step. `link: false` keeps
        # the geometry in the design, so the STEP file isn't needed afterwards.
        if self.holder is None:
            ok, r = self.execute("component.create", {"name": HOLDER, "parent": 0, "activate": False})
            self.holder = r.get("component", r.get("id")) if ok and isinstance(r, dict) else False
        active = self.holder not in (None, False) and self.execute("component.activate", {"component": self.holder})[0]
        got = self.execute("file.insert_step", dict(params, link=False))
        if active:
            self.execute("component.activate", {"component": 0})
        return got

    def bodies(self):
        ok, m = self.tool("measure", {})
        if not ok or not isinstance(m, dict):
            return {}
        return {b["name"]: b for b in m.get("bodies", []) if b["name"] not in self.linked}

    def close(self):
        try:
            self.p.stdin.close()
        except OSError:  # it is gone already
            pass
        try:
            self.p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.stop()
        self.p.stdout.close()


def file_name(name):
    """A design's name as a file name."""
    return "".join("_" if ch in '/\\:*?"<>|' or ord(ch) < 32 else ch for ch in name).strip(" .") or "design"


def probe(cli):
    """(version, modern) of this solidcraft-cli; modern ones save designs as .sc."""
    s = Session(cli, os.path.expanduser("~"))
    try:
        return s.version, s.modern
    finally:
        s.close()


def renamed(v, names):
    """`v` with every sketch id that SolidCraft has under another name replaced by it: a point merged
    into another one, a spline, or the several lines drawn for a spline."""
    if isinstance(v, str):
        return names.get(v, v)
    if isinstance(v, list):
        out = []
        for x in v:
            y = renamed(x, names)
            out += y if isinstance(x, str) and isinstance(y, list) else [y]
        return out
    if isinstance(v, dict):
        return {k: renamed(x, names) for k, x in v.items()}
    return v


def curve_names(v, splines):
    """A feature's parameters with the splines among its sketch curves called as SolidCraft calls
    them. `splines` is sketch name -> {our id: SolidCraft's}."""
    if isinstance(v, list):
        return [curve_names(x, splines) for x in v]
    if not isinstance(v, dict):
        return v
    v = {k: curve_names(x, splines) for k, x in v.items()}
    for sketch, key in (("sketch", "profiles"), ("path_sketch", "path")):
        names = splines.get(v.get(sketch)) if isinstance(v.get(sketch), str) else None
        if names and key in v:
            v[key] = renamed(v[key], names)
    return v


def draw_spline(s, c, params, log):
    """Draws a spline exactly, or as its line pieces where SolidCraft refuses it. (ok, reply, names)"""
    cid, lines = c["curve"], c["params"] if c["command"] == "sketch.line" else c["lines"]
    ok, r = s.execute(c["command"], params)
    if c["command"] != "sketch.line":
        if ok:
            n = r["created"]["curves"][0]
            if c["construction"]:
                s.execute("sketch.construction", {"curves": [n], "value": True})
            return ok, r, {cid: n, cid + ".start": n + ".start", cid + ".end": n + ".end"}
        log.append("step %s: a spline drawn as %d straight pieces (%s)" % (c.get("step"), len(lines["ids"]), " ".join(str(r).split())[:120]))
        ok, r = s.execute("sketch.line", lines)
    ids = lines["ids"]
    return ok, r, {cid: ids, cid + ".start": ids[0] + ".start", cid + ".end": ids[-1] + ".end"}


def dist(a, b):
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def rename_bodies(s, pairs):
    """Rename bodies [(from, to)], those that trade names among themselves through temporary names.
    Returns [(from, to, SolidCraft's answer)] for the ones that failed; they keep their name."""
    pairs = [(a, b) for a, b in pairs if a != b]
    sources = {a for a, _ in pairs}
    direct = [(a, a, b) for a, b in pairs if b not in sources]
    via = []
    for i, (a, b) in enumerate(p for p in pairs if p[1] in sources):
        t = "__rename%d" % i
        via.append((a, t if s.execute("body.rename", {"body": a, "name": t})[0] else a, b))
    failed = []
    for a, now, b in direct + via:
        ok, r = s.execute("body.rename", {"body": now, "name": b})
        if not ok:
            failed.append((a, b, r))
            if now != a:
                s.execute("body.rename", {"body": now, "name": a})
    return failed


def rename_pieces(s, pieces, wanted, after, log):
    """Name every piece of a split as Fusion does, by centre of mass."""
    have = s.bodies()
    pieces = [p for p in pieces if p in have and have[p].get("center_of_mass")]
    wanted = [k for k in wanted if k in after and after[k].get("center")]
    pairs = []
    for k in wanted:
        if not pieces:
            break
        p = min(pieces, key=lambda p: dist(have[p]["center_of_mass"], after[k]["center"]))
        pieces.remove(p)
        pairs.append((p, k))
    for p, k, r in rename_bodies(s, pairs):
        log.append("could not name a split piece %s: %s" % (k, str(r)[:150]))


def inside_box(p, box, pad=0.01):
    return all(box[0][i] - pad <= p[i] <= box[1][i] + pad for i in range(3))


def name_new_bodies(s, created, fusion_new, after, log):
    """Give the bodies a step created Fusion's names, matched by centre of mass. Where Fusion made
    one body of several touching profiles and SolidCraft one body each, they are joined first."""
    if not created:
        return
    have = s.bodies()
    wanted = [k for k in fusion_new if k in after]
    if len(created) > len(wanted) and wanted:
        groups = {}
        for c in created:
            b = have.get(c)
            if not b or b.get("center_of_mass") is None:
                continue
            home = [k for k in wanted if after[k].get("bbox") and inside_box(b["center_of_mass"], after[k]["bbox"])]
            key = home[0] if len(home) == 1 else min(wanted, key=lambda k: dist(after[k].get("center", [0, 0, 0]), b["center_of_mass"]))
            groups.setdefault(key, []).append(c)
        merged = []
        for key, members in groups.items():
            if len(members) > 1:
                ok, r = s.execute("solid.combine", {"target": members[0], "tools": members[1:], "operation": "join"})
                if not ok:
                    log.append("could not join %s into one body as Fusion has it: %s" % (members, str(r)[:200]))
                    merged += members
                    continue
            merged.append(members[0])
        created = merged
        have = s.bodies()
    pairs = []
    for c in created:
        b = have.get(c)
        if not b or b.get("center_of_mass") is None or not wanted:
            continue
        best = min(wanted, key=lambda k: dist(after[k].get("center", [0, 0, 0]), b["center_of_mass"]))
        wanted.remove(best)
        pairs.append((c, best))
    for c, best, r in rename_bodies(s, pairs):
        log.append("could not name %s as %s: %s" % (c, best, r))


def matched_profiles(s, params, match, log, step):
    """The command with its profiles named by SolidCraft's own profile indices, each the one
    whose area and centre match Fusion's."""
    ok, r = s.execute("sketch.inspect", {"sketch": params["sketch"]})
    if not ok or not isinstance(r, dict):
        return None
    have = r.get("profiles", [])
    picks = []
    for m in match:
        best, best_score = None, None
        for p in have:
            a, c = p.get("area_mm2"), p.get("centroid_sketch")
            if a is None or c is None:
                continue
            da = abs(a - m["area"]) / max(m["area"], 1e-9)
            dc = dist(c, m["centroid"])
            if da < 1e-3 and dc < 0.01 + 1e-4 * math.sqrt(m["area"]):
                score = da + dc
                if best_score is None or score < best_score:
                    best, best_score = p["index"], score
        if best is None:
            log.append("step %s: a profile (area %.1f mm2) has no match in SolidCraft's sketch" % (step, m["area"]))
            return None
        picks.append(best)
    return dict(params, profiles=picks, exact_regions=True)


def by_region(s, params):
    """A solid.extrude of several regions, one region at a time: SolidCraft's kernel refuses some
    merged regions that it builds one by one. (ok, reply), the reply naming every body made;
    nothing is left behind when a region fails."""
    made, last = [], None
    for i, prof in enumerate(params["profiles"]):
        q = dict(params, profiles=[prof])
        if i and q.get("name"):
            q["name"] = "%s (%d)" % (q["name"], i + 1)
        ok, r = s.execute("solid.extrude", q)
        if not ok or not isinstance(r, dict):
            for _ in range(i):
                s.undo()
            return False, r
        made += r.get("created_bodies", [])
        last = r
    return True, dict(last, created_bodies=made)


def totals(s):
    """All bodies' volume and its moment about the origin."""
    v, m = 0.0, [0.0, 0.0, 0.0]
    for b in s.bodies().values():
        if b.get("volume_mm3") and b.get("center_of_mass"):
            v += b["volume_mm3"]
            m = [a + b["volume_mm3"] * c for a, c in zip(m, b["center_of_mass"])]
    return [v] + m


def delta_miss(before, now, want):
    """How far a step's change of the total volume and its moment is from Fusion's, as one number."""
    got = [a - b for a, b in zip(now, before)]
    arm = math.sqrt(sum(x * x for x in want[1:])) / max(abs(want[0]), 1e-9) + 1.0
    return abs(got[0] - want[0]) * arm + math.sqrt(sum((a - b) ** 2 for a, b in zip(got[1:], want[1:])))


def measured(s, k, b):
    """SolidCraft's volume and centre of body `k`, less what it measured more than Fusion when
    Fusion's result came in."""
    sv, c = b.get("volume_mm3"), b.get("center_of_mass")
    off = s.offsets.get(k)
    if off and sv is not None:
        sv -= off[0]
        if c:
            c = [a - d for a, d in zip(c, off[1])]
    return sv, c


def surface_off(s, k, v, b, tol=0.002):
    """For a surface of Fusion's (an area, no volume): what is wrong with SolidCraft's, or None."""
    if b is None:
        return "%s missing" % k
    if b.get("volume_mm3") is not None:
        return "%s is a solid, a surface in Fusion" % k
    a = (b.get("area_mm2") or 0.0) - s.area_off.get(k, 0.0)
    if abs(a - v["area"]) > tol * max(v["area"], 1.0):
        return "%s area %.1f, Fusion %.1f" % (k, a, v["area"])
    return None


def mismatched(s, after, skip=(), tol=0.002):
    """Bodies that differ from Fusion's (wrong volume or place, or missing), and bodies Fusion
    doesn't have."""
    have = s.bodies()
    wrong = []
    for k, v in after.items():
        if k.split("/", 1)[0] in skip:
            continue
        if "area" in v:
            if surface_off(s, k, v, have.get(k), tol):
                wrong.append(k)
            continue
        if v.get("volume") is None:
            continue
        b = have.get(k)
        sv, c = measured(s, k, b) if b else (None, None)
        if (b is None or sv is None or abs(sv - v["volume"]) > tol * max(abs(v["volume"]), 1.0)
                or (v.get("center") and c and dist(v["center"], c) > 0.05 + 1e-4 * v["volume"] ** (1 / 3))):
            wrong.append(k)
    extra = [k for k in have if k not in after and k.split("/", 1)[0] not in skip]
    return wrong, extra


def drifted(s, after):
    """Bodies whose change since the last checked step differs from Fusion's: a small feature that
    is missing or misplaced on a large body is far within what `mismatched` allows. Remembers
    where the bodies are now for the next step."""
    have, now, out = s.bodies(), {}, []
    for k, v in after.items():
        sv, c = have.get(k, {}).get("volume_mm3"), have.get(k, {}).get("center_of_mass")
        fv, fc = v.get("volume"), v.get("center")
        if not (sv and c and fv and fc):
            continue
        r = now[k] = (sv - fv, [sv * a - fv * b for a, b in zip(c, fc)], fv)
        old = s.residuals.get(k)
        if old:
            step = abs(fv - old[2])
            size = fv ** (1 / 3) + math.hypot(*fc)
            # SolidCraft's centre of a freeform body is off by some millionths of its length.
            long = math.dist(*v["bbox"]) if v.get("bbox") else size
            if abs(r[0] - old[0]) > 0.02 * step + 1e-5 * fv or dist(r[1], old[1]) > (0.1 + 0.05 * 0.01 * size) * step + 3e-6 * fv * max(size, long):
                out.append(k)
    s.residuals = now
    return out


def rename_strays(s, after, wrong, extra):
    """A body SolidCraft has under another name (moved between components, or two that swapped
    names) is renamed, not replaced: matched by volume and place."""
    have = s.bodies()
    pairs, left = [], list(wrong)
    for x in extra + [k for k in wrong if k in have]:
        b = have.get(x, {})
        if b.get("volume_mm3") is None:
            continue
        for k in left:
            v = after.get(k, {})
            if (k != x and v.get("volume") and abs(b["volume_mm3"] - v["volume"]) <= 0.002 * v["volume"]
                    and dist(v.get("center", [0, 0, 0]), b.get("center_of_mass", [1e9] * 3)) < 0.1 + 1e-4 * v["volume"] ** (1 / 3)):
                pairs.append((x, k))
                left.remove(k)
                break
    failed = {a for a, _, _ in rename_bodies(s, pairs)}
    for x, k in pairs:
        if x not in failed:
            wrong.remove(k)
            s.offsets.pop(k, None)  # it was the other body's
            if x in extra:
                extra.remove(x)


def replace_with_fusion(s, exporter, step, wrong, extra, log):
    """Put Fusion's own result for these bodies in place (no history for them up to here)."""
    rename_strays(s, step["after"], wrong, extra)
    extra = [x for x in extra if x in s.bodies()]
    if extra:
        ok, r = s.execute("solid.remove", {"bodies": extra})
        if not ok:
            log.append("step %d: removing %s failed: %s" % (step["index"], extra, str(r)[:200]))
    if not wrong:
        return True
    comps = sorted({k.split("/", 1)[0] for k in wrong})
    try:
        files = exporter.export(step["index"], comps)
    except Exception as e:
        log.append("step %d: Fusion's result could not be exported: %s" % (step["index"], str(e)[:200]))
        return False
    present = [k for k in wrong if k in s.bodies()]
    if present:
        # A removed body keeps its name in the timeline: free it for Fusion's result first.
        old = []
        for k in present:
            ok, _ = s.execute("body.rename", {"body": k, "name": "%s (before step %d)" % (k, step["index"])})
            old.append("%s (before step %d)" % (k, step["index"]) if ok else k)
        s.execute("solid.remove", {"bodies": old})
    done = True
    # A component can come in more than one file (bodies Fusion won't show come separately).
    wants = {f["component"]: {k.split("/", 1)[1]: k for k in wrong if k.split("/", 1)[0] == f["component"]} for f in files}
    for f in files:
        want = wants[f["component"]]
        ok, r = s.insert_step(f["path"], "%s from Fusion" % step["name"], f["matrix"])
        if not ok:
            log.append("step %d: importing Fusion's result failed: %s" % (step["index"], str(r)[:200]))
            done = False
            continue
        # Unique names at once: a STEP name like "Body1" may come again in a later import,
        # and SolidCraft's later features find bodies by name.
        created = []
        for c in r.get("created_bodies", []):
            u = "%s [Fusion step %d]" % (c, step["index"])
            ok2, _ = s.execute("body.rename", {"body": c, "name": u})
            created.append((c, u if ok2 else c))
        drop = []
        have = s.bodies()
        if os.environ.get("F2S_DEBUG"):
            print("import step %d: created %s; want %s" % (step["index"], r.get("created_bodies"), want), file=sys.stderr, flush=True)
        after = step["after"]
        for orig, c in created:
            b = have.get(c, {})
            target = want.pop(orig, None) if orig in want else None
            if target is None and b.get("volume_mm3") is not None:
                # Fusion's STEP names duplicates its own way: find it by volume and place.
                for name, k in list(want.items()):
                    v = after.get(k, {})
                    if (v.get("volume") and abs(b["volume_mm3"] - v["volume"]) <= 0.002 * v["volume"]
                            and dist(v.get("center", [0, 0, 0]), b.get("center_of_mass", [1e9] * 3)) < 0.1 + 1e-4 * v["volume"] ** (1 / 3)):
                        target = want.pop(name)
                        break
            if target is None:
                drop.append(c)
                continue
            ok, r2 = s.execute("body.rename", {"body": c, "name": target})
            if not ok:
                log.append("step %d: could not name Fusion's %s: %s" % (step["index"], target, str(r2)[:150]))
                done = False
                continue
            s.offsets.pop(target, None)
            v = after.get(target, {})
            s.area_off.pop(target, None)
            if "area" in v and b.get("area_mm2") is not None and b.get("volume_mm3") is None:
                s.area_off[target] = b["area_mm2"] - v["area"]  # SolidCraft's area of a freeform face can be off, as its volume
            if b.get("volume_mm3") is not None and v.get("volume") and abs(b["volume_mm3"] - v["volume"]) > 0.002 * v["volume"]:
                s.offsets[target] = (b["volume_mm3"] - v["volume"],
                                     [a - d for a, d in zip(b.get("center_of_mass") or v.get("center", [0, 0, 0]), v.get("center", [0, 0, 0]))])
                log.append("step %d: SolidCraft measures Fusion's own %s %.1f%% %s than Fusion does; later steps compare changes"
                           % (step["index"], target, 100 * abs(b["volume_mm3"] / v["volume"] - 1), "smaller" if b["volume_mm3"] < v["volume"] else "larger"))
        if drop:
            ok, r = s.execute("solid.remove", {"bodies": drop})
            if not ok:
                log.append("step %d: removing the rest of Fusion's export %s failed: %s" % (step["index"], drop, str(r)[:200]))
    for want in wants.values():
        if want:
            log.append("step %d: Fusion's export lacked %s" % (step["index"], list(want.values())))
            done = False
    return done


def compare(s, after, step, log, tol=0.002, skip=()):
    have = s.bodies()
    bad = []
    for k, v in after.items():
        if k.split("/", 1)[0] in skip:
            continue
        if "area" in v:
            off = surface_off(s, k, v, have.get(k), tol)
            if off:
                bad.append(off)
            continue
        fv = v.get("volume")
        if fv is None:
            continue
        b = have.get(k)
        if b is None:
            bad.append("%s missing" % k)
            continue
        sv, c = measured(s, k, b)
        if sv is None or abs(sv - fv) > tol * max(abs(fv), 1.0):
            bad.append("%s volume %s, Fusion %.1f" % (k, "open" if sv is None else "%.1f" % sv, fv))
        elif v.get("center") and c and dist(v["center"], c) > 0.05 + 1e-4 * fv ** (1 / 3):
            bad.append("%s is %.1f mm from where Fusion has it" % (k, dist(v["center"], c)))
    extra = [k for k in have if k not in after and k.split("/", 1)[0] not in skip and not k.endswith(":%s)" % k.rsplit(":", 1)[-1][:-1])]
    if extra:
        bad.append("extra bodies %s" % extra)
    return bad


class Watched(list):
    """A list of report lines that also tells `event` about each one as it comes."""

    def __init__(self, kind, event):
        super().__init__()
        self.kind, self.event = kind, event

    def append(self, m):
        super().append(m)
        if self.event:
            self.event(self.kind, m)


def build(data, out, cli=DEFAULT_CLI, check_every_step=True, exporter=None, tick=None, event=None, idle=None):
    """`tick(i, n, step_name)` is called before each command, `event(kind, line)` for each step
    brought in as Fusion's result ("fusion") and each failure ("failed"), `idle()` often while
    SolidCraft works: it may raise to cancel."""
    t = translate.Translator(data)
    commands, notes = t.run(), t.notes
    skip = t.linked_components()
    folder = os.path.dirname(os.path.abspath(out))
    for c in commands:  # a linked design is converted on its own first, next to this one
        p = c["params"].get("path")
        if c["command"] == "component.insert_design" and isinstance(p, dict):
            c["params"]["path"] = os.path.join(folder, file_name(p["linked"]) + os.path.splitext(out)[1])
            c["params"]["translate"] = [float(v.split()[0]) for v in c["params"]["translate"]]
            if not os.path.exists(c["params"]["path"]):
                notes.append((c["step"], "linked design %s not converted yet: convert it first" % p["linked"]))
    steps = {st["index"]: st for st in data["steps"]}
    s = Session(cli, os.path.dirname(os.path.abspath(out)), idle)
    log, dropped, unlinked, uncopied = [], [], [], []
    failed, replaced = Watched("failed", event), Watched("fusion", event)
    checked = set()
    unlike = {}  # body -> the step it could not be made like Fusion's at, too small a difference for the last check
    befores, b4 = {}, {}  # step -> the bodies before it
    for st in data["steps"]:
        befores[st["index"]], b4 = b4, st.get("after", b4)
    must = {}  # step -> bodies whose change SolidCraft wasn't told or refused: Fusion's result comes in, however small
    last = next((st for st in reversed(data["steps"]) if "after" in st), None)
    comp_ids = {}  # component name -> SolidCraft component id (an imported STEP can use the same name)
    occ_ids = {}  # component name -> occurrence id of an inserted design
    sketch_ids = {}  # sketch name -> SolidCraft feature id
    final_names = {}  # "component/body" -> the plain name it got at the end
    merged = {}  # our sketch id -> SolidCraft's, where they differ: merged points, splines (this sketch)
    splines = {}  # sketch name -> its `merged`, for the features that use the sketch
    last_step = None
    try:
        for i, c in enumerate(commands):
            step = c.get("step")
            if tick:
                tick(i, len(commands), steps.get(step, {}).get("name"))
            if check_every_step and last_step is not None and step != last_step and last_step not in checked and "after" in steps.get(last_step, {}):
                checked.add(last_step)
                st = steps[last_step]
                wrong, extra = mismatched(s, st["after"], skip)
                small = [k for k in drifted(s, st["after"]) + must.get(last_step, []) if k in st["after"] and k.split("/", 1)[0] not in skip]
                wrong += [k for k in dict.fromkeys(small) if k not in wrong]
                if (wrong or extra) and os.environ.get("F2S_DEBUG"):
                    print("step %d mismatch %s extra %s" % (last_step, wrong, extra), file=sys.stderr, flush=True)
                if (wrong or extra) and exporter is not None:
                    if replace_with_fusion(s, exporter, st, wrong, extra, log):
                        for k in wrong:
                            unlike.pop(k, None)
                        replaced.append("step %d %s: %s" % (last_step, st["name"], ", ".join(wrong) or "extra bodies removed"))
                        wrong, extra = mismatched(s, st["after"], skip)
                    drifted(s, st["after"])
                if wrong or extra:
                    unlike.update(dict.fromkeys(wrong, st["name"]))
                    log.append("after step %d %s: %s" % (last_step, st["name"], "; ".join(compare(s, st["after"], last_step, log, skip=skip))
                                                         or "not quite Fusion's: %s" % ", ".join(wrong)))
            last_step = step if step is not None else last_step
            if c["command"] == "check.end":
                for _ in range(2 if exporter is not None and last else 0):
                    wrong, extra = mismatched(s, last["after"], skip)
                    if not (wrong or extra):
                        break
                    replace_with_fusion(s, exporter, last, wrong, extra, log)
                continue
            if c["command"] == "fusion.fallback":
                must.setdefault(step, []).extend(c["params"]["bodies"])
                if exporter is None:
                    failed.append("step %s %s: no SolidCraft equivalent yet" % (step, c.get("step_name")))
                continue  # the check after the step brings in Fusion's result
            if not c["command"].startswith("sketch."):
                c = dict(c, **{k: curve_names(c[k], splines) for k in ("params", "alts", "tries") if c.get(k)})
            params = c["params"]
            if "paths" in params:  # placements named by component, from earlier replies
                params = dict(params, paths=[[occ_ids.get(p[len("@occurrence:"):], p) if isinstance(p, str) and p.startswith("@occurrence:") else p
                                              for p in path] for path in params["paths"]])
            if c["command"] in ("component.move_bodies", "occurrence.copy"):
                params = dict(params, component=comp_ids.get(params["component"], params["component"]))
            if c["command"] == "solid.split_body" and params.get("sketch") in sketch_ids:
                params = dict(params, sketch=sketch_ids[params["sketch"]])
            if c["command"] == "sketch.create":
                merged = splines[params["name"]] = {}
            elif merged and c["command"].startswith("sketch."):
                params = renamed(params, merged)
                if c["command"] == "sketch.constraint.coincident" and params.get("a") == params.get("b"):
                    continue  # Fusion's own constraint between the two points SolidCraft merged
            if c.get("match"):
                params = matched_profiles(s, params, c["match"], log, step) or params
            before = totals(s) if c.get("tries") and c.get("delta") else None
            regions = (c["command"] == "solid.extrude" and len(params.get("profiles") or []) > 1
                       and params.get("operation") in ("new", "join", "cut"))
            ok = False
            if regions and params["operation"] == "new" and REGIONS_FIRST and s.modern:
                # One body from several regions at once is built, but later cuts on it fail
                # (SolidCraft 0.53): one region at a time, joined when they are named.
                ok, r = by_region(s, params)
                regions = False
            if c.get("curve"):
                ok, r, names = draw_spline(s, c, params, log)
                merged.update(names)
            elif not ok:
                ok, r = s.execute(c["command"], params)
            first = r
            miss = delta_miss(before, totals(s), c["delta"]) if ok and before is not None else 0
            if before is not None and miss > 1e-6 * math.sqrt(sum(x * x for x in c["delta"][1:])) + 1e-3:
                # Not plainly as Fusion has it: keep the way (flipped, axis reversed) that is
                # nearest. A wrong way can be within what the check after the step allows.
                for other in c["tries"]:
                    if not other or not s.undo():
                        break
                    ok2, r2 = s.execute(c["command"], other)
                    if ok2 and delta_miss(before, totals(s), c["delta"]) < 0.5 * miss:
                        log.append("step %s %s: built the other way round" % (step, c["command"]))
                        r = r2
                        break
                    if ok2:
                        s.undo()
                    ok, r = s.execute(c["command"], params)
                    if not ok:
                        break
            for alt in c.get("alts") or []:
                if ok:
                    break
                if alt:
                    if c.get("match"):
                        alt = dict(alt, profiles=params["profiles"]) if params is not c["params"] else alt
                    ok, r = s.execute(c["command"], alt)
                    if ok:
                        log.append("step %s %s: done another way (%s)" % (step, c["command"], str(first)[:120]))
            if not ok and regions:
                ok2, r2 = by_region(s, params)
                if ok2:
                    ok, r = ok2, r2
                    log.append("step %s solid.extrude: built one region at a time (%s)" % (step, " ".join(str(first).split())[:110]))
            if not ok and c["command"] == "sketch.dimension" and "driven: true" in str(r):
                # The constraints already settle it: keep it as a reference dimension.
                ok, r2 = s.execute("sketch.dimension", dict(params, driven=True))
                if ok:
                    r = r2
                    log.append("step %s sketch.dimension %s: kept as a reference dimension" % (step, params.get("value")))
            if not ok:
                msg = "step %s %s %s: %s" % (step, c["command"], json.dumps(c["params"])[:200], " ".join(str(r).split())[:300])
                (dropped if c["optional"] else failed).append(msg)
                if c["command"] == "component.insert_design":
                    unlinked.append(params["name"])
                if c["command"] == "occurrence.copy":
                    uncopied.append(c["params"]["component"])
                if step is not None and c["command"].startswith("solid."):
                    must.setdefault(step, []).extend(translate.changed(befores[step], steps[step].get("after", {})))
                continue
            if c["command"] == "component.insert_design" and isinstance(r, dict):
                s.linked.update(r.get("created_bodies", []))
            if c.get("then_move"):
                ok2, r2 = False, "SolidCraft did not say which placement it made"
                if isinstance(r, dict) and r.get("occurrence") is not None:
                    ok2, r2 = s.execute("occurrence.move", {"occurrence": r["occurrence"], "matrix": c["then_move"], "space": "world"})
                if not ok2:
                    failed.append("placing %s: %s" % (c["params"].get("component") or c["params"]["name"], str(r2)[:200]))
                    if c["command"] == "component.insert_design":
                        unlinked.append(params["name"])
                    else:
                        uncopied.append(c["params"]["component"])
            if c["command"] == "body.rename":
                a, b = c["params"]["body"], c["params"]["name"]
                if step is None:
                    final_names[a] = b
                for known in (s.offsets, s.area_off, unlike):
                    if a in known:
                        known[b] = known.pop(a)
            if c["command"] == "solid.remove":
                for k in params["bodies"]:
                    unlike.pop(k, None)
            if c["command"] == "component.create" and isinstance(r, dict):
                cid = r.get("component", r.get("id"))
                if cid is not None:
                    comp_ids[c["params"]["name"]] = cid
            if c["command"] == "component.insert_design" and isinstance(r, dict) and r.get("occurrence") is not None:
                occ_ids[c["params"].get("name")] = r["occurrence"]
            if c["command"] == "sketch.point" and isinstance(r, dict) and params.get("id") and r.get("point") not in (None, params["id"]):
                # A point landing on an existing one isn't made: SolidCraft answers with that one.
                merged[params["id"]] = r["point"]
            if c["command"] == "sketch.create" and isinstance(r, dict) and r.get("sketch") is not None:
                sketch_ids[c["params"].get("name")] = r["sketch"]
            if isinstance(r, dict) and c.get("renames"):
                rename_pieces(s, [c["params"]["body"]] + r.get("created_bodies", []), c["renames"], steps[step].get("after", {}), log)
            elif isinstance(r, dict) and "new" in c:
                name_new_bodies(s, r.get("created_bodies", []), c["new"], steps[step].get("after", {}), log)
        final = last["after"] if last else {}
        final = {final_names.get(k, k): v for k, v in final.items()}

        mismatch = compare(s, final, None, log, skip=skip)
        mismatch += ["linked design %s is missing or not in its place" % n for n in unlinked]
        mismatch += ["linked design %s left out, as chosen" % n for n in sorted(t.left_out)]
        mismatch += ["a copy of %s is missing or not in its place" % n for n in uncopied]
        mismatch += ["%s is not quite Fusion's since %s" % x for x in unlike.items()]
        mismatch += ["%s can't be checked, SolidCraft measures Fusion's own solid %.0f%% off" % (k, 100 * abs(off[0]) / final[k]["volume"])
                     for k, off in s.offsets.items() if k in final and abs(off[0]) > 0.01 * final[k]["volume"]]
        mismatch += ["%s can't be checked, SolidCraft measures Fusion's own surface %.0f%% off" % (k, 100 * abs(off) / final[k]["area"])
                     for k, off in s.area_off.items() if final.get(k, {}).get("area") and abs(off) > 0.01 * final[k]["area"]]
        if data["steps"] and last is not data["steps"][-1]:
            mismatch.append("not checked, Fusion's bodies after %s could not be read" % data["steps"][-1]["name"])
        ok, r = s.save(os.path.abspath(out))
        if not ok:
            raise RuntimeError("SolidCraft could not save %s: %s" % (out, str(r)[:300]))
    finally:
        s.close()
    report = ["%s -> %s (SolidCraft %s)" % (data["document"], out, s.version or "?"), "",
              "%d commands, %d failed, %d optional dropped, %d steps brought in as Fusion's result" % (len(commands), len(failed), len(dropped), len(replaced)),
              "final bodies: %s" % ("all match Fusion" if not mismatch else "; ".join(mismatch)), ""]
    report += ["FUSION RESULT (no history) " + m for m in replaced]
    report += ["FAILED: " + m for m in failed]
    report += ["NOTE " + m for m in data.get("notes", [])]
    report += ["NOTE step %s: %s" % n for n in notes]
    report += ["CHECK " + m for m in log]
    report += ["dropped: " + m for m in dropped]
    with open(os.path.splitext(out)[0] + ".report.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")
    return report


if __name__ == "__main__":
    args = sys.argv[1:]
    cli = DEFAULT_CLI
    if "--cli" in args:
        i = args.index("--cli")
        cli = args[i + 1]
        del args[i:i + 2]
    data = json.load(open(args[0], encoding="utf-8"))
    exporter = None
    if "--fusion" in args:  # development: Fusion's results come through FusionMCPBridge
        args.remove("--fusion")
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dev"))
        import bridge
        exporter = bridge.BridgeExporter(data["document"], os.path.dirname(os.path.abspath(args[1])))
    print("\n".join(build(data, args[1], cli, exporter=exporter)[:60]))
