# OrcaSlicer Reinforcement Tube Generator Plugin

An OrcaSlicer **plugin** that post-processes exported G-code to generate continuous, unbroken vertical reinforcement tubes across sparse infill, clips infill paths around each tube footprint (Shapely `STRtree`), and optionally punches resin-injection holes through the part's surfaces.

Runs at the `psGCodePostProcess` step and modifies the sliced G-code **in place**.

## Requirements

* OrcaSlicer with Python plugin support (plugin host provides the `orca` module)
* Python 3.12+ (declared in the PEP 723 header of `orca_rebar_tubes.py`)
* `shapely` (declared plugin dependency)
* G-code sliced with **relative extrusion (M83)** enabled

## Installation

1. In OrcaSlicer, open **Plugins** and install/point to `orca_rebar_tubes.py` (or this repo folder).
2. Enable the plugin and grant filesystem permissions when prompted (the plugin requests read/write access to your home directory).
3. Add the plugin to your slicer pipeline (print setting `slicing_pipeline_plugin`) or let the post-process capability run automatically.
4. Slice a part normally. The plugin rewrites the exported G-code in place.

> **Note:** processing is in place - the sliced file is overwritten. Keep backups if needed.

## Configuration

The plugin reads a JSON config entered in the plugin's config field. Precedence: built-in `TubeParams` defaults -> JSON config. Legacy aliases `core_flow`, `plug_flow`, `z_hop` are remapped to `core_flow_multiplier`, `plug_flow_multiplier`, `z_hop_override`. Unknown keys are ignored. Some values are clamped (see table).

### Parameter Reference

| Parameter | Type | Default | Description |
|---|---|---|---|
| `diameter` | float (mm) | `6.0` | Base outer diameter of each tube. The lobed valleys are tangent to `diameter / 2`; peaks extend beyond it by `2 * lobe_amplitude`. |
| `wall_count` | int | `2` | Number of concentric circular walls per tube (circular mode, and inner walls in lobed mode when `lobe_tube_walls` is true). |
| `grid_spacing` | float (mm) | `25.0` | Spacing between auto-placed tubes on the centered grid. Must be larger than the tube footprint plus clearance, or tubes overlap/reject. |
| `wall_clearance` | float (mm) | `1.5` | Minimum clearance kept from inner/overhang walls. Tubes whose footprint violates it on any layer are dropped. |
| `outer_wall_min_walls` | float (wall widths) | `1.0` | Minimum gap from the model's outside wall, in wall widths (clamped >= 0). `1.0` = at least one wall of clearance. |
| `interlock_overlap` | float (fraction of line width) | `0.20` | How much sparse infill overlaps into the active outer wall for interlock strength. 0 = no overlap (weakest). |
| `interlock_interval` | int (layers) | `2` | In circular mode, every N layers an extra outer flange wall is added (mechanical keying between layers). |
| `use_lobes` | bool | `false` | Enable lobed anti-rotation mode. Requires `interlock_lobes >= 3` and `lobe_amplitude > 0`, otherwise falls back to circular. |
| `interlock_lobes` | int | `6` | Number of radial lobes/teeth when lobed mode is active. |
| `lobe_amplitude` | float (mm) | `1.10` | Radial amplitude of each lobe (clamped >= 0). Peak radius = `diameter/2 + 2 * lobe_amplitude`. |
| `lobe_walls` | int | `2` | Concentric walls for the lobed perimeter (clamped >= 2). |
| `lobe_tube_walls` | bool | `true` | In lobed mode, also print inner circular tube walls, creating the lobe void between them. |
| `lobe_hollow_void` | bool | `false` | When true (lobed mode), skip lobe-pocket fill - leaves the lobe voids empty. |
| `lobe_hollow_core` | bool | `false` | When true (lobed mode), leave the center core empty (skip core fill and plug). |
| `hollow_layers` | int (layers) | `3` | Max consecutive hollow layers before core fill / lobe cycle repeats. Larger = more hollow, less interlock. |
| `core_flow_multiplier` | float | `1.05` | Flow multiplier for core and lobe-void fill (1.05 = 105%). |
| `plug_zhop` | float (mm) | `0.15` | Z-hop lift at the tube center when injecting the molten plug (clamped >= 0). |
| `plug_flow_multiplier` | float | `1.35` | Over-extrusion multiplier for the vertical molten center plug. |
| `closing_radius` | float (mm) | `8.0` | Morphological closing radius used to bridge infill gaps when building each layer's safe zone. Should be >= your sparse infill spacing. |
| `z_hop_override` | float or null | `null` | Override for travel Z-hop height (mm). `null` = use the slicer's `z_hop` from the G-code. |
| `resin_hole_diameter` | float (mm) | `0.0` | Resin injection hole diameter. `0` = resin mode disabled; `> 0` enables it. Must be smaller than the tube's inner bore diameter. |
| `resin_hollow_interior` | bool | `true` | With resin mode on: `true` = bore fully hollow on every layer (no core fill/plug) so resin fills the tube solid; `false` = core fill prints on lower layers, tube top left open as injection port. |
| `resin_hole_surfaces` | string | `"top"` | Which part surfaces get a hole over each tube: `"top"`, `"bottom"`, `"both"`, or `"none"`. Invalid values fall back to `"top"`. |
| `manual_coords` | list of `[x, y]` | `[]` | Exact tube placement in mm, bypassing the auto grid. Empty = auto grid. |

