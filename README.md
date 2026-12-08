# OrcaSlicer G-Code Reinforcement Tube Generator (`orca_rebar_tubes.py`)

A standalone Python post-processor for OrcaSlicer G-code that generates continuous, unbroken vertical reinforcement tubes across sparse infill layers and clips sparse infill paths around each tube footprint using Shapely `STRtree` spatial indexing.

## Requirements

* Python 3.8+

* `shapely` (`pip install shapely`)

* OrcaSlicer G-code sliced with **relative extrusion (`M83`)** enabled.

## Usage

### Basic CLI Examples

```
# Generate <input>_rebar.gcode using defaults
python C:\scripts\orca_rebar_tubes.py part.gcode

# Apply a JSON preset and write to a custom output file
python C:\scripts\orca_rebar_tubes.py part.gcode --preset C:\scripts\high_torque.json -o C:\scripts\part_rebar.gcode

# Overwrite input G-code in place
python C:\scripts\orca_rebar_tubes.py part.gcode --preset C:\scripts\high_torque.json --in-place

# Override specific preset values from the command line
python C:\scripts\orca_rebar_tubes.py part.gcode --preset C:\scripts\high_torque.json --use-lobes --hollow-core

# Save resolved parameters to a JSON preset file without processing G-code
python C:\scripts\orca_rebar_tubes.py --save-preset C:\scripts\custom_preset.json --diameter 6.0 --use-lobes --interlock-lobes 8

```

### Precedence Order

1. Built-in `TubeParams` defaults

2. JSON file loaded via `--preset`

3. Explicit CLI flags (which override preset values)

## Tube Architectures

### 1. Standard Circular Mode (`"use_lobes": false` / `--no-lobes`)

* Prints concentric circular walls (`wall_count`) around each scheduled tube center.

* Every `interlock_interval` layers, adds one extra outer circular flange wall (`+1` line width).

* Every `hollow_layers + 1` layers, fills the inner circular core and injects an over-extruded Z-hop molten plug at the center.

### 2. Lobed Anti-Rotation Mode (`"use_lobes": true` / `--use-lobes`)

* Prints `lobe_walls` (minimum `2`) concentric lobed walls whose valleys sit tangent to the outer wall of the base tube (`diameter / 2`) and whose peaks extend outward by `2 * lobe_amplitude`.

* Optionally prints inner circular tube walls (`lobe_tube_walls`: `true` by default) to define a distinct lobe pocket zone outside the tube wall and a central bore inside.

* Cycles through all `0 .. interlock_lobes - 1` lobes across each `hollow_layers + 1` layer cycle (`ceil(interlock_lobes / (hollow_layers + 1))` lobes per layer), filling opposite/evenly-spaced lobe pockets unless `lobe_hollow_void` is `true`.

* Fills the central circular core and Z-hop molten plug on the `hollow_layers + 1` cycle unless `lobe_hollow_core` is `true`.

## Parameters & CLI Flags Reference

### File, Preset & Placement Options

| JSON Key | CLI Flag | Type / Default | Description | 
| ----- | ----- | ----- | ----- | 
| *(positional)* | `input_gcode` | `str` (required unless `--save-preset`) | Path to the source `.gcode` file sliced with relative E (`M83`). | 
| *(none)* | `-o`, `--output` | `str` (`<input>_rebar.gcode`) | Destination path for the modified G-code file. | 
| *(none)* | `--in-place` | `bool` (`false`) | Overwrites `input_gcode` directly instead of creating a new file. | 
| *(none)* | `--preset` | `str` (`""`) | Path to a JSON preset file to load before applying CLI overrides. | 
| *(none)* | `--save-preset` | `str` (`""`) | Writes the resolved parameter set to a JSON file. Can run standalone without `input_gcode`. | 
| `manual_coords` | `--coords` | `list[[x, y]]` / `str` (`[]`) | Explicit `X,Y` tube centers (`"110,110;135,110"` on CLI or `[[110.0, 110.0], ...]` in JSON). When non-empty, bypasses automatic grid generation. | 
| `grid_spacing` | `--spacing` | `float` (`25.0`) | Center-to-center spacing (mm) of the auto-generated candidate grid across the sparse infill bounding box. | 
| `closing_radius` | `--closing-radius` | `float` (`8.0`) | Morphological closing radius (mm) applied to infill segments (`buffer(r).buffer(-r)`) to bridge sparse infill gaps when building the safe placement zone. | 

