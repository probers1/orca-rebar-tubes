#!/usr/bin/env python3
"""
Standalone G-Code Reinforcement Tube Generator (CLI)
- Generates continuous, unbroken vertical reinforcement tubes spanning the full
  vertical height of the infill region using morphological closing.
- Supports two distinct tube architectures:
  1. Standard Circular Mode (default, --use-lobes False):
     Concentric circular walls + alternating circular flange + periodic core fill
     and Z-hop molten center plug.
  2. Lobed Anti-Rotation Mode (--use-lobes / "use_lobes": true):
     Optionally prints inner circular tube walls (`lobe_tube_walls` / `--tube-walls`
     vs `--no-tube-walls`) and prints >= 2 concentric lobed walls whose valleys
     sit tangent to the tube's outer wall rather than intertwining with it.
     Cycles through all `0 .. interlock_lobes - 1` lobes within each
     `hollow_layers + 1` cycle so every requested lobe is filled.
     Supports independent toggles for lobe-pocket fill (`lobe_hollow_void` /
     `--hollow-void`) and center core fill (`lobe_hollow_core` / `--hollow-core`).
- Separates model outside wall clearance (`outer_wall_min_walls` * line_width,
  default 1.0 wall) from inner/overhang wall clearance (`wall_clearance` in mm)
  so tubes and lobes can reach within at least 1 wall of the outside wall.
- Orders active tubes by nearest-neighbor on each layer and uses Z-hop travel
  moves between tubes and clipped infill.
- Injects reinforcement tubes BEFORE sparse infill on each layer.
- Uses Shapely STRtree spatial indexing and cached polygons for fast infill
  clipping on multi-hundred-layer prints.
- Supports reusable JSON presets via --preset and --save-preset.
"""

import argparse
import json
import math
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Tuple

from shapely.geometry import LineString, MultiLineString, MultiPolygon, Point, Polygon
from shapely.ops import unary_union
from shapely.strtree import STRtree


@dataclass
class SlicerConfig:
    nozzle_diameter: float = 0.4
    filament_diameter: float = 1.75
    extrusion_multiplier: float = 1.0
    line_width: float = 0.42
    infill_speed: float = 6000.0        # mm/min
    wall_speed: float = 3600.0          # mm/min
    travel_speed: float = 18000.0     # mm/min
    z_travel_speed: float = 1200.0    # mm/min
    retract_length: float = 0.8         # mm
    retract_speed: float = 2400.0       # mm/min
    z_hop: float = 0.4                  # mm
    max_volumetric_speed: float = 15.0  # mm^3/s
    relative_e: bool = True


@dataclass
class TubeParams:
    diameter: float = 6.0               # Base outer diameter of tube (mm)
    wall_count: int = 2                 # Base number of concentric walls
    grid_spacing: float = 25.0          # Spacing between auto-placed tubes (mm)
    wall_clearance: float = 1.5         # Min clearance from inner/overhang walls (mm)
    outer_wall_min_walls: float = 1.0   # Min gap from model outside wall in wall widths (1.0 = >= 1 wall)
    interlock_overlap: float = 0.20     # Fraction of line_width infill overlaps into active outer wall
    interlock_interval: int = 2         # Standard mode: add extra outer flange wall every N layers
    use_lobes: bool = False             # Enable multi-wall lobed tube + staggered lobe-void fill
    interlock_lobes: int = 6            # Number of radial lobes/teeth when use_lobes is True
    lobe_amplitude: float = 1.10        # Radial amplitude (mm) of each lobe
    lobe_walls: int = 2                 # Concentric walls for the lobed perimeter (enforced >= 2)
    lobe_tube_walls: bool = True        # When using lobes, also print inner circular tube walls (creates lobe void)
    lobe_hollow_void: bool = False      # When True with use_lobes, skip lobe-pocket fill
    lobe_hollow_core: bool = False      # When True with use_lobes, leave center circular core empty (skip core & plug)
    hollow_layers: int = 3              # Max hollow skip layers before core / individual lobe repeats
    core_flow_multiplier: float = 1.05  # Flow multiplier for core & lobe-void fill (1.05 = 105%)
    plug_zhop: float = 0.15             # Slight Z-hop lift (mm) at tube center when injecting molten plug
    plug_flow_multiplier: float = 1.35  # Over-extrusion multiplier for the vertical molten center plug
    closing_radius: float = 8.0         # Morphological closing radius (mm) to bridge infill gaps
    z_hop_override: Optional[float] = None  # Optional override for travel Z-hop height (mm)
    manual_coords: List[Tuple[float, float]] = field(default_factory=list)


