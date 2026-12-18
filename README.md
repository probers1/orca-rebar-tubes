# OrcaSlicer Reinforcement Tube Generator Plugin

An OrcaSlicer **plugin** that post-processes exported G-code to generate continuous, unbroken vertical reinforcement tubes across sparse infill, and clips sparse infill paths around each tube footprint using Shapely `STRtree` spatial indexing.

Runs at the `psGCodePostProcess` step and modifies the sliced G-code **in place**.

## Requirements

* OrcaSlicer with Python plugin support (plugin host provides the `orca` module)
* Python 3.12+ (declared in the PEP 723 header of `orca_rebar_tubes.py`)
* `shapely` (declared plugin dependency)
* G-code sliced with **relative extrusion (M83)** enabled

## Installation

1. In OrcaSlicer, open **Plugins** (or Settings -> Plugin) and install/point to `orca_rebar_tubes.py` (or this repo folder).
2. Slice a part normally. The plugin runs automatically as a post-process step and rewrites the exported G-code in place.

> **Note:** processing is in place - the sliced file is overwritten. Keep backups if needed.

## Configuration

The plugin reads a JSON config (same keys as the old CLI presets). Precedence: built-in `TubeParams` defaults -> JSON config. Legacy aliases `core_flow`, `plug_flow`, `z_hop` are remapped; unknown keys are ignored.

Example (lobed, from `high_torque.json`):

```json
{
  "diameter": 4.0,
  "wall_count": 2,
  "grid_spacing": 8.8,
  "wall_clearance": 0.42,
  "outer_wall_min_walls": 1.0,
  "interlock_overlap": 0.25,
  "interlock_interval": 2,
  "use_lobes": true,
  "interlock_lobes": 4,
  "lobe_amplitude": 0.9,
  "lobe_walls": 2,
  "lobe_tube_walls": true,
  "lobe_hollow_void": false,
  "lobe_hollow_core": true,
  "hollow_layers": 2,
  "core_flow_multiplier": 1.08,
  "plug_zhop": 0.20,
  "plug_flow_multiplier": 1.40,
  "closing_radius": 6.0,
  "z_hop_override": null,
  "manual_coords": []
}
```

The authoritative parameter reference is `TubeParams` and `_apply_config_to_params()` in `orca_rebar_tubes.py`.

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

Set `resin_hole_diameter` (mm, default `0.0` = disabled) to enable resin injection: the tube bore is left open so you can pour resin into the top of each tube after printing, and the resin fills the tube solid.

* `resin_hollow_interior: true` (default): the bore stays fully hollow on every layer - no core fill or molten plug is printed, so resin fills the entire tube.
* `resin_hollow_interior: false`: core fill/plug still prints on lower layers, but the top layer of each tube is left open as the injection port.

The injection port is always left clear at the top of each tube when resin mode is active, in both circular and lobed modes.

Additionally, `resin_hole_surfaces` controls which part surfaces get a hole punched over each tube bore so resin can reach it:

* `"top"` (default): a hole is punched through the part's Top surface layer(s) over each tube.
* `"bottom"`: a hole is punched through the Bottom surface layer(s).
* `"both"`: holes in both surfaces.
* `"none"`: no surface holes (bore stays sealed by the part's own surfaces).

The hole diameter equals `resin_hole_diameter`. Surface infill lines crossing the hole are split around it, so the hole is a clean circular opening, and a single-wall perimeter ring is printed around each hole to seal the rim.

Because tubes are often embedded inside the part (they stop below the solid surface layers), the plugin also punches a vertical resin channel through the solid/surface layers between the tube ends and the model's actual top/bottom surface layers, so the bore connects to the surface hole.

```json
{ "resin_hole_diameter": 0.4, "resin_hollow_interior": true }
```

## Placement

* Auto-generated centered grid over the sparse-infill bounding box (`grid_spacing`); a tube is kept only where its full footprint fits every layer's safe zone (morphological closing with `closing_radius`, minus wall exclusion from `outer_wall_min_walls` and `wall_clearance`).
* `manual_coords` (`[[x, y], ...]`) bypasses the grid for exact placement.
* On small parts, large `grid_spacing` or `wall_clearance` can yield zero tubes - lower them or use `manual_coords`.

## Troubleshooting

* **Error: absolute extrusion (M82)** - enable "Use relative E distances" in OrcaSlicer printer settings, re-slice, re-run.
* **Zero/few tubes on small parts** - increase `grid_spacing` on large parts or lower `grid_spacing`/`wall_clearance` on small ones; verify via the plugin summary and preview.
* **Infill collides with tube walls in preview** - raise `interlock_overlap` (~0.20-0.25) and tune `closing_radius` to your infill spacing.
* **Lobes not filled** - ensure `lobe_hollow_void: false`, `interlock_lobes >= 3`, `lobe_amplitude > 0`, and inspect a full `hollow_layers + 1` cycle.

## Testing

No OrcaSlicer needed - a smoke test runs the processor against a synthetic G-code fixture with a stubbed plugin host:

```bash
python -m venv .venv
.venv/bin/pip install shapely
.venv/bin/python tests/test_smoke.py
```

It verifies circular mode (tube scheduled across all layers, infill clipped, flange/core/plug markers present), lobed mode (lobe walls + void fill emitted), and M82 rejection.

## Repo contents

* `orca_rebar_tubes.py` - the entire plugin (~1100 lines).
* `heavy_duty.json` - circular, 8 mm preset. `high_torque.json` - lobed, 4 mm preset.
* `tests/test_smoke.py` - standalone smoke test (stubbed `orca` host).
* `.gitignore` excludes `*.gcode` and `*.log`.