### Wall Clearance & Infill Clipping

| JSON Key | CLI Flag | Type / Default | Description | 
| ----- | ----- | ----- | ----- | 
| `outer_wall_min_walls` | `--outer-wall-walls` | `float` (`1.0`) | Minimum clearance from `Outer wall` segments expressed in multiples of `line_width` (e.g., `1.0` keeps tube/lobe footprints at least 1 wall thickness away from the model's outside wall). | 
| `wall_clearance` | `--clearance` | `float` (`1.5`) | Minimum clearance (mm) from `Inner wall` and `Overhang wall` segments when building the safe placement zone and checking vertical layer gaps. | 
| `interlock_overlap` | `--overlap` | `float` (`0.20`) | Fraction of `line_width` by which the infill clip boundary is inset inward so sparse infill lines terminate cleanly into/against the outer tube/lobe wall without gaps. | 

### Circular Tube & Core Fill Settings

| JSON Key | CLI Flag | Type / Default | Description | 
| ----- | ----- | ----- | ----- | 
| `diameter` | `--diameter` | `float` (`6.0`) | Base outer diameter (mm) of the tube. In lobed mode, lobe valleys sit tangent to `diameter / 2`. | 
| `wall_count` | `--walls` | `int` (`2`) | Number of concentric circular tube walls in circular mode, and number of inner circular tube walls in lobed mode when `lobe_tube_walls` is `true`. | 
| `interlock_interval` | `--interlock-interval` | `int` (`2`) | Circular mode only: adds an extra outer flange wall every `N` layers (`layer_idx % N == 0`). Set `<= 0` to disable. | 
| `hollow_layers` | `--hollow-layers` | `int` (`3`) | Number of consecutive hollow skip layers before filling the central core (cycle length = `hollow_layers + 1`) and before cycling through all lobes in lobed mode. | 
| `core_flow_multiplier` | `--core-flow` | `float` (`1.05`) | Extrusion flow multiplier (`1.05` = 105%) used for central core fill rings and lobe-pocket fill moves. | 
| `plug_flow_multiplier` | `--plug-flow` | `float` (`1.35`) | Over-extrusion multiplier (`1.35` = 135%) for the vertical molten center plug at the tube center. | 
| `plug_zhop` | `--plug-zhop` | `float` (`0.15`) | Z-hop lift (mm) applied during the molten center plug injection move (`0.0` disables the plug Z-hop). | 

### Lobed Anti-Rotation Mode Settings

| JSON Key | CLI Flag | Type / Default | Description | 
| ----- | ----- | ----- | ----- | 
| `use_lobes` | `--use-lobes` / `--no-lobes` | `bool` (`false`) | Enables lobed tube mode when `true` (and `interlock_lobes >= 3` and `lobe_amplitude > 0`). `--no-lobes` forces circular mode. | 
| `interlock_lobes` | `--interlock-lobes` | `int` (`6`) | Number of radial lobes/teeth around the perimeter when `use_lobes` is enabled (requires `>= 3`). | 
| `lobe_amplitude` | `--lobe-amplitude` | `float` (`1.10`) | Radial amplitude (mm) of each lobe; peak-to-valley radial lift is `2 * lobe_amplitude`. | 
| `lobe_walls` | `--lobe-walls` | `int` (`2`) | Number of concentric lobed walls printed around the perimeter (enforced minimum of `2`). | 
| `lobe_tube_walls` | `--tube-walls` / `--no-tube-walls` | `bool` (`true`) | In lobed mode, prints inner circular tube walls (`wall_count`) to separate the central bore from the outer lobe pockets. | 
| `lobe_hollow_void` | `--hollow-void` / `--fill-void` | `bool` (`false`) | In lobed mode, when `true`, skips lobe-pocket infill so lobe pockets remain open voids. | 
| `lobe_hollow_core` | `--hollow-core` / `--fill-core` | `bool` (`false`) | In lobed mode, when `true`, skips central core infill and the molten Z-hop plug so the center tube stays open/empty. | 

### Motion & Travel Overrides

| JSON Key | CLI Flag | Type / Default | Description | 
| ----- | ----- | ----- | ----- | 
| `z_hop_override` | `--z-hop` | `float | null` (`null`) | Overrides the Z-hop lift height (mm) parsed from the G-code during retracted travel moves between features/tubes. | 

### Legacy / Alias Keys Accepted in JSON Presets

For backward compatibility with earlier preset files, `--preset` also accepts:

* `"core_flow"` -> mapped to `core_flow_multiplier`

* `"plug_flow"` -> mapped to `plug_flow_multiplier`

* `"z_hop"` -> mapped to `z_hop_override`

## Troubleshooting

### Error: Input G-code uses absolute extrusion (`M82`)

* **Cause:** OrcaSlicer exported the file with `M82` instead of relative extrusion (`M83`).

* **Fix:** In OrcaSlicer, open **Printer Settings** -> **General** / **Extruder** -> enable **Use relative E distances** (`M83`), re-slice, and re-run the script.

* **Verify:** Re-running `orca_rebar_tubes.py` passes step `[1/4]` without exiting and prints `Unbroken vertical tubes scheduled`.

### Tubes Overlap Each Other or Only Center Tube Places on Small Parts

* **Cause:** Each lobed tube's outer radius reaches roughly `(diameter / 2) + (lobe_walls * line_width) + (2 * lobe_amplitude)`. A `grid_spacing` smaller than `2 * max_outer_r` causes adjacent footprints to collide, while a large spacing or high `wall_clearance` pushes outer grid points outside `safe_zone`.

* **Fix:** Increase `grid_spacing` to avoid tube-to-tube overlap on larger grids, or lower `grid_spacing` and `wall_clearance` on small test parts (such as a 30 mm cube) so outer positions stay inside `safe_zone` while keeping `outer_wall_min_walls` at `1.0` (at least 1 wall from the outside wall). For exact placement, set `manual_coords` explicitly.

* **Verify:** Check the `Infill X/Y bounding box` and `Unbroken vertical tubes scheduled` lines in the script output, then inspect the sliced preview in OrcaSlicer to confirm zero overlap and at least 1 wall gap from the outside wall.

### Sparse Infill Collides With Tube or Lobe Walls in OrcaSlicer Preview

* **Cause:** `interlock_overlap` is too small or `0.0`, or `closing_radius` did not bridge a wide sparse infill gap.

* **Fix:** Set `interlock_overlap` around `0.20`–`0.25` (inset by a fraction of `line_width`) and adjust `closing_radius` to match your sparse infill spacing.

* **Verify:** Confirm `Infill segments clipped` is greater than `0` in the script output and inspect a mid-height layer in OrcaSlicer's line-type preview to verify sparse infill stops cleanly at the tube/lobe boundary.

### Lobes Are Not Filled or Only Some Lobes Receive Infill

* **Cause:** `lobe_hollow_void` is set to `true`, `interlock_lobes` is less than `3`, `lobe_amplitude` is `0`, or you only inspected a single layer rather than a full `hollow_layers + 1` cycle.

* **Fix:** Ensure `"lobe_hollow_void": false`, `"use_lobes": true`, `interlock_lobes >= 3`, and `lobe_amplitude > 0`. Check across `hollow_layers + 1` consecutive layers, since lobes are distributed across the cycle (`ceil(interlock_lobes / (hollow_layers + 1))` per layer).

* **Verify:** Search the generated `.gcode` file for `;TYPE:Reinforcement tube lobe-void fill` across a full cycle to confirm all requested lobe indices (`1..N`) appear.

## Example JSON Preset (`high_torque.json`)

```
{
  "diameter": 4.0,
  "wall_count": 2,
  "grid_spacing": 9.5,
  "wall_clearance": 1.5,
  "outer_wall_min_walls": 1.0,
  "interlock_overlap": 0.25,
  "interlock_interval": 2,
  "use_lobes": true,
  "interlock_lobes": 8,
  "lobe_amplitude": 0.90,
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
