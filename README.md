# Export to SolidCraft

A Fusion add-in that exports the open design to [SolidCraft](https://github.com/tangency-labs/solidcraft)
**with its history**. The export keeps parameters, sketches (with constraints and dimensions) and
features as an editable timeline, along with components, appearances and materials.

One click in Fusion. You don't need to save `.f3d` files first. A second button exports every
design of a project in one go.

| In Fusion | Exported to SolidCraft |
|---|---|
| ![Demo design in Fusion](docs/images/demo-fusion.png) | ![The same design in SolidCraft, with its timeline](docs/images/demo-solidcraft.png) |

The history stays live. Here `width` is changed from 80 mm to 120 mm and `hole_d` from 8 mm
to 14 mm in SolidCraft, and the sketches, extrudes, shell and cut all rebuild:

![The demo after changing two parameters in SolidCraft](docs/images/demo-solidcraft-edited.png)

The demo design and its report are in [`examples/`](examples/). Its 9 steps became 53 SolidCraft
commands, with 0 failed, and every body matches Fusion.

## How it works

The add-in reads the design through Fusion's own API, step by step down the timeline, and
rebuilds each step in SolidCraft. After every step it checks each body against Fusion: volume
and centre of mass must match. When a step can't be mapped, or doesn't match, that step comes in
as Fusion's result (geometry only) and the rest keeps its history. Every export writes a report
saying exactly which steps did that.

More detail: [docs/how-it-works.md](docs/how-it-works.md).

## Install

1. Install SolidCraft. The add-in needs `solidcraft-cli`, which comes with the app, and finds it
   on its own. If it can't, it says so and lets you show where SolidCraft is. It is tested with SolidCraft 0.53, 0.54, 0.68, 0.70 and 0.71, and still
   works with releases from before designs became `.sc` files (it then writes `.solidcraft`).
2. Download `ExportToSolidCraft-<version>.zip` from the
   [latest release](https://github.com/gworkshopapps/fusion-to-solidcraft/releases/latest) and unzip it.
3. In Fusion, press **Shift+S** and open the **Add-Ins** tab. Click **+** and pick the
   `ExportToSolidCraft` folder. Select it, click **Run**, and tick **Run on Startup** if you want
   it every time.

### Update

The add-in doesn't look for new versions itself. To update, download the new zip from the
[latest release](https://github.com/gworkshopapps/fusion-to-solidcraft/releases/latest), replace your
`ExportToSolidCraft` folder with the one in it, and restart Fusion. The version you have is shown in
Fusion's Add-Ins list.

## Use

1. Open a design.
2. Click **Utilities → Export to SolidCraft** and choose where to save.
3. A status window shows each step as it is read and built, how many steps keep their history,
   and which ones come in as Fusion's result. When the export finishes it has buttons to open the
   result in SolidCraft, show the report, or show the folder. The report is saved beside the design
   as `<name>.report.txt`.

Linked designs are exported as their own SolidCraft designs and linked the same way. A design
that has them first shows a panel with the tick box **Export linked designs too**. Without the
tick they are left out, and the report says so.
Fusion's window is busy while the export runs. Large designs take a few minutes, and **Cancel**
stops the export. Your Fusion
design is only read: the timeline is put back where it was and nothing is saved.

A design with no timeline (direct modelling) has no history to carry over. It comes over as its
bodies, in their components, with their names, materials and appearances.

### A whole project

**Utilities → Export Project to SolidCraft** exports every design of a project, or of all your
projects:

1. Pick the project. Leave **Skip designs already exported** on to continue a run you stopped.
   **Also save .f3d and .step copies** writes Fusion's own archive and a STEP of each design
   beside the SolidCraft one.
2. Choose a folder. Designs are saved in folders that mirror Fusion's:
   `<folder>/<project>/<folders>/<design>.sc`, each with its report.
3. Each design is opened, exported and closed again without saving. `export-summary.txt` in the
   folder gets one line per design as it goes: with history, geometry only (and why), skipped, or
   failed.

If a design's history can't be converted at all, that design comes over as geometry only and the
run goes on.

## What carries over

- Parameters, with their expressions
- Design units
- Sketches on their exact planes: lines, arcs and circles, with constraints and driving
  dimensions. Projected geometry is kept fixed.
- Splines and ellipses, as exact curves. One that SolidCraft can't hold exactly (more than 500
  control points, for example) is drawn as short lines, and the report says so.
- Extrude: distance, two sides, symmetric, taper, start offset, through all, and To Object /
  From Object; new, join, cut and intersect
- Revolve, loft (without rails), fillet, chamfer, mirror (bodies and features), circular and
  rectangular patterns
- Combine, shell, offset faces, copy/paste and cut/paste of bodies, move, scale, remove, and
  split body
- Joints and captured positions: the parts move where they put them
- Components, including components placed more than once
- Hidden bodies and components
- Appearances, as colour with metal or glass hints (textures don't carry over), and physical
  materials with their density
- Feet-and-inch expressions such as `1'-6 1/2"`

Each of these is checked against Fusion as it is built. SolidCraft can't build every fillet or
mirror yet; those steps come in as Fusion's result. The solids of such steps are kept in one
component, **From Fusion (no history)**, until they are moved into their own.

**Not mapped yet** (these come in as Fusion's result): hole, patterns along a path, patterns of
features, sweeps along closed paths, delete face, base features, and sheet metal.

Surface bodies come over too. They have no volume, so they are checked by their area.

**Not carried over:** mesh bodies. The report names each one.

## Known limits

**After every export, check the number of parts and the sizes in SolidCraft.**

- **Windows:** we have not tested the add-in on Windows ourselves. If something doesn't work there,
  please [tell us](https://github.com/gworkshopapps/fusion-to-solidcraft/issues).
- **What the check can miss:** it compares the volume and centre of mass of each body, not every
  face. A final body counts as a match when its volume is within 0.2 % of Fusion's.
- **Time limit:** when SolidCraft needs more than 10 minutes for a single command, the add-in stops
  it and exports the design as geometry only. The report says so.

## Results

These were measured with earlier versions of the add-in.

- 65-step furniture design: all 65 steps keep their history, and every body matches Fusion at
  every step.
- 311-step assembly with 85 components and a linked design: about 300 steps keep their history.
  The rest are a sweep and nine splits that SolidCraft can't reproduce yet. All final bodies
  match Fusion.
- 128-step multi-body part with lofts, sweeps, fillets and mirrors: 109 steps keep their history
  with SolidCraft 0.53. The other 19 are mostly fillets and mirrors SolidCraft can't build yet. All
  final bodies match Fusion.

## Command line (development)

The scripts in `dev/` drive the same code from a terminal. They need a local bridge add-in in
Fusion that runs Python sent to `127.0.0.1:7654/execute`, with a token read from
`~/.fusion-mcp-secret`. That bridge isn't included here.

```sh
dev/fx_extract.sh "My design" my-design.json      # read the open design's timeline
python3 ExportToSolidCraft/build.py my-design.json out/my-design.sc --fusion
```

`--fusion` lets a step that doesn't match fall back to Fusion's result. `--cli PATH` picks the
`solidcraft-cli` to use; `SOLIDCRAFT_CLI` works too.

## Tests

```sh
python3 -m unittest discover tests
```

The build tests convert the demo with `solidcraft-cli` (on `PATH`, or `SOLIDCRAFT_CLI`) and check
that it matches Fusion. They are skipped if `solidcraft-cli` isn't found.

## Notes

This project is independent. It is not affiliated with Autodesk or with the SolidCraft
project. It uses only Fusion's public API and SolidCraft's public command interface.

MIT licence.
