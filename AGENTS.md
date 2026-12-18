# AGENTS.md

## Overview
- Standalone OrcaSlicer **plugin**, not the OrcaSlicer source. The whole application is `orca_rebar_tubes.py` (~1100 lines).
- Runs inside OrcaSlicer at the `psGCodePostProcess` step via the plugin API (`orca.base`, `orca.slicing.SlicingPipelineCapabilityBase`). There is **no CLI** — no argparse, no `main()`, no `__main__` block. The old CLI usage in README.md is stale.
- Requires Python 3.12+ (PEP 723 metadata: `requires-python = ">=3.12"`) and `shapely` (declared in the `# /// script` header). The `orca` module is provided by the OrcaSlicer plugin host, not pip.
- No package manifest, test suite, build, lint, or CI.

## Commands
- Install as an OrcaSlicer plugin (OrcaSlicer -> Plugin/Settings, point at this repo or the single .py file), then slice normally; the plugin post-processes the exported G-code **in place** at `ctx.gcode_path`.
- Plugin config is JSON entered in the plugin's config field, applied through `_apply_config_to_params()` (same precedence/clamping rules as presets: unknown keys ignored, legacy aliases `core_flow`/`plug_flow`/`z_hop` remapped, `lobe_walls` clamped to >= 2).
- No automated tests. Verify a change by slicing a sample in OrcaSlicer and checking the plugin's success summary ("clipped N infill segment(s); N interior fill event(s)"), then inspect the G-code or OrcaSlicer preview.

## G-code input assumptions
- Input must use relative extrusion (`M83`); the processor exits with an error on `M82`. In OrcaSlicer, enable "Use relative E distances" and re-slice.
- Slicer settings are scraped from G-code comments (nozzle/filament diameter, `sparse_infill_line_width`, flow ratio, speeds, retraction, `z_hop`, max volumetric speed). Layer handling depends on OrcaSlicer markers `;LAYER_CHANGE`, `;TYPE:`, `;Z:`, `;HEIGHT:`, and footer markers `; EXECUTABLE_BLOCK_END` / `; filament used`. Format changes in OrcaSlicer can break parsing.
- Extrusion is computed from a capsule cross-section using parsed line width, layer height, and flow; over-extruded fills are feedrate-capped by `filament_max_volumetric_speed`.
- Tube G-code is injected before the layer's `Sparse infill`/`Top surface`/`Bottom surface` section. Overlapping sparse-infill moves are clipped with a Shapely `STRtree`.

## Behavior and parameters
- `GCodeRebarProcessor.process()` runs: parse config/layers -> build per-layer safe infill zones (morphological closing, then wall exclusion) -> schedule uninterrupted tube runs (contiguous layers, minimum 2) -> rewrite layers with tube moves.
- Lobed mode requires `use_lobes` AND `interlock_lobes >= 3` AND `lobe_amplitude > 0`; `lobe_walls` is clamped to at least 2. Otherwise circular mode is used.
- Placement is an auto-generated centered grid over the sparse-infill bounding box; a tube is kept only where its full footprint fits every layer's safe zone. On small parts, large `grid_spacing` or `wall_clearance` can produce zero/few tubes; `manual_coords` bypasses the grid.
- Tube comment markers in output: `;TYPE:Reinforcement tube wall`, `... (interlock flange)`, `... inner circular walls`, `... (N-lobe xM walls)`, `... core fill`, `... molten center plug`, `... lobe-void fill (lobes ...)`.
- Resin injection mode: `resin_hole_diameter > 0` enables it. With `resin_hollow_interior: true` (default) the bore is fully hollow (no core fill/plug) so resin fills the tube solid; with `false`, core fill prints on lower layers but each tube's top layer stays open as the injection port. Applies to both circular and lobed modes.
- Resin surface holes: `resin_hole_surfaces` (`"top"`/`"bottom"`/`"both"`/`"none"`, default `"top"`) punches a hole through the model's actual surface layers over each tube, plus a vertical channel through solid layers when the tube is embedded below the surface. Hole clip is buffered by half the extrusion width so the opening equals `resin_hole_diameter`; a single-wall perimeter ring (`;TYPE:Reinforcement tube hole perimeter`) seals each hole rim.

## Repo contents
- `heavy_duty.json`: circular, 8 mm preset. `high_torque.json`: lobed, 4 mm preset (4 lobes, spacing 8.8, clearance 0.42). `cube_2tubes_lobed_resin.json`: two lobed tubes via `manual_coords` with a 0.4 mm top resin hole.
- `README.md` documents plugin usage, config, and resin injection mode; treat `TubeParams` and `_apply_config_to_params()` in the source as the authoritative parameter reference.
- `tests/test_smoke.py`: standalone smoke test (stubbed `orca` host, synthetic G-code fixture) covering circular, lobed, resin, and M82-rejection paths. Run with a venv containing shapely.
- `.gitignore` excludes `*.gcode` and `*.log`; sample G-code files are not tracked.