### Example Configs

* `heavy_duty.json` - circular, 8 mm tubes, 3 walls.
* `high_torque.json` - lobed, 4 mm tubes, 4 lobes, tight spacing (8.8 mm) and clearance (0.42 mm).
* `cube_2tubes_lobed_resin.json` - two 4 mm lobed tubes with manual placement and a 0.4 mm resin hole in the top surface.

## Tube Architectures

### Circular Mode (`"use_lobes": false`)
* Concentric circular walls (`wall_count`) around each tube center.
* Every `interlock_interval` layers, one extra outer flange wall.
* Every `hollow_layers + 1` layers, fills the inner core and injects an over-extruded Z-hop molten plug at the center.

### Lobed Anti-Rotation Mode (`"use_lobes": true`)
* Requires `interlock_lobes >= 3` and `lobe_amplitude > 0` (otherwise falls back to circular).
* `lobe_walls` (min 2) concentric lobed walls; valleys tangent to `diameter / 2`, peaks extend by `2 * lobe_amplitude`.
* Optionally prints inner circular tube walls (`lobe_tube_walls`).
* Cycles lobes across each `hollow_layers + 1` cycle, filling lobe pockets unless `lobe_hollow_void` is true.
* Fills the central core and Z-hop plug on the cycle unless `lobe_hollow_core` is true.

## Resin Injection Mode

Set `resin_hole_diameter` (mm, default `0.0` = disabled) to enable resin injection: the tube bore is left open so you can pour resin into each tube after printing, and the resin fills the tube solid.

* `resin_hollow_interior: true` (default): the bore stays fully hollow on every layer - no core fill or molten plug is printed, so resin fills the entire tube.
* `resin_hollow_interior: false`: core fill/plug still prints on lower layers, but the top layer of each tube is left open as the injection port.

The injection port is always left clear at the top of each tube when resin mode is active, in both circular and lobed modes.

`resin_hole_surfaces` controls which part surfaces get a hole punched over each tube bore so resin can reach it:

