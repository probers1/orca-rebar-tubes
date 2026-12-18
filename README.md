# OrcaSlicer Reinforcement Tube Generator Plugin

> **Disclosure:** This plugin was developed using AI agentic coding. The code, documentation, and this README were produced with AI assistance, unapologetically. Users should be aware that the implementation was not written entirely by hand and should review it before use in production.

An OrcaSlicer **plugin** that generates continuous, unbroken vertical reinforcement tubes **at slice time**. Tubes are injected during slicing (via the `posSlice` / `posPrepareInfill` pipeline steps), so they appear in the **G-code preview** and print on the Slice button — no post-processing step needed.

Two tube architectures:
* **Circular mode** — concentric circular tube walls.
* **Lobed anti-rotation mode** — lobed teeth around the tube that key it against rotation, with optional resin injection.

## Supported operating systems

The plugin is pure Python (3.12+) + `shapely`, running inside OrcaSlicer's plugin host, so it works wherever OrcaSlicer's plugin support works:

| OS | Status |
|---|---|
| **Linux** | ✅ Tested (Flatpak OrcaSlicer 2.5.4, `com.orcaslicer.OrcaSlicer`) |
| **Windows** | Expected to work (OrcaSlicer plugin host); not yet tested |
| **macOS** | Expected to work (OrcaSlicer plugin host); not yet tested |

Notes:
* On **Flatpak Linux**, the plugin directory is `~/.var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer/orca_plugins/` and the bundled Python packages live under `~/.var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer/python/packages/` (`shapely` is provided there).
* OrcaSlicer must have **Python plugin support** enabled (the plugin host provides the `orca` module).

## Installation

**From OrcaCloud Plugin Hub** (recommended): once published, install directly from OrcaSlicer's Plugins dialog (Plugin Hub at cloud.orcaslicer.com).

**From this repo:**

1. In OrcaSlicer, open **Plugins** (Plugins → Manage Plugins / plugin settings).
2. Install the plugin by pointing it at `orca_rebar_tubes_any.py` (or this repo folder).
3. Enable the plugin and its **Reinforcement Tubes (Slice-Time)** capability.
4. Add the plugin to your slicer pipeline: in print settings, set `slicing_pipeline_plugin` to the plugin (pipeline hooks only fire when this setting is non-empty).
5. Slice a part normally. Tubes appear in the preview and in the exported G-code.

### Manual install (alternative)

Copy `orca_rebar_tubes_any.py` into the plugin directory for your OS, then restart OrcaSlicer and enable the plugin as above:

| OS | Plugin directory |
|---|---|
| **Linux (Flatpak)** | `~/.var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer/orca_plugins/orca_rebar_tubes_any.py/` |
| **Linux (native)** | `~/.config/OrcaSlicer/orca_plugins/orca_rebar_tubes_any.py/` |
| **Windows** | `%APPDATA%\OrcaSlicer\orca_plugins\orca_rebar_tubes_any.py\` |
| **macOS** | `~/Library/Application Support/OrcaSlicer/orca_plugins/orca_rebar_tubes_any.py/` |

```bash
# Linux example
mkdir -p ~/.var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer/orca_plugins/orca_rebar_tubes_any.py
cp orca_rebar_tubes_any.py ~/.var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer/orca_plugins/orca_rebar_tubes_any.py/
```

See `PUBLISHING.md` for publishing this plugin to OrcaCloud Plugin Hub (listing values, required fields, steps).

## Usage

1. **Configure** the plugin: open its configuration in the Plugins dialog. The plugin ships an **HTML config UI** (dropdowns for enums, number inputs for numeric values, checkboxes for booleans, each with a description). Use **Save** to store and **Restore defaults** to reset.
2. **Choose a mode:**
   * Circular: leave `use_lobes` off.
   * Lobed: turn on `use_lobes`, set `interlock_lobes` (≥ 3) and `lobe_amplitude` (> 0).
3. **Placement:** the auto grid is centered on the part's infill bounding box (`grid_spacing`). For exact placement (or an even tube count), use `manual_coords` (`[[x, y], ...]` in mm).
4. **Resin injection (optional):** set `resin_hole_diameter` (e.g. 0.4 mm) and `resin_hole_surfaces` (`top` / `bottom` / `both` / `none`). The bore stays hollow so resin fills the tube solid.
5. **Slice.** Check the plugin's summary line (tube wall surfaces, resin-hole rings, lobe-pocket fills) and inspect the preview before printing.

## Before / After

A 30 mm cube sliced with two lobed tubes (`diameter: 6`, `interlock_lobes: 6`, `lobe_amplitude: 1.1`, resin hole 0.4 mm, both surfaces):

| Before (plain sparse infill) | After (reinforcement tubes) |
|---|---|
| ![Cube before](images/cube_before.png) | ![Cube after](images/cube_after.png) |

> **Screenshot slots:** place your OrcaSlicer preview screenshots at `images/cube_before.png` (plain slice, no tubes) and `images/cube_after.png` (with tubes injected). See `images/README.md` for what to capture.

## Configuration reference

The HTML config UI exposes every parameter below; the stored config is sparse and defaults are applied on read.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `diameter` | float (mm) | `6.0` | Base outer diameter of each tube. Lobed valleys are tangent to `diameter / 2`; peaks extend beyond it. |
| `wall_count` | int | `2` | Concentric walls forming the tube perimeter. |
| `grid_spacing` | float (mm) | `25.0` | Spacing between auto-placed tubes; grid centered on the part. |
| `wall_clearance` | float (mm) | `1.5` | Minimum clearance kept from inner/overhang walls. |
| `outer_wall_min_walls` | float (wall widths) | `1.0` | Minimum gap from the model's outside wall, in wall widths. |
| `interlock_overlap` | float | `0.20` | Fraction of line width that infill overlaps into the active outer wall. |
| `interlock_interval` | int (layers) | `2` | Circular mode: extra outer flange wall every N layers. |
| `use_lobes` | bool | `false` | Enable lobed anti-rotation mode (needs `interlock_lobes >= 3` and `lobe_amplitude > 0`). |
| `interlock_lobes` | int | `6` | Number of radial lobes/teeth. |
| `lobe_amplitude` | float (mm) | `1.10` | Radial height of each lobe. |
| `lobe_walls` | int | `2` | Concentric walls for the lobed perimeter (min 2). |
| `lobe_tube_walls` | bool | `true` | Also print inner circular tube walls. Off = lobes alone are the outer wall, interior fully open for resin. |
| `lobe_hollow_void` | bool | `false` | When true, leave the lobe pockets empty. When false, pockets print solid. |
| `lobe_hollow_core` | bool | `false` | Leave the central circular core empty. |
| `hollow_layers` | int | `3` | Hollow skip layers before the core/lobe pattern repeats. |
| `core_flow_multiplier` | float | `1.05` | Flow multiplier for core and lobe-void fill. |
| `plug_zhop` | float (mm) | `0.15` | Z-hop lift at the tube center when injecting the molten plug. |
| `plug_flow_multiplier` | float | `1.35` | Over-extrusion multiplier for the vertical molten center plug. |
| `closing_radius` | float (mm) | `8.0` | Morphological closing radius used to bridge gaps in the infill. |
| `z_hop_override` | float or null | `null` | Optional travel Z-hop override; empty = slicer value. |
| `resin_hole_diameter` | float (mm) | `0.0` | Resin injection hole diameter; 0 disables resin mode. |
| `resin_hollow_interior` | bool | `true` | Leave the tube bore hollow so resin fills it solid. |
| `resin_hole_surfaces` | string | `"top"` | Which surfaces get an injection hole: `top` / `bottom` / `both` / `none`. |
| `manual_coords` | list of `[x, y]` | `[]` | Exact tube placement in mm, bypassing the auto grid. |

### Example configs

* `heavy_duty.json` — circular, 8 mm tubes.
* `high_torque.json` — lobed, 4 mm tubes, 4 lobes, tight spacing.
* `cube_2tubes_lobed_resin.json` — two lobed tubes via `manual_coords` with a 0.4 mm top resin hole.

## Tube architectures

### Circular mode (`use_lobes: false`)
* Concentric circular walls (`wall_count`) around each tube center.
* Tube walls are injected on **inner layers only** — they stop before the top/bottom skin layers.
* Resin-hole ring (perimeter wall around the hole) is printed on **skin layers only**; the hole itself is punched through all solid surfaces so the channel stays continuous.

### Lobed anti-rotation mode (`use_lobes: true`)
* Requires `interlock_lobes >= 3` and `lobe_amplitude > 0`.
* Lobed footprint: cosine-modulated radius `base_r + lobe_amplitude * (1 + cos(lobes * theta))`.
* `lobe_tube_walls: true` prints inner circular tube walls, creating the lobe void; `false` means the lobes alone are the outer wall (interior fully open for resin).
* When `lobe_hollow_void: false`, the pockets (teeth) between the lobed outer wall and the inner tube wall print **solid**.

## Resin injection mode

Set `resin_hole_diameter` (mm, default `0.0` = disabled) to enable resin injection: the tube bore is left open so you can pour resin into each tube after printing, and the resin fills the tube solid.

* `resin_hollow_interior: true` (default): the bore stays fully hollow on every layer, so resin fills the entire tube.
* `resin_hollow_interior: false`: core fill still prints on lower layers; the tube top is left open as the injection port.

`resin_hole_surfaces` controls which part surfaces get a hole over each tube: `"top"`, `"bottom"`, `"both"`, or `"none"`. The hole is punched through all solid surfaces so the channel is continuous; a single-wall perimeter ring seals the rim on skin layers.

## Placement

* Auto-generated centered grid over the infill bounding box (`grid_spacing`); a tube is kept only where its footprint fits at least 2 layers.
* The centered grid yields an **odd** number of tubes (1, 3, 5, ...). For an even count (e.g. exactly 2 tubes), use `manual_coords`.
* On small parts, large `grid_spacing` or `wall_clearance` can yield zero tubes — lower them or use `manual_coords`.

## Troubleshooting

* **No tubes appear** — confirm the plugin capability is enabled and `slicing_pipeline_plugin` is set; check `rebar_debug.log` in the plugin directory (bbox, candidates, tube centers).
* **Zero/few tubes on small parts** — lower `grid_spacing` / `wall_clearance`, or place tubes with `manual_coords`.
* **No resin hole appears** — confirm `resin_hole_diameter > 0` and `resin_hole_surfaces` is not `"none"`.
* **Lobes not filled** — ensure `lobe_hollow_void` is unchecked and `lobe_tube_walls` is on (pockets only exist when there is an inner tube wall).
* **Debug log** — set `REBAR_DEBUG=0` to disable `rebar_debug.log`.

## Testing

No OrcaSlicer needed — a smoke test runs the slice-time capability against a stubbed plugin host with synthetic layers:

```bash
python -m venv .venv
.venv/bin/pip install shapely
.venv/bin/python tests/test_smoke.py
```

It covers circular, lobed, resin, lobe-pocket fill, skin/hole-ring placement, and the config UI.

## Repo contents

* `orca_rebar_tubes_any.py` — the entire plugin (slice-time capability + legacy G-code processor).
* `heavy_duty.json`, `high_torque.json`, `cube_2tubes_lobed_resin.json` — example configs.
* `tests/test_smoke.py` — standalone smoke test (stubbed `orca` host).
* `images/` — before/after screenshots (see `images/README.md`).
* `.gitignore` excludes `*.gcode` and `*.log`.
