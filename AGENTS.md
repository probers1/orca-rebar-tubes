# AGENTS.md

## Overview
- Standalone OrcaSlicer **plugin**, not the OrcaSlicer source. The whole application is `orca_rebar_tubes_any.py` (~1600 lines).
- Runs inside OrcaSlicer via the plugin API (`orca.base`, `orca.slicing.SlicingPipelineCapabilityBase`). There is **no CLI** — no argparse, no `main()`, no `__main__` block.
- Two operating modes:
  1. **Slice-time rewrite** (`RebarTubeSliceCapability`, ~line 1291): injects tube geometry at `posSlice`/`posPrepareInfill` so tubes appear in the preview and run on the Slice button. This is the primary mode.
  2. **Legacy G-code post-process** (`GCodeRebarProcessor`, ~line 95): rewrites exported G-code at `psGCodePostProcess`. Kept for reference but superseded by slice-time mode.
- Requires Python 3.12+ (PEP 723 metadata: `requires-python = ">=3.12"`) and `shapely` (declared in the `# /// script` header). The `orca` module is provided by the OrcaSlicer plugin host, not pip.
- No package manifest, build, lint, or CI. Smoke tests exist in `tests/test_smoke.py`.

## Commands
- Install as an OrcaSlicer plugin (OrcaSlicer -> Plugin/Settings, point at this repo or the single .py file), then slice normally. The slice-time capability injects tube geometry during slicing; tubes appear in the preview and print on the Slice button.
- Plugin config is JSON entered in the plugin's config field, applied through `_apply_config_to_params()` (same precedence/clamping rules as presets: unknown keys ignored, legacy aliases `core_flow`/`plug_flow`/`z_hop` remapped, `lobe_walls` clamped to >= 2).
- Smoke tests: `/tmp/opencode/rebar-test-venv/bin/python tests/test_smoke.py` (stubbed `orca` host, synthetic layers). Covers circular, lobed, resin, M82-rejection, and slice-time injection paths.
- Debug log: `rebar_debug.log` in the plugin dir (bbox, candidates, tube centers, per-layer skin flags).

## G-code input assumptions (legacy post-process mode)
- Input must use relative extrusion (`M83`); the processor exits with an error on `M82`. In OrcaSlicer, enable "Use relative E distances" and re-slice.
- Slicer settings are scraped from G-code comments (nozzle/filament diameter, `sparse_infill_line_width`, flow ratio, speeds, retraction, `z_hop`, max volumetric speed). Layer handling depends on OrcaSlicer markers `;LAYER_CHANGE`, `;TYPE:`, `;Z:`, `;HEIGHT:`, and footer markers `; EXECUTABLE_BLOCK_END` / `; filament used`.
- Tube G-code is injected before the layer's `Sparse infill`/`Top surface`/`Bottom surface` section. Overlapping sparse-infill moves are clipped with a Shapely `STRtree`.
- This mode is superseded by slice-time mode but kept for reference.

## Behavior and parameters (slice-time mode)
- `RebarTubeSliceCapability` runs at `posSlice` (inject tube footprint surfaces into `region.slices`) and `posPrepareInfill` (subtract bores/resin holes from fill surfaces).
- At `posSlice` the surfaces are UNTYPED (`is_top()`/`is_bottom()`/`is_solid()` all False), so skin layers are detected by index: layer 0 = bottom skin, layer n-1 = top skin. Tube walls are injected only on inner layers (idx 1…n-2).
- Lobed mode requires `use_lobes` AND `interlock_lobes >= 3` AND `lobe_amplitude > 0`; `lobe_walls` is clamped to at least 2. The lobed footprint is larger: `base_r + lobe_amp + line_width`.
- When `lobe_tube_walls=False`, the lobes ARE the outer wall (no inner circular tube walls), so the interior is fully open for resin to fill. When `True`, inner circular tube walls are also injected (creating the lobe void).
- Resin-hole ring: injected ONLY on skin layers (top/bottom), not through the tube interior. The hole itself is punched through all solid surfaces in `posPrepareInfill`, so the channel stays continuous without interior rings.
- Bore subtraction: only on `stInternal` sparse infill (skins stay solid except the small resin hole). In lobed mode with `lobe_tube_walls=False`, the bore is the lobed interior shape (inset by `lobe_walls * line_width`).
- Placement is an auto-generated centered grid over the infill bounding box; a tube is kept only where its footprint fits at least 2 layers. `manual_coords` bypasses the grid.
- `extra_perimeters` is additive to region `wall_loops`; set `extra_perimeters = max(0, wall_count - wall_loops)` for circular tubes, `max(0, max(2, lobe_walls) - wall_loops)` for lobed.

## Repo contents
- `heavy_duty.json`: circular, 8 mm preset. `high_torque.json`: lobed, 4 mm preset (4 lobes, spacing 8.8, clearance 0.42). `cube_2tubes_lobed_resin.json`: two lobed tubes via `manual_coords` with a 0.4 mm top resin hole.
- `README.md` documents plugin usage, config, and resin injection mode; treat `TubeParams` and `_apply_config_to_params()` in the source as the authoritative parameter reference.
- `tests/test_smoke.py`: standalone smoke test (stubbed `orca` host, synthetic layers) covering circular, lobed, resin, M82-rejection, and slice-time injection paths. Run with a venv containing shapely.
- `.gitignore` excludes `*.gcode` and `*.log`; sample G-code files are not tracked.
- `icon.png` (256×256) + `icon.svg`: bundled plugin icon (lobed tube cross-section); PNG is what Plugin Hub accepts, referenced by the PEP 723 header.
- `LICENSE` (MIT), `CHANGELOG.md`, `PUBLISHING.md`: OrcaCloud Plugin Hub publishing assets — `PUBLISHING.md` has the copy-paste listing values (name, description, SemVer version, compatible OrcaSlicer version, icon, plugin file, changelog, tags).
- PEP 723 header `[tool.orcaslicer.plugin]` carries identifier/name/summary/description/author/version/license/icon/keywords — keep in sync with the Plugin Hub listing; bump version whenever plugin files change.
- Deployed plugin dir: `/home/probers1/.var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer/orca_plugins/orca_rebar_tubes_any.py/orca_rebar_tubes_any.py` (re-copy after every fix).
