# AGENTS.md

## Overview
- This is a standalone OrcaSlicer G-code post-processor, not the OrcaSlicer source. The whole application is `orca_rebar_tubes.py` (~1300 lines).
- Requires Python 3.8+ and Shapely 2.x (`STRtree.query` is used as an index array). There is no package manifest, test suite, build, lint, or CI.
- `orcaslicer_g_code_reinforcement_tube_generator_readme.md` is the parameter/CLI reference. Keep it in sync with `TubeParams` and `main()`'s argparse setup. Its "Example JSON Preset (`high_torque.json`)" section is stale; the actual `high_torque.json` uses 4 lobes and different spacing/clearance values.

## Commands
```powershell
pip install shapely
python orca_rebar_tubes.py part.gcode --preset high_torque.json -o part_rebar.gcode
python orca_rebar_tubes.py part.gcode --preset high_torque.json --in-place
python orca_rebar_tubes.py --save-preset custom.json --diameter 6 --use-lobes
```

- Default output is `<input>_rebar.gcode`; `--in-place` overwrites the input.
- `run_rebar.bat <gcode>` is a wrapper with hardcoded `C:\dev\orcaSlicer` paths: it uses `high_torque.json`, runs with `--in-place` (overwrites the input), and writes output to `rebar_last_run.log`. Update the absolute paths if the repo moves.
- No automated tests. Verify a change by processing a sample and checking the 4-step stdout summary, especially `Unbroken vertical tubes scheduled` and `Infill segments clipped`, then inspect the generated G-code or OrcaSlicer preview.

## G-code input assumptions
- Input must use relative extrusion (`M83`). The script exits with code 1 on `M82`; in OrcaSlicer, enable "Use relative E distances" and re-slice.
- Slicer settings are scraped from G-code comments (nozzle/filament diameter, `sparse_infill_line_width`, flow ratio, speeds, retraction, `z_hop`, max volumetric speed). Layer handling depends on OrcaSlicer markers `;LAYER_CHANGE`, `;TYPE:`, `;Z:`, `;HEIGHT:`, and the footer markers `; EXECUTABLE_BLOCK_END` / `; filament used`. Format changes in OrcaSlicer can break parsing.
- Extrusion is computed from a capsule cross-section using the parsed line width, layer height, and flow; over-extruded fills are feedrate-capped by `filament_max_volumetric_speed`.
- Tube G-code is injected before the layer's `Sparse infill`/`Top surface`/`Bottom surface` section. Overlapping sparse-infill moves are clipped with a Shapely `STRtree`.

## Behavior and parameters
- `GCodeRebarProcessor.process()` runs: parse config/layers -> build per-layer safe infill zones (morphological closing, then wall exclusion) -> schedule uninterrupted tube runs (contiguous layers, minimum 2) -> rewrite layers with tube moves.
- Lobed mode requires `use_lobes` AND `interlock_lobes >= 3` AND `lobe_amplitude > 0`; `lobe_walls` is clamped to at least 2. Otherwise circular mode is used.
- Placement is an auto-generated centered grid over the sparse-infill bounding box, and a tube is kept only where its full footprint fits every layer's safe zone. On small parts, large `grid_spacing` or `wall_clearance` can produce zero/few tubes; `manual_coords` (`--coords`) bypasses the grid.
- Parameter precedence: built-in defaults -> `--preset` JSON -> explicit CLI flags. Legacy preset aliases `core_flow`, `plug_flow`, and `z_hop` are remapped; unknown preset keys warn and are ignored.

## Repo contents
- `heavy_duty.json`: circular, 8 mm preset. `high_torque.json`: lobed, 4 mm preset used by `run_rebar.bat`.
- `Cube_PLA.gcode` and related `.gcode` files are large sample input/output. Avoid overwriting or hand-editing them unless the task requires it; the batch wrapper in particular overwrites its input.