class GCodeRebarProcessor:
    def __init__(self, input_path: str, output_path: str, params: TubeParams):
        self.input_path = input_path
        self.output_path = output_path
        self.params = params
        self.config = SlicerConfig()
        self.lines: List[str] = []
        self._clip_poly_cache: Dict[Tuple[float, float, int], Polygon] = {}

    @property
    def lobes_enabled(self) -> bool:
        return (
            self.params.use_lobes
            and self.params.interlock_lobes >= 3
            and self.params.lobe_amplitude > 0.0
        )

    @property
    def effective_lobe_walls(self) -> int:
        return max(2, self.params.lobe_walls)

    def load_and_parse_config(self) -> None:
        with open(self.input_path, "r", encoding="utf-8", errors="replace") as f:
            self.lines = f.readlines()

        config_patterns = {
            "nozzle_diameter": r";\s*nozzle_diameter\s*=\s*([0-9.]+)",
            "filament_diameter": r";\s*filament_diameter\s*=\s*([0-9.]+)",
            "extrusion_multiplier": r";\s*filament_flow_ratio\s*=\s*([0-9.]+)",
            "line_width": r";\s*sparse_infill_line_width\s*=\s*([0-9.]+)",
            "retract_length": r";\s*retraction_length\s*=\s*([0-9.]+)",
            "z_hop": r";\s*z_hop\s*=\s*([0-9.]+)",
            "max_volumetric_speed": r";\s*filament_max_volumetric_speed\s*=\s*([0-9.]+)",
        }

        for line in self.lines:
            if line.startswith("M82"):
                self.config.relative_e = False
            elif line.startswith("M83"):
                self.config.relative_e = True

            for key, pattern in config_patterns.items():
                match = re.search(pattern, line)
                if match:
                    val = float(match.group(1))
                    if val >= 0:
                        if key == "z_hop" or val > 0:
                            setattr(self.config, key, val)

            m_infill = re.search(r";\s*sparse_infill_speed\s*=\s*([0-9.]+)", line)
            if m_infill:
                self.config.infill_speed = float(m_infill.group(1)) * 60.0

            m_wall = re.search(r";\s*inner_wall_speed\s*=\s*([0-9.]+)", line)
            if m_wall:
                self.config.wall_speed = float(m_wall.group(1)) * 60.0

            m_travel = re.search(r";\s*travel_speed\s*=\s*([0-9.]+)", line)
            if m_travel:
                self.config.travel_speed = float(m_travel.group(1)) * 60.0

            m_z_travel = re.search(r";\s*travel_speed_z\s*=\s*([0-9.]+)", line)
            if m_z_travel and float(m_z_travel.group(1)) > 0:
                self.config.z_travel_speed = float(m_z_travel.group(1)) * 60.0

            m_ret_spd = re.search(r";\s*retraction_speed\s*=\s*([0-9.]+)", line)
            if m_ret_spd:
                self.config.retract_speed = float(m_ret_spd.group(1)) * 60.0

        if self.params.z_hop_override is not None:
            self.config.z_hop = max(0.0, self.params.z_hop_override)

    def calc_extrusion(self, length: float, layer_height: float, width: float, mult: float = 1.0) -> float:
        """Capsule cross-section volumetric extrusion math matching OrcaSlicer."""
        if length <= 0 or layer_height <= 0:
            return 0.0
        area = (width - layer_height) * layer_height + math.pi * ((layer_height / 2.0) ** 2)
        volume = area * length * self.config.extrusion_multiplier * mult
        filament_area = math.pi * ((self.config.filament_diameter / 2.0) ** 2)
        return volume / filament_area

    def safe_feedrate(self, desired_f: float, layer_height: float, width: float, mult: float = 1.0) -> float:
        """Caps feedrate (mm/min) so volumetric flow respects filament_max_volumetric_speed even when over-extruding."""
        area = (width - layer_height) * layer_height + math.pi * ((layer_height / 2.0) ** 2)
        effective_area = area * mult
        if effective_area <= 0:
            return desired_f
        max_linear_speed_mm_s = self.config.max_volumetric_speed / effective_area
        return min(desired_f, max_linear_speed_mm_s * 60.0)

    @staticmethod
    def parse_gcode_coords(line: str) -> Dict[str, float]:
        code_part = line.split(";", 1)[0]
        coords = {}
        for axis in ("X", "Y", "Z", "E", "F"):
            m = re.search(rf"{axis}([-+]?[0-9]*\.?[0-9]+)", code_part)
            if m:
                coords[axis] = float(m.group(1))
        return coords

    def split_into_layers(self) -> Tuple[List[str], List[List[str]], List[str]]:
        header: List[str] = []
        layers: List[List[str]] = []
        footer: List[str] = []

        current_layer: List[str] = []
        in_layers = False
        in_footer = False

        for line in self.lines:
            if line.startswith(";LAYER_CHANGE"):
                if in_layers and current_layer:
                    layers.append(current_layer)
                in_layers = True
                current_layer = [line]
            elif line.startswith("; EXECUTABLE_BLOCK_END") or line.startswith("; filament used"):
                if in_layers and current_layer:
                    layers.append(current_layer)
                    current_layer = []
                in_layers = False
                in_footer = True
                footer.append(line)
            elif in_footer:
                footer.append(line)
            elif in_layers:
                current_layer.append(line)
            else:
                header.append(line)

        if in_layers and current_layer:
            layers.append(current_layer)

        return header, layers, footer

    def extract_layer_geometry(
        self, layer_lines: List[str], prev_z: float
    ) -> Tuple[float, float, List[LineString], List[LineString], List[LineString], List[LineString]]:
        cur_x, cur_y, cur_z = 0.0, 0.0, prev_z
        layer_height = 0.2
        feature_type = ""
        outer_wall_segments: List[LineString] = []
        inner_wall_segments: List[LineString] = []
        sparse_infill_segments: List[LineString] = []
        solid_infill_segments: List[LineString] = []

        for line in layer_lines:
            if line.startswith(";HEIGHT:"):
                layer_height = float(line.split(":")[1].strip())
            elif line.startswith(";Z:"):
                cur_z = float(line.split(":")[1].strip())
            elif line.startswith(";TYPE:"):
                feature_type = line.split(":", 1)[1].strip()
            elif line.startswith(("G0 ", "G1 ")):
                c = self.parse_gcode_coords(line)
                nx = c.get("X", cur_x)
                ny = c.get("Y", cur_y)
                nz = c.get("Z", cur_z)
                e_val = c.get("E", 0.0)

                if e_val > 0 and (nx != cur_x or ny != cur_y):
                    seg = LineString([(cur_x, cur_y), (nx, ny)])
                    if feature_type == "Outer wall":
                        outer_wall_segments.append(seg)
                    elif feature_type in ("Inner wall", "Overhang wall"):
                        inner_wall_segments.append(seg)
                    elif feature_type == "Sparse infill":
                        sparse_infill_segments.append(seg)
                    elif feature_type in ("Internal solid infill", "Bridge infill"):
                        solid_infill_segments.append(seg)

                cur_x, cur_y, cur_z = nx, ny, nz

        return (
            cur_z,
            layer_height,
            outer_wall_segments,
            inner_wall_segments,
            sparse_infill_segments,
            solid_infill_segments,
        )

    def _build_wall_exclusion(
        self, outer_walls: List[LineString], inner_walls: List[LineString]
    ) -> Optional[Polygon]:
        """
        Builds a combined wall exclusion mask with separate clearances for:
        - Model outside wall (`Outer wall`): at least `outer_wall_min_walls * w` from wall edge
        - Inner/overhang walls: `wall_clearance` from wall edge
        """
        w = self.config.line_width
        buffers: List[Polygon] = []

        if outer_walls:
            outer_gap = max(0.0, self.params.outer_wall_min_walls) * w
            buffers.append(unary_union(outer_walls).buffer((w / 2.0) + outer_gap))

        if inner_walls:
            buffers.append(
                unary_union(inner_walls).buffer((w / 2.0) + max(0.0, self.params.wall_clearance))
            )

        if not buffers:
            return None
        return unary_union(buffers)

    def compute_candidate_tube_centers(self, all_layers_data: List[dict]) -> List[Tuple[float, float]]:
        """Generates a centered grid of candidate tube centers across the infill bounding box."""
        if self.params.manual_coords:
            return self.params.manual_coords

        all_infill = []
        for ldata in all_layers_data:
            all_infill.extend(ldata["sparse_infill"])

        if not all_infill:
            return []

        merged = unary_union(all_infill)
        minx, miny, maxx, maxy = merged.bounds
        print(f"    Infill X/Y bounding box: X=[{minx:.1f}, {maxx:.1f}], Y=[{miny:.1f}, {maxy:.1f}]")

        spacing = self.params.grid_spacing
        span_x = maxx - minx
        span_y = maxy - miny

        mid_x = (minx + maxx) / 2.0
        mid_y = (miny + maxy) / 2.0

        half_steps_x = int(math.floor((span_x / 2.0) / spacing))
        half_steps_y = int(math.floor((span_y / 2.0) / spacing))

        xs = [mid_x + i * spacing for i in range(-half_steps_x, half_steps_x + 1)]
        ys = [mid_y + j * spacing for j in range(-half_steps_y, half_steps_y + 1)]

        return [(float(x), float(y)) for x in xs for y in ys]

    def build_safe_infill_zone(
        self,
        outer_walls: List[LineString],
        inner_walls: List[LineString],
        sparse_infill: List[LineString],
        solid_infill: List[LineString],
    ) -> Optional[Polygon]:
        """Uses morphological closing to bridge infill gaps while respecting outer/inner wall clearances."""
        combined_infill = sparse_infill + solid_infill
        if not combined_infill:
            return None

        r_close = self.params.closing_radius
        infill_union = unary_union(combined_infill)
        closed_infill = infill_union.buffer(r_close, join_style=2).buffer(-r_close, join_style=2)

        wall_exclusion = self._build_wall_exclusion(outer_walls, inner_walls)
        if wall_exclusion is not None:
            safe_zone = closed_infill.difference(wall_exclusion)
        else:
            safe_zone = closed_infill

        return safe_zone if not safe_zone.is_empty else None

    def _build_lobed_polygon_at_offset(
        self, cx: float, cy: float, radial_offset: float, inset_from_tip: float = 0.0
    ) -> Polygon:
        """
        Builds a closed lobed polygon whose valleys sit tangent to `base_outer_r + radial_offset`
        (minus `inset_from_tip` for inner lobed walls/clipping).
        At cos(k*theta) = -1 (valley): r = base_outer_r + radial_offset - inset_from_tip.
        At cos(k*theta) = +1 (peak):   r = base_outer_r + radial_offset - inset_from_tip + 2*A.
        """
        base_outer_r = self.params.diameter / 2.0
        amp = self.params.lobe_amplitude
        lobes = self.params.interlock_lobes
        segments = max(96, lobes * 20)

        pts = []
        for i in range(segments):
            theta = (2.0 * math.pi * i) / segments
            lobe_lift = amp * (1.0 + math.cos(lobes * theta))
            r = max(0.2, base_outer_r + radial_offset - inset_from_tip + lobe_lift)
            pts.append((cx + r * math.cos(theta), cy + r * math.sin(theta)))
        return Polygon(pts)

    def _build_lobe_wedge_mask(self, cx: float, cy: float, lobe_idx: int) -> Polygon:
        """Creates an angular sector mask covering only lobe `lobe_idx` (± pi / N around its peak angle)."""
        n = self.params.interlock_lobes
        max_r = (
            (self.params.diameter / 2.0)
            + (self.effective_lobe_walls * self.config.line_width)
            + (2.0 * self.params.lobe_amplitude)
            + 2.0
        )
        center_theta = (2.0 * math.pi * lobe_idx) / n
        half_span = math.pi / n
        arc_steps = 16

        pts = [(cx, cy)]
        for i in range(arc_steps + 1):
            theta = (center_theta - half_span) + (2.0 * half_span * i) / arc_steps
            pts.append((cx + max_r * math.cos(theta), cy + max_r * math.sin(theta)))
        return Polygon(pts)

    def _build_lobe_cycle_order(self) -> List[int]:
        """
        Builds a permutation of all `0 .. N-1` lobes ordered so consecutive picks
        step across opposite/distant sides of the tube and every lobe appears
        exactly once per cycle.
        """
        n = self.params.interlock_lobes
        if n <= 0:
            return []

        visited: List[bool] = [False] * n
        order: List[int] = []
        jump = (n // 2) if (n % 2 == 0 and n >= 4) else max(1, (n * 2) // 3)

        for start in range(n):
            if visited[start]:
                continue
            cur = start
            while not visited[cur]:
                visited[cur] = True
                order.append(cur)
                nxt = (cur + jump) % n
                if visited[nxt]:
                    for offset in range(1, n):
                        cand = (cur + offset) % n
                        if not visited[cand]:
                            cur = cand
                            break
                    else:
                        break
                else:
                    cur = nxt

        for idx in range(n):
            if idx not in order:
                order.append(idx)

        return order

    def _select_target_lobes_for_layer(self, layer_idx: int) -> List[int]:
        """
        Selects which lobe index(es) to fill on `layer_idx` so that:
        - Every lobe `0 .. N-1` is guaranteed to be filled within each cycle of
          `cycle = max(1, hollow_layers + 1)` layers (no lobe is left out).
        - No individual lobe exceeds `hollow_layers` skipped layers between fills.
        """
        n = self.params.interlock_lobes
        if n <= 0:
            return []
        if self.params.hollow_layers <= 0:
            return list(range(n))

        cycle = self.params.hollow_layers + 1
        lobes_per_layer = math.ceil(n / cycle)
        lobe_order = self._build_lobe_cycle_order()

        slot_in_cycle = layer_idx % cycle
        start_pos = (slot_in_cycle * lobes_per_layer) % n

        selected: List[int] = []
        for k in range(lobes_per_layer):
            idx = lobe_order[(start_pos + k) % n]
            if idx not in selected:
                selected.append(idx)

        if slot_in_cycle == cycle - 1:
            used_before = set()
            for prev_slot in range(cycle - 1):
                prev_start = (prev_slot * lobes_per_layer) % n
                for k in range(lobes_per_layer):
                    used_before.add(lobe_order[(prev_start + k) % n])
            used_before.update(selected)
            for idx in lobe_order:
                if idx not in used_before and idx not in selected:
                    selected.append(idx)

        return selected

    def resolve_unbroken_tube_schedules(
        self, layers_meta: List[dict], candidates: List[Tuple[float, float]]
    ) -> Tuple[Dict[int, List[Tuple[float, float]]], List[Tuple[Tuple[float, float], int, int]]]:
        """
        Determines continuous, unbroken vertical layer spans for each valid tube so
        there are zero breaks or missing layers inside the infill region.
        """
        w = self.config.line_width
        if self.lobes_enabled:
            num_lobe_walls = self.effective_lobe_walls
            max_outer_r = (
                (self.params.diameter / 2.0)
                + ((num_lobe_walls - 0.5) * w)
                + (w * 0.5)
                + (2.0 * self.params.lobe_amplitude)
            )
        else:
            max_outer_r = (self.params.diameter / 2.0) + w

        sparse_layer_indices = [
            idx for idx, meta in enumerate(layers_meta) if len(meta["sparse_infill"]) > 0
        ]
        if not sparse_layer_indices:
            return {}, []

        global_first_infill = min(sparse_layer_indices)
        global_last_infill = max(sparse_layer_indices)

        per_layer_tubes: Dict[int, List[Tuple[float, float]]] = {i: [] for i in range(len(layers_meta))}
        tube_summaries: List[Tuple[Tuple[float, float], int, int]] = []

        for cx, cy in candidates:
            footprint = Point(cx, cy).buffer(max_outer_r)

            valid_indices = []
            for idx in range(global_first_infill, global_last_infill + 1):
                sz = layers_meta[idx]["safe_zone"]
                if sz is not None and sz.contains(footprint):
                    valid_indices.append(idx)

            if not valid_indices:
                continue

            continuous_runs: List[Tuple[int, int]] = []
            run_start = valid_indices[0]
            prev_i = valid_indices[0]

            for curr_i in valid_indices[1:]:
                if curr_i == prev_i + 1:
                    prev_i = curr_i
                else:
                    gap_clear = True
                    for gap_i in range(prev_i + 1, curr_i):
                        w_excl = self._build_wall_exclusion(
                            layers_meta[gap_i]["outer_walls"], layers_meta[gap_i]["inner_walls"]
                        )
                        if w_excl is not None and w_excl.intersects(footprint):
                            gap_clear = False
                            break
                    if gap_clear:
                        prev_i = curr_i
                    else:
                        continuous_runs.append((run_start, prev_i))
                        run_start = curr_i
                        prev_i = curr_i

            continuous_runs.append((run_start, prev_i))

            for r_start, r_end in continuous_runs:
                if (r_end - r_start + 1) >= 2:
                    for layer_i in range(r_start, r_end + 1):
                        per_layer_tubes[layer_i].append((cx, cy))
                    tube_summaries.append(((cx, cy), r_start, r_end))

        return per_layer_tubes, tube_summaries

    def is_interlock_layer(self, layer_idx: int) -> bool:
        """Returns True on layers that get the extra outer interlocking flange wall (standard mode)."""
        if self.params.interlock_interval <= 0:
            return False
        return (layer_idx % self.params.interlock_interval) == 0

    def is_core_fill_layer(self, layer_idx: int) -> bool:
        """
        Leaves the central core hollow for `hollow_layers` consecutive layers,
        then fills the core on the next layer (cycle length = hollow_layers + 1).
        """
        if self.params.hollow_layers < 0:
            return False
        cycle = self.params.hollow_layers + 1
        return ((layer_idx + 1) % cycle) == 0

    def _get_tube_clip_polygon(self, cx: float, cy: float, extra_wall: int) -> Polygon:
        """Returns a cached clip polygon matching the outer boundary of the tube + lobes."""
        mode_flag = 2 if self.lobes_enabled else extra_wall
        key = (cx, cy, mode_flag)
        poly = self._clip_poly_cache.get(key)
        if poly is None:
            w = self.config.line_width
            overlap_inset = w * self.params.interlock_overlap
            if self.lobes_enabled:
                num_lobe_walls = self.effective_lobe_walls
                outer_wall_offset = (num_lobe_walls - 0.5) * w
                poly = self._build_lobed_polygon_at_offset(
                    cx, cy, radial_offset=outer_wall_offset + (w * 0.5), inset_from_tip=overlap_inset
                )
            else:
                base_outer_r = self.params.diameter / 2.0
                active_outer_r = base_outer_r + (w if extra_wall else 0.0)
                clip_r = max(0.5, active_outer_r - overlap_inset)
                poly = Point(cx, cy).buffer(clip_r, resolution=32)
            self._clip_poly_cache[key] = poly
        return poly

    @staticmethod
    def _order_tubes_nearest_neighbor(
        tubes: List[Tuple[float, float]], start_xy: Tuple[float, float]
    ) -> List[Tuple[float, float]]:
        """Greedily orders active_tubes by shortest Euclidean distance from current nozzle position."""
        if len(tubes) <= 1:
            return list(tubes)

        remaining = list(tubes)
        ordered: List[Tuple[float, float]] = []
        cx, cy = start_xy

        while remaining:
            nearest_idx = min(
                range(len(remaining)),
                key=lambda i: (remaining[i][0] - cx) ** 2 + (remaining[i][1] - cy) ** 2,
            )
            nxt = remaining.pop(nearest_idx)
            ordered.append(nxt)
            cx, cy = nxt

        return ordered

    def _travel_with_retract(
        self, x1: float, y1: float, x2: float, y2: float, cur_z: float
    ) -> List[str]:
        """Performs retraction, Z-hop lift, XY travel, Z-hop restore, and unretraction."""
        dist = math.hypot(x2 - x1, y2 - y1)
        if dist < 0.8:
            return [f"G0 X{x2:.3f} Y{y2:.3f} F{self.config.travel_speed:.1f}\n"]

        cmds = [f"G1 E-{self.config.retract_length:.4f} F{self.config.retract_speed:.1f}\n"]
        use_zhop = self.config.z_hop > 0.0 and cur_z > 0.0
        if use_zhop:
            hop_z = cur_z + self.config.z_hop
            cmds.append(f"G0 Z{hop_z:.3f} F{self.config.z_travel_speed:.1f}\n")

        cmds.append(f"G0 X{x2:.3f} Y{y2:.3f} F{self.config.travel_speed:.1f}\n")

        if use_zhop:
            cmds.append(f"G0 Z{cur_z:.3f} F{self.config.z_travel_speed:.1f}\n")

        cmds.append(f"G1 E{self.config.retract_length:.4f} F{self.config.retract_speed:.1f}\n")
        return cmds

    def _emit_polygon_ring(
        self,
        poly: Polygon,
        layer_height: float,
        width: float,
        feedrate: float,
        cur_z: float,
        cur_x: float,
        cur_y: float,
        flow_mult: float = 1.0,
    ) -> Tuple[List[str], float, float]:
        """Emits G1 extrusion moves around a Polygon's exterior boundary."""
        coords = list(poly.exterior.coords)
        if len(coords) < 2:
            return [], cur_x, cur_y

        sx, sy = coords[0]
        out = self._travel_with_retract(cur_x, cur_y, sx, sy, cur_z)
        out.append(f"G1 F{feedrate:.1f}\n")

        px, py = sx, sy
        for nx, ny in coords[1:]:
            dist = math.hypot(nx - px, ny - py)
            e = self.calc_extrusion(dist, layer_height, width, flow_mult)
            if e > 0:
                out.append(f"G1 X{nx:.3f} Y{ny:.3f} E{e:.5f}\n")
            px, py = nx, ny
        return out, px, py

    def _emit_core_fill_and_plug(
        self,
        cx: float,
        cy: float,
        core_inner_r: float,
        layer_height: float,
        cur_z: float,
        cur_x: float,
        cur_y: float,
    ) -> Tuple[List[str], float, float]:
        """Fills the central circular core cylinder and injects an over-extruded Z-hop molten plug."""
        w = self.config.line_width
        core_f = self.safe_feedrate(
            self.config.infill_speed, layer_height, w, self.params.core_flow_multiplier
        )
        plug_f = self.safe_feedrate(
            self.config.infill_speed * 0.4, layer_height, w, self.params.plug_flow_multiplier
        )

        gcode: List[str] = [";TYPE:Reinforcement tube core fill\n"]
        core_r = core_inner_r - (w * 0.2)
        while core_r >= (w * 0.35):
            ring_poly = Point(cx, cy).buffer(core_r, resolution=24)
            ring_cmds, cur_x, cur_y = self._emit_polygon_ring(
                ring_poly,
                layer_height,
                w,
                core_f,
                cur_z,
                cur_x,
                cur_y,
                self.params.core_flow_multiplier,
            )
            gcode.extend(ring_cmds)
            core_r -= w * 0.85

        gcode.append(";TYPE:Reinforcement tube molten center plug\n")
        gcode.extend(self._travel_with_retract(cur_x, cur_y, cx, cy, cur_z))

        plug_span = max(w * 1.2, core_inner_r * 1.5)
        plug_e = self.calc_extrusion(
            plug_span, layer_height, w, self.params.plug_flow_multiplier
        )

        if self.params.plug_zhop > 0.0 and cur_z > 0.0:
            hop_z = cur_z + self.params.plug_zhop
            gcode.append(f"G1 Z{hop_z:.3f} E{plug_e * 0.5:.5f} F{plug_f:.1f}\n")
            gcode.append(
                f"G1 X{cx + 0.05:.3f} Y{cy:.3f} Z{cur_z:.3f} E{plug_e * 0.5:.5f} F{plug_f:.1f}\n"
            )
        else:
            gcode.append(
                f"G1 X{cx + 0.05:.3f} Y{cy:.3f} E{plug_e:.5f} F{plug_f:.1f}\n"
            )

        return gcode, cx + 0.05, cy

    def _generate_lobed_tube_gcode(
        self,
        center: Tuple[float, float],
        layer_idx: int,
        layer_height: float,
        cur_z: float,
        last_xy: Tuple[float, float],
    ) -> Tuple[List[str], Tuple[float, float], bool]:
        """
        Lobed tube architecture (active ONLY when --use-lobes is selected):
        1. Prints circular tube walls (`wall_count`) when `lobe_tube_walls` is True.
        2. Prints >= 2 concentric lobed walls whose valleys sit tangent to the tube's
           outer wall rather than intertwining with it.
        3. Fills K = ceil(lobes / (hollow_layers + 1)) opposite/evenly-spaced lobe
           pockets per layer (covering all `0 .. N-1` lobes across each cycle) unless
           `lobe_hollow_void` is True.
        4. Fills the central circular core + Z-hop plug on cycle unless
           `lobe_hollow_core` is True.
        """
        cx, cy = center
        w = self.config.line_width
        base_outer_r = self.params.diameter / 2.0
        num_lobe_walls = self.effective_lobe_walls
        wall_f = self.safe_feedrate(self.config.wall_speed, layer_height, w)
        fill_f = self.safe_feedrate(
            self.config.infill_speed, layer_height, w, self.params.core_flow_multiplier
        )

        flags = []
        if self.params.lobe_tube_walls:
            flags.append("+tube-walls")
        if self.params.lobe_hollow_void:
            flags.append("hollow-lobes")
        if self.params.lobe_hollow_core:
            flags.append("hollow-core")
        tags_str = f" ({', '.join(flags)})" if flags else ""

        gcode: List[str] = [
            f";TYPE:Reinforcement tube wall ({self.params.interlock_lobes}-lobe x{num_lobe_walls} walls{tags_str})\n"
        ]
        cur_x, cur_y = last_xy
        filled_this_layer = False

        innermost_tube_r = base_outer_r
        if self.params.lobe_tube_walls and self.params.wall_count > 0:
            gcode.append(";TYPE:Reinforcement tube inner circular walls\n")
            for wall_i in range(self.params.wall_count):
                r = base_outer_r - (w / 2.0) - (wall_i * w)
                if r <= w * 0.55:
                    break
                innermost_tube_r = r - (w / 2.0)
                tube_ring_poly = Point(cx, cy).buffer(r, resolution=32)
                ring_cmds, cur_x, cur_y = self._emit_polygon_ring(
                    tube_ring_poly, layer_height, w, wall_f, cur_z, cur_x, cur_y, 1.0
                )
                gcode.extend(ring_cmds)

        innermost_lobe_poly: Optional[Polygon] = None
        for wall_i in range(num_lobe_walls):
            lobe_wall_offset = (wall_i + 0.5) * w
            lobe_wall_poly = self._build_lobed_polygon_at_offset(
                cx, cy, radial_offset=lobe_wall_offset, inset_from_tip=0.0
            )
            if wall_i == 0:
                innermost_lobe_poly = lobe_wall_poly

            ring_cmds, cur_x, cur_y = self._emit_polygon_ring(
                lobe_wall_poly, layer_height, w, wall_f, cur_z, cur_x, cur_y, 1.0
            )
            gcode.extend(ring_cmds)

        if self.params.lobe_tube_walls and self.params.wall_count > 0:
            core_boundary_r = max(w * 0.35, innermost_tube_r)
        else:
            core_boundary_r = max(w * 0.6, base_outer_r - (num_lobe_walls * w))
        void_inner_r = base_outer_r - (w * 0.1)

        if not self.params.lobe_hollow_void:
            target_lobes = self._select_target_lobes_for_layer(layer_idx)
            if target_lobes and innermost_lobe_poly is not None and not innermost_lobe_poly.is_empty:
                filled_this_layer = True
                lobe_labels = ",".join(str(idx + 1) for idx in target_lobes)
                gcode.append(
                    f";TYPE:Reinforcement tube lobe-void fill (lobes {lobe_labels}/{self.params.interlock_lobes})\n"
                )
                void_mask = Point(cx, cy).buffer(void_inner_r, resolution=32)
                all_lobe_voids = innermost_lobe_poly.difference(void_mask)

                peak_tip_r = base_outer_r + (0.5 * w) + (2.0 * self.params.lobe_amplitude) - (w * 0.5)

                for target_lobe in target_lobes:
                    wedge_mask = self._build_lobe_wedge_mask(cx, cy, target_lobe)
                    single_lobe_void = all_lobe_voids.intersection(wedge_mask)

                    step_offset = w * 0.5
                    while step_offset <= (self.params.lobe_amplitude * 2.0):
                        pocket_rings = single_lobe_void.buffer(-step_offset, join_style=1)
                        if pocket_rings.is_empty:
                            break
                        geoms = (
                            list(pocket_rings.geoms)
                            if isinstance(pocket_rings, MultiPolygon)
                            else [pocket_rings]
                        )
                        for poly in geoms:
                            if poly.length < w * 0.8:
                                continue
                            ring_cmds, cur_x, cur_y = self._emit_polygon_ring(
                                poly,
                                layer_height,
                                w,
                                fill_f,
                                cur_z,
                                cur_x,
                                cur_y,
                                self.params.core_flow_multiplier,
                            )
                            gcode.extend(ring_cmds)
                        step_offset += w * 0.85

                    if peak_tip_r > void_inner_r + (w * 0.3):
                        theta = (2.0 * math.pi * target_lobe) / self.params.interlock_lobes
                        r_start = void_inner_r + (w * 0.15)
                        sx = cx + r_start * math.cos(theta)
                        sy = cy + r_start * math.sin(theta)
                        ex = cx + peak_tip_r * math.cos(theta)
                        ey = cy + peak_tip_r * math.sin(theta)
                        seg_len = math.hypot(ex - sx, ey - sy)
                        if seg_len >= w * 0.5:
                            gcode.extend(
                                self._travel_with_retract(cur_x, cur_y, sx, sy, cur_z)
                            )
                            e_val = self.calc_extrusion(
                                seg_len, layer_height, w, self.params.core_flow_multiplier
                            )
                            gcode.append(
                                f"G1 X{ex:.3f} Y{ey:.3f} E{e_val:.5f} F{fill_f:.1f}\n"
                            )
                            cur_x, cur_y = ex, ey

        if (
            not self.params.lobe_hollow_core
            and self.is_core_fill_layer(layer_idx)
            and core_boundary_r > (w * 0.35)
        ):
            filled_this_layer = True
            core_cmds, cur_x, cur_y = self._emit_core_fill_and_plug(
                cx, cy, core_boundary_r, layer_height, cur_z, cur_x, cur_y
            )
            gcode.extend(core_cmds)

        return gcode, (cur_x, cur_y), filled_this_layer

    def generate_tube_gcode(
        self,
        center: Tuple[float, float],
        layer_idx: int,
        layer_height: float,
        cur_z: float,
        last_xy: Tuple[float, float],
    ) -> Tuple[List[str], Tuple[float, float], bool]:
        """
        Dispatches to lobed multi-wall + rotating opposite-lobe fill ONLY when
        --use-lobes is enabled; otherwise runs the exact circular tube logic unchanged.
        """
        if self.lobes_enabled:
            return self._generate_lobed_tube_gcode(
                center, layer_idx, layer_height, cur_z, last_xy
            )

        cx, cy = center
        w = self.config.line_width
        base_outer_r = self.params.diameter / 2.0
        extra_wall = 1 if self.is_interlock_layer(layer_idx) else 0
        total_walls = self.params.wall_count + extra_wall

        active_outer_r = base_outer_r + (w if extra_wall else 0.0)

        gcode: List[str] = []
        cur_x, cur_y = last_xy
        core_filled = False

        wall_f = self.safe_feedrate(self.config.wall_speed, layer_height, w)

        if extra_wall:
            gcode.append(";TYPE:Reinforcement tube wall (interlock flange)\n")
        else:
            gcode.append(";TYPE:Reinforcement tube wall\n")

        innermost_r = base_outer_r
        for wall_i in range(total_walls):
            r = active_outer_r - (w / 2.0) - (wall_i * w)
            if r <= w * 0.55:
                break
            innermost_r = r - (w / 2.0)

            ring = Point(cx, cy).buffer(r, resolution=32).exterior
            coords = list(ring.coords)
            start_x, start_y = coords[0]

            gcode.extend(self._travel_with_retract(cur_x, cur_y, start_x, start_y, cur_z))
            gcode.append(f"G1 F{wall_f:.1f}\n")

            px, py = start_x, start_y
            for nx, ny in coords[1:]:
                dist = math.hypot(nx - px, ny - py)
                e = self.calc_extrusion(dist, layer_height, w)
                if e > 0:
                    gcode.append(f"G1 X{nx:.3f} Y{ny:.3f} E{e:.5f}\n")
                px, py = nx, ny
            cur_x, cur_y = px, py

        if self.is_core_fill_layer(layer_idx) and innermost_r > (w * 0.35):
            core_filled = True
            core_cmds, cur_x, cur_y = self._emit_core_fill_and_plug(
                cx, cy, innermost_r, layer_height, cur_z, cur_x, cur_y
            )
            gcode.extend(core_cmds)

        return gcode, (cur_x, cur_y), core_filled

    def rewrite_layer(
        self,
        layer_idx: int,
        layer_lines: List[str],
        layer_z: float,
        layer_height: float,
        active_tubes: List[Tuple[float, float]],
    ) -> Tuple[List[str], int, int]:
        """
        Orders active_tubes by nearest-neighbor from the nozzle position at the start of
        sparse infill, injects tube walls (+ core/lobe fills) with Z-hop travel moves,
        and clips sparse infill via Shapely STRtree spatial indexing.
        """
        if not active_tubes:
            return layer_lines, 0, 0

        w = self.config.line_width
        extra_wall = 1 if self.is_interlock_layer(layer_idx) else 0

        tube_polys = [self._get_tube_clip_polygon(cx, cy, extra_wall) for cx, cy in active_tubes]
        clip_tree = STRtree(tube_polys)

        out_lines: List[str] = []
        feature_type = ""
        cur_x, cur_y, cur_z = 0.0, 0.0, layer_z
        infill_f = self.safe_feedrate(self.config.infill_speed, layer_height, w)
        clipped_count = 0
        cores_filled = 0
        tubes_injected = False

        def inject_all_tubes(start_x: float, start_y: float) -> Tuple[float, float]:
            nonlocal cores_filled, tubes_injected
            ordered_tubes = self._order_tubes_nearest_neighbor(active_tubes, (start_x, start_y))
            px, py = start_x, start_y
            for tube_center in ordered_tubes:
                tube_gcode, (px, py), filled = self.generate_tube_gcode(
                    tube_center, layer_idx, layer_height, cur_z, (px, py)
                )
                if filled:
                    cores_filled += 1
                out_lines.extend(tube_gcode)
            tubes_injected = True
            return px, py

        for line in layer_lines:
            if line.startswith(";Z:"):
                cur_z = float(line.split(":")[1].strip())
                out_lines.append(line)
                continue

            if line.startswith(";TYPE:"):
                new_feature = line.split(":", 1)[1].strip()
                if not tubes_injected and new_feature in ("Sparse infill", "Top surface", "Bottom surface"):
                    cur_x, cur_y = inject_all_tubes(cur_x, cur_y)

                feature_type = new_feature
                out_lines.append(line)
                continue

            if line.startswith(("G0 ", "G1 ")):
                c = self.parse_gcode_coords(line)
                nx = c.get("X", cur_x)
                ny = c.get("Y", cur_y)
                nz = c.get("Z", cur_z)
                e_val = c.get("E", 0.0)

                if feature_type == "Sparse infill" and e_val > 0 and (nx != cur_x or ny != cur_y):
                    seg = LineString([(cur_x, cur_y), (nx, ny)])
                    hit_indices = clip_tree.query(seg, predicate="intersects")
                    if len(hit_indices) > 0:
                        clipped_count += 1
                        if len(hit_indices) == 1:
                            local_clip = tube_polys[int(hit_indices[0])]
                        else:
                            local_clip = unary_union([tube_polys[int(i)] for i in hit_indices])

                        clipped = seg.difference(local_clip)
                        sub_lines = []
                        if isinstance(clipped, LineString) and not clipped.is_empty:
                            sub_lines = [clipped]
                        elif isinstance(clipped, MultiLineString):
                            sub_lines = [g for g in clipped.geoms if not g.is_empty]

                        px, py = cur_x, cur_y
                        for sub in sub_lines:
                            coords = list(sub.coords)
                            sx, sy = coords[0]
                            ex, ey = coords[-1]
                            if math.hypot(sx - px, sy - py) > 0.05:
                                out_lines.extend(self._travel_with_retract(px, py, sx, sy, cur_z))
                            new_e = self.calc_extrusion(sub.length, layer_height, w)
                            out_lines.append(f"G1 X{ex:.3f} Y{ey:.3f} E{new_e:.5f} F{infill_f:.1f}\n")
                            px, py = ex, ey

                        cur_x, cur_y, cur_z = nx, ny, nz
                        continue

                cur_x, cur_y, cur_z = nx, ny, nz

            out_lines.append(line)

        if not tubes_injected:
            cur_x, cur_y = inject_all_tubes(cur_x, cur_y)

        return out_lines, clipped_count, cores_filled

    def process(self) -> None:
        t0 = time.perf_counter()
        print(f"[1/4] Loading {self.input_path}...")
        self.load_and_parse_config()

        if not self.config.relative_e:
            print("ERROR: Input G-code uses absolute extrusion (M82). Enable 'Use relative E distances' (M83) in OrcaSlicer.")
            sys.exit(1)

        outer_gap_mm = max(0.0, self.params.outer_wall_min_walls) * self.config.line_width
        print(
            f"      Parsed config: nozzle={self.config.nozzle_diameter}mm, "
            f"line_width={self.config.line_width}mm, flow={self.config.extrusion_multiplier}, "
            f"retract={self.config.retract_length}mm, z_hop={self.config.z_hop}mm, "
            f"outer_wall_gap>={outer_gap_mm:.2f}mm ({self.params.outer_wall_min_walls:g}w), "
            f"inner_clearance={self.params.wall_clearance:.2f}mm"
        )
        if self.lobes_enabled:
            tube_walls_str = f"tube_walls={self.params.wall_count} (ON)" if self.params.lobe_tube_walls else "tube_walls=OFF"
            lobe_fill_str = "lobe_void=HOLLOW" if self.params.lobe_hollow_void else "lobe_void=FILLED"
            core_fill_str = "core=HOLLOW" if self.params.lobe_hollow_core else f"core=FILLED (every {max(1, self.params.hollow_layers + 1)} layers)"
            cycle = max(1, self.params.hollow_layers + 1)
            lobes_per_layer = math.ceil(self.params.interlock_lobes / cycle)
            print(
                f"      Tube config [LOBED MODE]: diameter={self.params.diameter}mm, "
                f"lobes={self.params.interlock_lobes} (amp={self.params.lobe_amplitude}mm, "
                f"lobe_walls={self.effective_lobe_walls}, {tube_walls_str}), "
                f"{lobe_fill_str} (~{lobes_per_layer} lobe(s)/layer across {cycle}-layer cycle), {core_fill_str}, "
                f"core_flow={self.params.core_flow_multiplier:.2f}x, "
                f"plug_zhop={self.params.plug_zhop}mm @ {self.params.plug_flow_multiplier:.2f}x"
            )
        else:
            print(
                f"      Tube config [CIRCULAR MODE]: diameter={self.params.diameter}mm, "
                f"walls={self.params.wall_count}, hollow_layers={self.params.hollow_layers} "
                f"(core fill every {self.params.hollow_layers + 1} layers), "
                f"core_flow={self.params.core_flow_multiplier:.2f}x, "
                f"plug_zhop={self.params.plug_zhop}mm @ {self.params.plug_flow_multiplier:.2f}x"
            )

        print("[2/4] Analyzing layer geometry & infill boundaries...")
        header, layers, footer = self.split_into_layers()
        prev_z = 0.0
        layers_meta = []

        for l_lines in layers:
            z, lh, outer_walls, inner_walls, sparse_inf, solid_inf = self.extract_layer_geometry(l_lines, prev_z)
            safe_zone = self.build_safe_infill_zone(outer_walls, inner_walls, sparse_inf, solid_inf)
            layers_meta.append({
                "lines": l_lines,
                "z": z,
                "lh": lh,
                "outer_walls": outer_walls,
                "inner_walls": inner_walls,
                "sparse_infill": sparse_inf,
                "solid_infill": solid_inf,
                "safe_zone": safe_zone,
            })
            prev_z = z

        print(f"      Total layers parsed: {len(layers_meta)}")

        print("[3/4] Scheduling unbroken vertical tubes & clipping infill (STRtree accelerated)...")
        candidates = self.compute_candidate_tube_centers(layers_meta)
        per_layer_tubes, tube_summaries = self.resolve_unbroken_tube_schedules(layers_meta, candidates)

        modified_layers: List[List[str]] = []
        total_tube_layers = 0
        total_clipped_segs = 0
        total_cores_filled = 0

        for idx, meta in enumerate(layers_meta):
            active_tubes = per_layer_tubes.get(idx, [])
            if active_tubes:
                total_tube_layers += 1

            new_layer_lines, clipped_cnt, cores_cnt = self.rewrite_layer(
                idx, meta["lines"], meta["z"], meta["lh"], active_tubes
            )
            total_clipped_segs += clipped_cnt
            total_cores_filled += cores_cnt
            modified_layers.append(new_layer_lines)

        print(f"      Unbroken vertical tubes scheduled: {len(tube_summaries)}")
        for (tx, ty), start_l, end_l in tube_summaries:
            z_start = layers_meta[start_l]["z"]
            z_end = layers_meta[end_l]["z"]
            print(
                f"        -> Tube at X={tx:.2f}, Y={ty:.2f} | "
                f"Layers {start_l + 1}..{end_l + 1} (Z={z_start:.2f}mm -> {z_end:.2f}mm, {end_l - start_l + 1} unbroken layers)"
            )
        print(
            f"      Layers with tubes: {total_tube_layers} | "
            f"Infill segments clipped: {total_clipped_segs} | "
            f"Interior fill events: {total_cores_filled}"
        )

        print(f"[4/4] Writing modified G-code to {self.output_path}...")
        with open(self.output_path, "w", encoding="utf-8") as f:
            f.writelines(header)
            for l_lines in modified_layers:
                f.writelines(l_lines)
            f.writelines(footer)

        elapsed = time.perf_counter() - t0
        print(f"Done in {elapsed:.2f}s! Drag '{self.output_path}' into OrcaSlicer to preview.")


def parse_coords_arg(raw: str) -> List[Tuple[float, float]]:
    if not raw:
        return []
    coords = []
    for pair in raw.split(";"):
        pair = pair.strip()
        if not pair:
            continue
        x_str, y_str = pair.split(",")
        coords.append((float(x_str.strip()), float(y_str.strip())))
    return coords


def load_preset_file(preset_path: str) -> dict:
    if not os.path.isfile(preset_path):
        print(f"Error: Preset file not found: {preset_path}", file=sys.stderr)
        sys.exit(1)
    with open(preset_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        print("Error: Preset JSON must be an object/dictionary.", file=sys.stderr)
        sys.exit(1)
    return data


def save_preset_file(preset_path: str, params: TubeParams) -> None:
    payload = asdict(params)
    payload["manual_coords"] = [[x, y] for x, y in params.manual_coords]
    with open(preset_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(f"Saved preset to '{preset_path}'.")


def main():
    parser = argparse.ArgumentParser(description="Standalone G-Code Reinforcement Tube Generator")
    parser.add_argument("input_gcode", nargs="?", help="Path to existing .gcode file")
    parser.add_argument("-o", "--output", help="Output .gcode path (default: <input>_rebar.gcode)")
    parser.add_argument("--in-place", action="store_true", help="Overwrite the input file directly")
    parser.add_argument("--preset", type=str, default="", help="Path to JSON preset file to load parameters from")
    parser.add_argument("--save-preset", type=str, default="", help="Save resolved parameters to a JSON preset file")
    parser.add_argument("--diameter", type=float, default=None, help="Base tube outer diameter in mm (default: 6.0)")
    parser.add_argument("--walls", type=int, default=None, help="Base concentric circular tube wall count (default: 2)")
    parser.add_argument("--spacing", type=float, default=None, help="Auto-grid spacing in mm (default: 25.0)")
    parser.add_argument("--clearance", type=float, default=None, help="Min clearance from inner/overhang walls in mm (default: 1.5)")
    parser.add_argument("--outer-wall-walls", type=float, default=None, help="Min gap from model outside wall in wall widths, e.g. 1.0 for >= 1 wall (default: 1.0)")
    parser.add_argument("--interlock-interval", type=int, default=None, help="Circular mode: add extra outer flange wall every N layers (default: 2)")
    parser.add_argument("--use-lobes", action="store_true", default=None, help="Enable multi-wall lobed tube + staggered opposite-lobe fill mode")
    parser.add_argument("--no-lobes", action="store_true", help="Disable lobed mode and use standard circular tubes")
    parser.add_argument("--interlock-lobes", type=int, default=None, help="Number of radial lobes/teeth when --use-lobes is active (default: 6)")
    parser.add_argument("--lobe-amplitude", type=float, default=None, help="Radial amplitude in mm of each lobe (default: 1.10)")
    parser.add_argument("--lobe-walls", type=int, default=None, help="Number of concentric lobed walls when --use-lobes is active, min 2 (default: 2)")
    parser.add_argument("--tube-walls", action="store_true", default=None, help="When using lobes, also print inner circular tube walls to create a lobe void")
    parser.add_argument("--no-tube-walls", action="store_true", help="When using lobes, omit inner circular tube walls")
    parser.add_argument("--hollow-void", action="store_true", default=None, help="When using lobes, leave lobe pockets hollow (skip lobe-void fill)")
    parser.add_argument("--fill-void", action="store_true", help="Re-enable lobe-void fill when using lobes")
    parser.add_argument("--hollow-core", action="store_true", default=None, help="When using lobes, leave center circular core empty (skip core & plug fill)")
    parser.add_argument("--fill-core", action="store_true", help="Re-enable center circular core & plug fill when using lobes")
    parser.add_argument("--hollow-layers", type=int, default=None, help="Max hollow skip layers before core / individual lobe repeats (default: 3)")
    parser.add_argument("--core-flow", type=float, default=None, help="Flow multiplier for core & lobe-void fill, e.g. 1.15 for 115%% (default: 1.05)")
    parser.add_argument("--plug-zhop", type=float, default=None, help="Slight Z-hop lift in mm when injecting molten center plug (default: 0.15)")
    parser.add_argument("--plug-flow", type=float, default=None, help="Over-extrusion multiplier for molten center plug, e.g. 1.35 for 135%% (default: 1.35)")
    parser.add_argument("--overlap", type=float, default=None, help="Infill-to-tube wall interlock overlap fraction (default: 0.20)")
    parser.add_argument("--closing-radius", type=float, default=None, help="Morphological closing radius in mm to bridge sparse infill gaps (default: 8.0)")
    parser.add_argument("--z-hop", type=float, default=None, help="Override Z-hop lift height in mm during travel moves (default: parsed from G-code)")
    parser.add_argument("--coords", type=str, default=None, help="Manual tube X,Y coordinates separated by semicolons, e.g. '110,110;135,110'")
    args = parser.parse_args()

    params = TubeParams()

    if args.preset:
        preset_data = load_preset_file(args.preset)
        print(f"Loaded preset from '{args.preset}'")
        if "core_flow" in preset_data and "core_flow_multiplier" not in preset_data:
            preset_data["core_flow_multiplier"] = preset_data.pop("core_flow")
        if "plug_flow" in preset_data and "plug_flow_multiplier" not in preset_data:
            preset_data["plug_flow_multiplier"] = preset_data.pop("plug_flow")
        if "z_hop" in preset_data and "z_hop_override" not in preset_data:
            preset_data["z_hop_override"] = preset_data.pop("z_hop")

        valid_fields = {f.name for f in TubeParams.__dataclass_fields__.values()}
        for k, v in preset_data.items():
            if k not in valid_fields:
                print(f"Warning: Ignoring unknown preset key '{k}'", file=sys.stderr)
                continue
            if k == "manual_coords" and isinstance(v, list):
                params.manual_coords = [(float(pt[0]), float(pt[1])) for pt in v]
            else:
                setattr(params, k, v)

    if args.diameter is not None:
        params.diameter = args.diameter
    if args.walls is not None:
        params.wall_count = args.walls
    if args.spacing is not None:
        params.grid_spacing = args.spacing
    if args.clearance is not None:
        params.wall_clearance = args.clearance
    if args.outer_wall_walls is not None:
        params.outer_wall_min_walls = max(0.0, args.outer_wall_walls)
    if args.interlock_interval is not None:
        params.interlock_interval = args.interlock_interval
    if args.use_lobes:
        params.use_lobes = True
    if args.no_lobes:
        params.use_lobes = False
    if args.interlock_lobes is not None:
        params.interlock_lobes = args.interlock_lobes
    if args.lobe_amplitude is not None:
        params.lobe_amplitude = max(0.0, args.lobe_amplitude)
    if args.lobe_walls is not None:
        params.lobe_walls = max(2, args.lobe_walls)
    if args.tube_walls:
        params.lobe_tube_walls = True
    if args.no_tube_walls:
        params.lobe_tube_walls = False
    if args.hollow_void:
        params.lobe_hollow_void = True
    if args.fill_void:
        params.lobe_hollow_void = False
    if args.hollow_core:
        params.lobe_hollow_core = True
    if args.fill_core:
        params.lobe_hollow_core = False
    if args.hollow_layers is not None:
        params.hollow_layers = args.hollow_layers
    if args.core_flow is not None:
        params.core_flow_multiplier = args.core_flow
    if args.plug_zhop is not None:
        params.plug_zhop = max(0.0, args.plug_zhop)
    if args.plug_flow is not None:
        params.plug_flow_multiplier = args.plug_flow
    if args.overlap is not None:
        params.interlock_overlap = args.overlap
    if args.closing_radius is not None:
        params.closing_radius = args.closing_radius
    if args.z_hop is not None:
        params.z_hop_override = args.z_hop
    if args.coords is not None:
        params.manual_coords = parse_coords_arg(args.coords)

    if args.save_preset:
        save_preset_file(args.save_preset, params)
        if not args.input_gcode:
            return

    if not args.input_gcode:
        parser.error("the following arguments are required: input_gcode (unless using --save-preset)")

    if not os.path.isfile(args.input_gcode):
        print(f"Error: File not found: {args.input_gcode}", file=sys.stderr)
        sys.exit(1)

    if args.in_place:
        output_path = args.input_gcode
    elif args.output:
        output_path = args.output
    else:
        base, ext = os.path.splitext(args.input_gcode)
        output_path = f"{base}_rebar{ext}"

    processor = GCodeRebarProcessor(args.input_gcode, output_path, params)
    processor.process()


if __name__ == "__main__":
    main()