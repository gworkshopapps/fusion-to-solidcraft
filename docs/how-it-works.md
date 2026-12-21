# How it works

1. **Read** (`extract.py`, inside Fusion). The timeline is walked one step at a time. Before each
   feature the timeline is rolled back to it, and the feature's inputs are read: profiles, faces,
   extents and parameter expressions. After each step the add-in records every body's volume,
   centre and bounding box, and reads sketches with their points, curves, constraints and
   dimensions. The timeline marker is put back at the end, and the design is never saved.
2. **Translate** (`translate.py`). Each step becomes SolidCraft commands: `sketch.create` on the
   sketch's exact plane, sketch geometry, constraints and dimensions, then `solid.extrude`,
   `solid.shell`, `solid.combine` and so on. Parameters are created first, in dependency order.
3. **Build and check** (`build.py`). The commands run in a headless SolidCraft
   (`solidcraft-cli mcp --headless`). After every step, each body is measured and compared with
   Fusion's numbers (volume and centre of mass).
4. **Fallback.** If a step doesn't map, or its bodies don't match, Fusion's own result for that
   step is exported as STEP and imported in its place. Steps before and after it keep their
   history. A design with no timeline is one such step: all of its geometry.
5. **Finish.** Bodies are moved into their components and copies are placed. Appearances,
   materials and visibility are applied. The design is saved, with a `.report.txt` beside it.

## Fusion API notes

These behaviours of the API were found while building this tool. They may help anyone who
reads Fusion timelines.

- A feature's inputs can only be read with the timeline rolled to just before it
  (`rollTo(True)`). Otherwise you get "Didn't roll editing feature back".
- Read sketches with the timeline rolled to just after them; read earlier, their curve
  numbering can change.
- `rollTo` only works on the active document.
- Sketches inside components come as proxies. Compare curves through `.nativeObject`, because
  `entityToken` can differ from call to call.
- `ProfileCurve.sketchEntity` can name the wrong one of two collinear lines. Match profile
  edges to sketch curves by geometry.
- A feature's profile list can be stale after its sketch was edited later. For new and join
  extrudes, read the regions from the feature's start faces.
- STEP export leaves out hidden bodies, and it renames duplicate body names.
- Lengths in the API are in cm.
- A fitted spline is a B-spline of degree 5. It is marked rational, with all its weights equal.
- A closed fitted spline has as many knots as control points: the first knot is there `degree`
  times and the last one once. Repeating both ends to `degree + 1` gives the same curve, clamped.
- A rectangular pattern's direction entity can point opposite to the direction Fusion actually
  uses.
- For a two-sided extrude, the solid lies between the two ends.

## SolidCraft notes

- The agent tools were renamed along the way: `execute` became `call_command`, and `save` and
  `undo` became the commands `file.save` and `edit.undo`. `build.py` asks which tools there are
  and uses either set.
- Designs are `.sc` files now; `.solidcraft` files still open.
- `file.insert_step` makes a component for each import. The imports are kept in one component,
  and come in with `link: false`, so the STEP files aren't needed afterwards.
- A sketch point drawn exactly on an existing point isn't made; the reply names the existing one,
  and later constraints use that.
- `sketch.spline.control_knots` takes no id: the reply names the curve, and its ends are that name
  with `.start` and `.end`. Unequal weights are taken at degree 2 only.
- SolidCraft 0.53 builds one body from several touching sketch regions at once, but later cuts on
  that body fail ("SMLib's result is not a closed solid"), and some such extrudes are refused
  ("Face has Coincident Edges"). Extruding one region at a time and joining the pieces avoids
  both, so new bodies from several regions are built that way.