* `"top"` (default): a hole is punched through the part's Top surface layer(s) over each tube.
* `"bottom"`: a hole is punched through the Bottom surface layer(s).
* `"both"`: holes in both surfaces.
* `"none"`: no surface holes (bore stays sealed by the part's own surfaces).

The hole diameter equals `resin_hole_diameter`. Surface infill lines crossing the hole are split around it (the clip accounts for extrusion width, so the opening is exactly the requested diameter), and a **single-wall perimeter ring** is printed around each hole to seal the rim.

Because tubes are often embedded inside the part (they stop below the solid surface layers), the plugin also punches a **vertical resin channel** through the solid/surface layers between the tube ends and the model's actual top/bottom surface layers, so the bore connects to the surface hole.

## Placement

* Auto-generated centered grid over the sparse-infill bounding box (`grid_spacing`); a tube is kept only where its full footprint fits every layer's safe zone (morphological closing with `closing_radius`, minus wall exclusion from `outer_wall_min_walls` and `wall_clearance`).
* The auto grid is centered on the infill bounding box, so it yields an **odd** number of tubes (1, 3, 5, ...). For an even count (e.g. exactly 2 tubes), use `manual_coords`.
* `manual_coords` (`[[x, y], ...]`) bypasses the grid for exact placement.
* On small parts, large `grid_spacing` or `wall_clearance` can yield zero tubes - lower them or use `manual_coords`.

## Limitations

* **Relative extrusion only.** Input G-code must use M83; the processor hard-fails on M82.
* **OrcaSlicer G-code format.** Layer/feature parsing depends on OrcaSlicer markers (`;LAYER_CHANGE`, `;TYPE:`, `;Z:`, `;HEIGHT:`, footer markers). Format changes in future OrcaSlicer versions can break parsing.
* **In-place processing.** The sliced file is overwritten; there is no separate output file.
* **Tubes must be unbroken.** A tube run needs at least 2 contiguous layers where its footprint fits the safe zone; runs broken by wall exclusion are split into separate tubes.
* **Auto grid parity.** The centered grid always produces an odd tube count; use `manual_coords` for even counts.
* **Lobed mode gating.** `use_lobes` alone is not enough - `interlock_lobes >= 3` and `lobe_amplitude > 0` are required, else circular mode is used.
* **Resin hole sizing.** `resin_hole_diameter` must be smaller than the tube's inner bore, or the hole will be wider than the bore and defeat the perimeter ring.
* **Single material.** The plugin emits single-extruder moves; it does not handle multi-material or color-change G-code.
* **No cancellation/preview integration.** The plugin runs synchronously at post-process; large parts with many tubes can take noticeable time.

## Suggested Guidelines

* **Resin hole:** 0.3-0.5 mm is a good starting point for resin injection; keep it well below the bore diameter. Use `"both"` if you want to inject from either face, `"top"` for a single clean port.
* **Tube diameter vs. part size:** on a 30 mm cube, 4 mm tubes with `manual_coords` spaced ~15 mm apart fit comfortably; scale `diameter` and spacing with part size.
* **`closing_radius`** should be at least your sparse infill spacing so the safe zone bridges gaps between infill lines.
* **`interlock_overlap`** 0.20-0.25 gives strong mechanical interlock without excessive overlap into walls.
* **`hollow_layers`** 2-3 balances hollow (resin flow) against interlock frequency; lower = more frequent core/plug cycles.
* **Small parts:** reduce `grid_spacing` and `wall_clearance`, or place tubes with `manual_coords`.
* **Verify:** check the plugin's success summary (`Scheduled N tube(s) ... clipped N infill segment(s) ... punched N surface hole segment(s)`) and inspect the G-code or OrcaSlicer preview before printing.

## Troubleshooting

* **Error: absolute extrusion (M82)** - enable "Use relative E distances" in OrcaSlicer printer settings, re-slice, re-run.
* **Zero/few tubes on small parts** - increase `grid_spacing` on large parts or lower `grid_spacing`/`wall_clearance` on small ones; verify via the plugin summary and preview.
* **No resin hole appears** - confirm `resin_hole_diameter > 0`, `resin_hole_surfaces` is not `"none"`, and the tube actually reaches (or is channeled to) the model's surface layers; check the summary's `punched N surface hole segment(s)` count.
* **Infill collides with tube walls in preview** - raise `interlock_overlap` (~0.20-0.25) and tune `closing_radius` to your infill spacing.
* **Lobes not filled** - ensure `lobe_hollow_void: false`, `interlock_lobes >= 3`, `lobe_amplitude > 0`, and inspect a full `hollow_layers + 1` cycle.

## Testing

No OrcaSlicer needed - a smoke test runs the processor against a synthetic G-code fixture with a stubbed plugin host:

```bash
python -m venv .venv
.venv/bin/pip install shapely
.venv/bin/python tests/test_smoke.py
```

It verifies circular mode (tube scheduled across all layers, infill clipped, flange/core/plug markers present), lobed mode (lobe walls + void fill emitted), resin mode (hollow bore, surface holes, perimeter ring), embedded-tube channeling, and M82 rejection.

## Repo contents

* `orca_rebar_tubes.py` - the entire plugin (~1100 lines).
* `heavy_duty.json` - circular, 8 mm preset. `high_torque.json` - lobed, 4 mm preset. `cube_2tubes_lobed_resin.json` - two lobed tubes with resin hole.
* `tests/test_smoke.py` - standalone smoke test (stubbed `orca` host).
* `.gitignore` excludes `*.gcode` and `*.log`.
