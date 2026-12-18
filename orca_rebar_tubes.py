# /// script
# requires-python = ">=3.12"
# dependencies = ["shapely"]
#
# [tool.orcaslicer.plugin]
# identifier = "orca_rebar_tubes"
# name = "Rebar Reinforcement Tubes"
# summary = "Continuous vertical reinforcement tubes injected at slice time, with resin injection and lobed anti-rotation mode."
# description = "Generates continuous, unbroken vertical reinforcement tubes at slice time, clips sparse infill around each tube, and optionally punches resin-injection holes through the part. Supports circular and lobed anti-rotation modes."
# author = "probers1"
# version = "1.1.0"
# license = "MIT"
# icon = "icon.svg"
# keywords = ["rebar", "reinforcement", "resin", "infill", "tubes", "slicing"]
# ///

"""
OrcaSlicer Python Plugin: Reinforcement Tube Generator (slice-time)
- Runs at slice time via `posSlice` / `posPrepareInfill` pipeline steps, so
  tubes are generated during slicing and appear in the G-code preview.
- Injects tube footprint surfaces into `region.slices` (walls via
  `extra_perimeters`), subtracts tube bores from fill surfaces (clipped
  sparse infill + hollow bore), adds solid core-fill surfaces on core layers,
  and punches resin injection holes through top/bottom surfaces.
- Supports Standard Circular Mode and Lobed Anti-Rotation Mode with tangent
  outer lobes, `outer_wall_min_walls`, `lobe_hollow_void`, `lobe_hollow_core`,
  and deterministic all-lobe cycle scheduling.
"""

import json
import math
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import orca
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Point, Polygon
from shapely.ops import unary_union
from shapely.strtree import STRtree

# Debug log file (written next to the plugin). Set REBAR_DEBUG=0 to disable.
_DEBUG_LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rebar_debug.log")

def _dbg(msg: str) -> None:
    if os.environ.get("REBAR_DEBUG", "1") == "0":
        return
    try:
        with open(_DEBUG_LOG_PATH, "a") as f:
            f.write(msg + "\n")
    except Exception:
        pass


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
    resin_hole_diameter: float = 0.0        # Resin injection hole diameter (mm); >0 enables resin mode
    resin_hollow_interior: bool = True      # When resin mode is on, leave bore hollow (skip core fill/plug) so resin fills it solid
    resin_hole_surfaces: str = "top"        # Which part surfaces get a hole over each tube: "top", "bottom", "both", or "none"
    manual_coords: List[Tuple[float, float]] = field(default_factory=list)


class GCodeRebarProcessor:
    def __init__(self, input_path: str, output_path: str, params: TubeParams):
        self.input_path = input_path
        self.output_path = output_path
        self.params = params
        self.config = SlicerConfig()
        self.lines: List[str] = []
        self._clip_poly_cache: Dict[Tuple[float, float, int], Polygon] = {}
        self.logs: List[str] = []

    def _log(self, msg: str) -> None:
        self.logs.append(msg)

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
        if length <= 0 or layer_height <= 0:
            return 0.0
        area = (width - layer_height) * layer_height + math.pi * ((layer_height / 2.0) ** 2)
        volume = area * length * self.config.extrusion_multiplier * mult
        filament_area = math.pi * ((self.config.filament_diameter / 2.0) ** 2)
        return volume / filament_area

    def safe_feedrate(self, desired_f: float, layer_height: float, width: float, mult: float = 1.0) -> float:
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
        if self.params.manual_coords:
            return self.params.manual_coords

        all_infill = []
        for ldata in all_layers_data:
            all_infill.extend(ldata["sparse_infill"])

        if not all_infill:
            return []

        merged = unary_union(all_infill)
        minx, miny, maxx, maxy = merged.bounds
        self._log(f"Infill X/Y bounding box: X=[{minx:.1f}, {maxx:.1f}], Y=[{miny:.1f}, {maxy:.1f}]")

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
        if self.params.interlock_interval <= 0:
            return False
        return (layer_idx % self.params.interlock_interval) == 0

    def is_core_fill_layer(self, layer_idx: int) -> bool:
        if self.params.hollow_layers < 0:
            return False
        cycle = self.params.hollow_layers + 1
        return ((layer_idx + 1) % cycle) == 0

    def _get_tube_clip_polygon(self, cx: float, cy: float, extra_wall: int) -> Polygon:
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
        is_top: bool = False,
    ) -> Tuple[List[str], Tuple[float, float], bool]:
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

        # Resin mode: hollow the bore (skip core fill/plug) so resin fills it solid,
        # and always leave the injection port clear at the top of the tube.
        resin_active = self.params.resin_hole_diameter > 0.0
        resin_skip_core = resin_active and (self.params.resin_hollow_interior or is_top)

        if (
            not resin_skip_core
            and not self.params.lobe_hollow_core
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
        is_top: bool = False,
    ) -> Tuple[List[str], Tuple[float, float], bool]:
        if self.lobes_enabled:
            return self._generate_lobed_tube_gcode(
                center, layer_idx, layer_height, cur_z, last_xy, is_top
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

        # Resin mode: hollow the bore (skip core fill/plug) so resin fills it solid,
        # and always leave the injection port clear at the top of the tube.
        resin_active = self.params.resin_hole_diameter > 0.0
        skip_core = resin_active and (self.params.resin_hollow_interior or is_top)

        if not skip_core and self.is_core_fill_layer(layer_idx) and innermost_r > (w * 0.35):
            core_filled = True
            core_cmds, cur_x, cur_y = self._emit_core_fill_and_plug(
                cx, cy, innermost_r, layer_height, cur_z, cur_x, cur_y
            )
            gcode.extend(core_cmds)

        return gcode, (cur_x, cur_y), core_filled

    def _punch_resin_holes(
        self,
        layer_lines: List[str],
        layer_idx: int,
        layer_z: float,
        layer_height: float,
        hole_centers: List[Tuple[float, float]],
    ) -> Tuple[List[str], int]:
        """Clip circular resin holes through surface/solid-infill lines over tube bores.

        hole_centers is the list of tube centers that need a hole on this layer.
        Returns (new_lines, holes_punched).
        """
        if not hole_centers or self.params.resin_hole_diameter <= 0.0:
            return layer_lines, 0

        hole_r = self.params.resin_hole_diameter / 2.0
        # Buffer by half the extrusion width so the hole reliably intersects the
        # surface fill lines (extruded lines have width, not zero thickness).
        clip_r = hole_r + (self.config.line_width / 2.0)
        hole_polys = [Point(c).buffer(clip_r, resolution=24) for c in hole_centers]
        clip_tree = STRtree(hole_polys)
        clip_types = (
            "Top surface", "Bottom surface",
            "Internal solid infill", "Bridge infill", "Sparse infill",
        )

        out_lines: List[str] = []
        feature_type = ""
        cur_x, cur_y, cur_z = 0.0, 0.0, layer_z
        surface_f = self.safe_feedrate(self.config.infill_speed, layer_height, self.config.line_width)
        punched = 0

        for line in layer_lines:
            if line.startswith(";Z:"):
                cur_z = float(line.split(":")[1].strip())
                out_lines.append(line)
                continue
            if line.startswith(";TYPE:"):
                feature_type = line.split(":", 1)[1].strip()
                out_lines.append(line)
                continue
            if feature_type in clip_types and line.startswith(("G0 ", "G1 ")):
                c = self.parse_gcode_coords(line)
                nx = c.get("X", cur_x)
                ny = c.get("Y", cur_y)
                nz = c.get("Z", cur_z)
                e_val = c.get("E", 0.0)
                if e_val > 0 and (nx != cur_x or ny != cur_y):
                    seg = LineString([(cur_x, cur_y), (nx, ny)])
                    hit = clip_tree.query(seg, predicate="intersects")
                    if len(hit) > 0:
                        local = (hole_polys[int(hit[0])] if len(hit) == 1
                                 else unary_union([hole_polys[int(i)] for i in hit]))
                        clipped = seg.difference(local)
                        if not clipped.is_empty:
                            subs = [clipped] if isinstance(clipped, LineString) else [
                                g for g in clipped.geoms if not g.is_empty
                            ]
                            if len(subs) != 1 or subs[0].length < seg.length - 1e-6:
                                punched += 1
                            px, py = cur_x, cur_y
                            for sub in subs:
                                coords = list(sub.coords)
                                sx, sy = coords[0]
                                ex, ey = coords[-1]
                                if math.hypot(sx - px, sy - py) > 0.05:
                                    out_lines.extend(self._travel_with_retract(px, py, sx, sy, cur_z))
                                new_e = self.calc_extrusion(sub.length, layer_height, self.config.line_width)
                                out_lines.append(f"G1 X{ex:.3f} Y{ey:.3f} E{new_e:.5f} F{surface_f:.1f}\n")
                                px, py = ex, ey
                        cur_x, cur_y, cur_z = nx, ny, nz
                        continue
            if line.startswith(("G0 ", "G1 ")):
                c = self.parse_gcode_coords(line)
                cur_x, cur_y, cur_z = c.get("X", cur_x), c.get("Y", cur_y), c.get("Z", cur_z)
            out_lines.append(line)

        # Single-wall perimeter around each hole: ring centered at hole_r + w/2
        # so its inner edge lands exactly on the hole opening, sealing the rim.
        w = self.config.line_width
        rim_r = hole_r + (w / 2.0)
        wall_f = self.safe_feedrate(self.config.wall_speed, layer_height, w)
        out_lines.append(";TYPE:Reinforcement tube hole perimeter\n")
        for center in hole_centers:
            rim_poly = Point(center).buffer(rim_r, resolution=32)
            ring_cmds, cur_x, cur_y = self._emit_polygon_ring(
                rim_poly, layer_height, w, wall_f, cur_z, cur_x, cur_y, 1.0
            )
            out_lines.extend(ring_cmds)

        return out_lines, punched

    def rewrite_layer(
        self,
        layer_idx: int,
        layer_lines: List[str],
        layer_z: float,
        layer_height: float,
        active_tubes: List[Tuple[float, float]],
        tube_top: Optional[Dict[Tuple[float, float], int]] = None,
    ) -> Tuple[List[str], int, int]:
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
                is_top = tube_top is not None and tube_top.get(tube_center) == layer_idx
                tube_gcode, (px, py), filled = self.generate_tube_gcode(
                    tube_center, layer_idx, layer_height, cur_z, (px, py), is_top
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

    def process(self) -> str:
        self.logs.clear()
        self._log(f"Loading {self.input_path}...")
        self.load_and_parse_config()

        if not self.config.relative_e:
            raise ValueError(
                "Input G-code uses absolute extrusion (M82). Enable 'Use relative E distances' (M83) in OrcaSlicer."
            )

        outer_gap_mm = max(0.0, self.params.outer_wall_min_walls) * self.config.line_width
        self._log(
            f"Config: nozzle={self.config.nozzle_diameter}mm, line_width={self.config.line_width}mm, "
            f"outer_wall_gap>={outer_gap_mm:.2f}mm ({self.params.outer_wall_min_walls:g}w), "
            f"inner_clearance={self.params.wall_clearance:.2f}mm"
        )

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

        candidates = self.compute_candidate_tube_centers(layers_meta)
        per_layer_tubes, tube_summaries = self.resolve_unbroken_tube_schedules(layers_meta, candidates)
        tube_top = {center: r_end for (center, _r_start, r_end) in tube_summaries}

        # Resin holes: find the model's actual surface layers and punch holes over
        # each tube bore, plus a vertical channel through solid layers between the
        # tube ends and the surface (tubes are often embedded inside the part).
        surfaces = (self.params.resin_hole_surfaces or "top").strip().lower()
        top_layer_idx = None
        bottom_layer_idx = None
        for idx, meta in enumerate(layers_meta):
            if any(l.startswith(";TYPE:Top surface") for l in meta["lines"]):
                top_layer_idx = idx
            if any(l.startswith(";TYPE:Bottom surface") for l in meta["lines"]):
                bottom_layer_idx = idx

        hole_centers_by_layer: Dict[int, List[Tuple[float, float]]] = {}
        if surfaces in ("top", "both", "bottom") and self.params.resin_hole_diameter > 0.0:
            for (center, r_start, r_end) in tube_summaries:
                # Top: channel from just above the tube up to the top surface layer.
                if surfaces in ("top", "both") and top_layer_idx is not None:
                    for g in range(r_end + 1, top_layer_idx):
                        hole_centers_by_layer.setdefault(g, []).append(center)
                    hole_centers_by_layer.setdefault(top_layer_idx, []).append(center)
                # Bottom: channel from the bottom surface layer down to just below the tube.
                if surfaces in ("bottom", "both") and bottom_layer_idx is not None:
                    for g in range(bottom_layer_idx + 1, r_start):
                        hole_centers_by_layer.setdefault(g, []).append(center)
                    hole_centers_by_layer.setdefault(bottom_layer_idx, []).append(center)

        modified_layers: List[List[str]] = []
        total_tube_layers = 0
        total_clipped_segs = 0
        total_cores_filled = 0
        total_holes = 0

        for idx, meta in enumerate(layers_meta):
            active_tubes = per_layer_tubes.get(idx, [])
            if active_tubes:
                total_tube_layers += 1

            new_layer_lines, clipped_cnt, cores_cnt = self.rewrite_layer(
                idx, meta["lines"], meta["z"], meta["lh"], active_tubes, tube_top
            )
            new_layer_lines, holes_cnt = self._punch_resin_holes(
                new_layer_lines, idx, meta["z"], meta["lh"],
                hole_centers_by_layer.get(idx, [])
            )
            total_clipped_segs += clipped_cnt
            total_cores_filled += cores_cnt
            total_holes += holes_cnt
            modified_layers.append(new_layer_lines)

        summary = (
            f"Scheduled {len(tube_summaries)} unbroken tube(s) across {total_tube_layers} layer(s); "
            f"clipped {total_clipped_segs} infill segment(s); {total_cores_filled} interior fill event(s); "
            f"punched {total_holes} surface hole segment(s)."
        )
        self._log(summary)

        with open(self.output_path, "w", encoding="utf-8") as f:
            f.writelines(header)
            for l_lines in modified_layers:
                f.writelines(l_lines)
            f.writelines(footer)

        return summary


def _apply_config_to_params(params: TubeParams, cfg: dict) -> None:
    if "core_flow" in cfg and "core_flow_multiplier" not in cfg:
        cfg = dict(cfg)
        cfg["core_flow_multiplier"] = cfg.pop("core_flow")
    if "plug_flow" in cfg and "plug_flow_multiplier" not in cfg:
        cfg = dict(cfg)
        cfg["plug_flow_multiplier"] = cfg.pop("plug_flow")
    if "z_hop" in cfg and "z_hop_override" not in cfg:
        cfg = dict(cfg)
        cfg["z_hop_override"] = cfg.pop("z_hop")

    valid_fields = {f.name for f in TubeParams.__dataclass_fields__.values()}
    for k, v in cfg.items():
        if k not in valid_fields:
            continue
        if v is None:
            continue  # empty field in the config UI -> keep the dataclass default
        if k == "manual_coords" and isinstance(v, list):
            params.manual_coords = [(float(pt[0]), float(pt[1])) for pt in v]
        elif k == "lobe_walls" and v is not None:
            params.lobe_walls = max(2, int(v))
        elif k == "outer_wall_min_walls" and v is not None:
            params.outer_wall_min_walls = max(0.0, float(v))
        elif k == "lobe_amplitude" and v is not None:
            params.lobe_amplitude = max(0.0, float(v))
        elif k == "plug_zhop" and v is not None:
            params.plug_zhop = max(0.0, float(v))
        elif k == "resin_hole_diameter" and v is not None:
            params.resin_hole_diameter = max(0.0, float(v))
        elif k == "resin_hole_surfaces" and v is not None:
            sv = str(v).strip().lower()
            if sv not in ("top", "bottom", "both", "none"):
                sv = "top"
            params.resin_hole_surfaces = sv
        else:
            setattr(params, k, v)


def _mm_to_scaled(mm: float) -> float:
    """mm -> scaled int coords. unscale(1) is mm-per-unit, so divide by it."""
    return mm / orca.slicing.unscale(1)


def _scaled_to_mm(scaled: float) -> float:
    """scaled int coords -> mm."""
    return scaled * orca.slicing.unscale(1)



def _lobed_polygon(cx: float, cy: float, base_r: float, radial_offset: float,
                  amp: float, lobes: int, inset: float = 0.0) -> Polygon:
    """Lobed anti-rotation footprint: base circle + radial lobes (cosine modulation)."""
    segments = max(96, lobes * 20)
    pts = []
    for i in range(segments):
        theta = (2.0 * math.pi * i) / segments
        lobe_lift = amp * (1.0 + math.cos(lobes * theta))
        r = max(0.2, base_r + radial_offset - inset + lobe_lift)
        pts.append((cx + r * math.cos(theta), cy + r * math.sin(theta)))
    return Polygon(pts)


def _lobe_pocket_polygons(cx: float, cy: float, base_r: float, amp: float,
                          lobes: int, line_width: float) -> List[Polygon]:
    """Lobed pockets (teeth) between the lobed outer wall and the inner tube wall.

    When `lobe_hollow_void` is False these pockets print solid (legacy behaviour);
    when True they stay hollow. Returns the pocket polygons as shapely (mm).
    """
    outer = _lobed_polygon(cx, cy, base_r, 0.0, amp, lobes)
    inner = Point(cx, cy).buffer(base_r + line_width, resolution=32)
    pockets = outer.difference(inner)
    if pockets.is_empty:
        return []
    geoms = list(pockets.geoms) if isinstance(pockets, MultiPolygon) else [pockets]
    return [g for g in geoms if not g.is_empty and g.area > 0.0]


def _shapely_to_host_expolygon(poly: Polygon):
    """Convert a shapely Polygon (mm) to an orca.host.ExPolygon (scaled int coords)."""
    host = orca.host
    coords = list(poly.exterior.coords)
    if len(coords) < 3:
        return None
    contour = host.Polygon()
    for x, y in coords:
        contour.append(host.Point(int(round(_mm_to_scaled(x))), int(round(_mm_to_scaled(y)))))
    holes = []
    for ring in poly.interiors:
        hpts = list(ring.coords)
        if len(hpts) < 3:
            continue
        hp = host.Polygon()
        for x, y in hpts:
            hp.append(host.Point(int(round(_mm_to_scaled(x))), int(round(_mm_to_scaled(y)))))
        holes.append(hp)
    return host.ExPolygon(contour, holes if holes else None)


def _host_expolygon_to_shapely(expoly) -> Polygon:
    """Convert an orca.host.ExPolygon (scaled int coords) to a shapely Polygon (mm)."""
    pts = [(_scaled_to_mm(p.x), _scaled_to_mm(p.y)) for p in expoly.contour.points]
    if len(pts) < 3:
        return Polygon()
    return Polygon(pts)



# ----------------------------------------------------------------------
# Plugin config UI (HTML form replacing the default JSON editor)
# ----------------------------------------------------------------------

_CONFIG_UI_FIELDS = [
    # (key, kind, label, description[, options])
    ("diameter", "number", "Tube diameter (mm)",
     "Base outer diameter of each reinforcement tube."),
    ("wall_count", "number", "Wall count",
     "Number of concentric walls forming the tube perimeter."),
    ("grid_spacing", "number", "Grid spacing (mm)",
     "Spacing between auto-placed tubes; the grid is centered on the part."),
    ("wall_clearance", "number", "Wall clearance (mm)",
     "Minimum clearance kept from inner/overhang walls."),
    ("outer_wall_min_walls", "number", "Outer wall min walls",
     "Minimum gap from the model's outside wall, measured in wall widths (1.0 = at least one wall)."),
    ("interlock_overlap", "number", "Interlock overlap",
     "Fraction of line width that infill overlaps into the active outer wall."),
    ("interlock_interval", "number", "Interlock interval (layers)",
     "Standard mode: add one extra outer flange wall every N layers."),
    ("use_lobes", "bool", "Use lobes",
     "Enable the lobed anti-rotation mode (requires at least 3 lobes and a positive amplitude)."),
    ("interlock_lobes", "number", "Lobe count",
     "Number of radial lobes/teeth around the tube when lobes are enabled."),
    ("lobe_amplitude", "number", "Lobe amplitude (mm)",
     "Radial height of each lobe; larger values make deeper anti-rotation teeth."),
    ("lobe_walls", "number", "Lobe walls",
     "Concentric walls for the lobed perimeter (minimum 2)."),
    ("lobe_tube_walls", "bool", "Lobe tube walls",
     "Also print inner circular tube walls. Off means the lobes alone are the outer wall, leaving the interior fully open for resin."),
    ("lobe_hollow_void", "bool", "Hollow lobe voids",
     "Skip filling the pockets between the lobes."),
    ("lobe_hollow_core", "bool", "Hollow core",
     "Leave the central circular core empty (skip core fill and plug)."),
    ("hollow_layers", "number", "Hollow layers",
     "Maximum number of hollow skip layers before the core/lobe pattern repeats."),
    ("core_flow_multiplier", "number", "Core flow multiplier",
     "Flow multiplier for core and lobe-void fill (1.05 = 105%)."),
    ("plug_zhop", "number", "Plug Z-hop (mm)",
     "Slight Z-hop lift at the tube center when injecting the molten plug."),
    ("plug_flow_multiplier", "number", "Plug flow multiplier",
     "Over-extrusion multiplier for the vertical molten center plug."),
    ("closing_radius", "number", "Closing radius (mm)",
     "Morphological closing radius used to bridge gaps in the infill."),
    ("z_hop_override", "number", "Z-hop override (mm)",
     "Optional override for the travel Z-hop height; leave empty to use the slicer value."),
    ("resin_hole_diameter", "number", "Resin hole diameter (mm)",
     "Diameter of the resin injection hole over each tube; 0 disables resin mode."),
    ("resin_hollow_interior", "bool", "Hollow resin interior",
     "Leave the tube bore hollow so resin fills it solid instead of printing core fill."),
    ("resin_hole_surfaces", "select", "Resin hole surfaces",
     "Which part surfaces get an injection hole over each tube.",
     [("top", "Top only"), ("bottom", "Bottom only"), ("both", "Both"), ("none", "None")]),
]


def _config_ui_html() -> str:
    """HTML form for the plugin config: dropdowns for enums, number boxes for
    numerics, checkboxes for booleans, each with a description."""
    rows = []
    for spec in _CONFIG_UI_FIELDS:
        key, kind, label, desc = spec[0], spec[1], spec[2], spec[3]
        if kind == "bool":
            control = (
                f'<label class="check"><input type="checkbox" data-key="{key}" '
                f'data-kind="bool"><span>{label}</span></label>'
            )
        elif kind == "select":
            opts = "".join(f'<option value="{v}">{t}</option>' for v, t in spec[4])
            control = f'<select data-key="{key}" data-kind="select">{opts}</select>'
        else:
            control = (
                f'<input type="number" data-key="{key}" data-kind="number" '
                f'step="any" placeholder="default">'
            )
        rows.append(
            f'<div class="field">'
            f'<div class="control">{control}</div>'
            f'<div class="desc"><b>{label}</b><br>{desc}</div>'
            f'</div>'
        )

    body = "\n".join(rows)
    style = """
:root { color-scheme: light dark; }
body { margin: 0; padding: 12px; font-family: system-ui, sans-serif;
       background: var(--orca-bg, #fff); color: var(--orca-fg, #111); }
h1 { font-size: 15px; margin: 0 0 10px; }
.field { display: grid; grid-template-columns: 170px 1fr; gap: 10px;
         align-items: start; padding: 7px 0;
         border-bottom: 1px solid var(--orca-border, #ddd); }
.control { display: flex; }
.control input, .control select {
  width: 100%; box-sizing: border-box; padding: 5px 7px;
  border: 1px solid var(--orca-border, #ccc); border-radius: 5px;
  background: var(--orca-bg, #fff); color: var(--orca-fg, #111); font-size: 13px; }
label.check { display: flex; align-items: center; gap: 7px; font-size: 13px; cursor: pointer; }
.desc { font-size: 12px; color: var(--orca-muted, #666); line-height: 1.35; }
.desc b { color: var(--orca-fg, #111); font-size: 13px; }
.buttons { margin-top: 12px; display: flex; gap: 8px; align-items: center; }
.buttons button { padding: 6px 14px; border-radius: 5px;
  border: 1px solid var(--orca-border, #ccc);
  background: var(--orca-bg, #fff); color: var(--orca-fg, #111);
  cursor: pointer; font-size: 13px; }
.buttons button.primary { background: var(--orca-accent, #0a84ff);
  color: var(--orca-accent-fg, #fff); border-color: transparent; }
#status { font-size: 12px; color: var(--orca-muted, #666); }
"""

    script = """
(function () {
  var defaults = {
    diameter: 6.0, wall_count: 2, grid_spacing: 25.0, wall_clearance: 1.5,
    outer_wall_min_walls: 1.0, interlock_overlap: 0.20, interlock_interval: 2,
    use_lobes: false, interlock_lobes: 6, lobe_amplitude: 1.10, lobe_walls: 2,
    lobe_tube_walls: true, lobe_hollow_void: false, lobe_hollow_core: false,
    hollow_layers: 3, core_flow_multiplier: 1.05, plug_zhop: 0.15,
    plug_flow_multiplier: 1.35, closing_radius: 8.0, z_hop_override: null,
    resin_hole_diameter: 0.0, resin_hollow_interior: true, resin_hole_surfaces: "top"
  };
  var controls = Array.prototype.slice.call(document.querySelectorAll("[data-key]"));

  function setControl(el, value) {
    if (el.getAttribute("data-kind") === "bool") {
      el.checked = value === true;
    } else {
      el.value = (value === null || value === undefined) ? "" : String(value);
    }
  }

  function applyConfig(cfg) {
    cfg = cfg || {};
    controls.forEach(function (el) {
      var key = el.getAttribute("data-key");
      var value = Object.prototype.hasOwnProperty.call(cfg, key) ? cfg[key] : defaults[key];
      setControl(el, value);
    });
  }

  function collect() {
    var cfg = {};
    controls.forEach(function (el) {
      var key = el.getAttribute("data-key");
      var kind = el.getAttribute("data-kind");
      if (kind === "bool") {
        cfg[key] = el.checked;
      } else if (kind === "select") {
        cfg[key] = el.value;
      } else {
        var raw = el.value.trim();
        if (raw === "") { cfg[key] = null; }
        else { var n = parseFloat(raw); cfg[key] = isNaN(n) ? null : n; }
      }
    });
    return cfg;
  }

  function setStatus(text) {
    var s = document.getElementById("status");
    if (s) s.textContent = text;
  }

  window.orca.onConfig(applyConfig);

  document.getElementById("save").addEventListener("click", function () {
    window.orca.saveConfig(collect());
    setStatus("Saved.");
  });
  document.getElementById("restore").addEventListener("click", function () {
    window.orca.restoreDefaults();
    setStatus("Defaults restored.");
  });
})();
"""

    return f"""<style>{style}</style>
<h1>Rebar Reinforcement Tubes \u2014 Configuration</h1>
{body}
<div class="buttons">
  <button id="save" class="primary">Save</button>
  <button id="restore">Restore defaults</button>
  <span id="status"></span>
</div>
<script>{script}</script>"""


class RebarTubeSliceCapability(orca.slicing.SlicingPipelineCapabilityBase):
    """Slice-time reinforcement tube generator.

    posSlice: inject tube footprint surfaces into region.slices so the
    perimeter generator draws tube walls (extra_perimeters) during slicing.
    posPrepareInfill: subtract tube bores and resin holes from fill surfaces
    so sparse infill is clipped, bores stay hollow, and injection holes are
    punched through top/bottom surfaces.
    """

    def get_name(self) -> str:
        return "Reinforcement Tubes (Slice-Time)"

    def has_config_ui(self) -> bool:
        return True

    def get_config_ui(self) -> str:
        return _config_ui_html()

    def get_default_config(self) -> dict:
        p = TubeParams()
        return {f.name: getattr(p, f.name) for f in TubeParams.__dataclass_fields__.values()}

    def _load_params(self):
        params = TubeParams()
        raw_cfg = self.get_config()
        _dbg(f"_load_params: raw_cfg={raw_cfg!r}")
        if raw_cfg:
            try:
                cfg = json.loads(raw_cfg)
                if isinstance(cfg, dict):
                    _apply_config_to_params(params, cfg)
            except Exception as e:
                _dbg(f"_load_params: config parse error: {e}")
        return params

    def _config_float(self, ctx, key, default):
        try:
            v = ctx.config_value(key)
            if v is not None:
                return float(v)
        except Exception:
            pass
        return default

    def execute(self, ctx) -> "orca.ExecutionResult":
        step = ctx.step
        _dbg(f"execute: step={step}")
        if step == orca.slicing.Step.posSlice:
            return self._at_pos_slice(ctx)
        if step == orca.slicing.Step.posPrepareInfill:
            return self._at_pos_prepare_infill(ctx)
        return orca.ExecutionResult.skipped(f"Skipped step {step}")

    # ------------------------------------------------------------------
    # posSlice: inject tube footprint surfaces
    # ------------------------------------------------------------------
    def _at_pos_slice(self, ctx):
        params = self._load_params()
        obj = ctx.object
        if obj is None:
            return orca.ExecutionResult.skipped("No object context")

        # Gather per-layer slice geometry (mm) from lslices
        layers = obj.layers()
        n_layers = len(layers)
        if n_layers == 0:
            return orca.ExecutionResult.skipped("No layers")

        line_width = self._config_float(ctx, "extrusion_width", 0.45)
        wall_loops = int(self._config_float(ctx, "wall_loops", 2))

        layers_meta = []
        for layer in layers:
            expolys = []
            for ep in layer.lslices():
                expolys.append(_host_expolygon_to_shapely(ep))
            expolys = [e for e in expolys if not e.is_empty]
            layers_meta.append({"layer": layer, "expolys": expolys})

        # Bounding box of all slices (mm)
        all_polys = unary_union([e for m in layers_meta for e in m["expolys"]])
        if all_polys.is_empty:
            return orca.ExecutionResult.skipped("Empty slices")
        minx, miny, maxx, maxy = all_polys.bounds
        _dbg(f"_at_pos_slice: bbox=({minx:.2f},{miny:.2f})-({maxx:.2f},{maxy:.2f}) layers={n_layers}")

        # Candidate tube centers (grid over infill bbox)
        params_obj = params
        params_obj.diameter = params_obj.diameter
        spacing = params_obj.grid_spacing
        mid_x = (minx + maxx) / 2.0
        mid_y = (miny + maxy) / 2.0
        half_x = int(math.floor(((maxx - minx) / 2.0) / spacing))
        half_y = int(math.floor(((maxy - miny) / 2.0) / spacing))
        candidates = [(mid_x + i * spacing, mid_y + j * spacing)
                      for i in range(-half_x, half_x + 1)
                      for j in range(-half_y, half_y + 1)]
        if params_obj.manual_coords:
            candidates = params_obj.manual_coords

        # Simple scheduling: tube exists on every layer whose slice contains the footprint
        # (no wall-exclusion refinement in slice-time mode; kept simple and robust)
        base_r = params_obj.diameter / 2.0
        lobes_on = bool(params_obj.use_lobes) and params_obj.interlock_lobes >= 3 and params_obj.lobe_amplitude > 0.0
        lobe_amp = params_obj.lobe_amplitude if lobes_on else 0.0
        lobe_n = params_obj.interlock_lobes if lobes_on else 0
        # Lobed footprint is larger: base + lobe amplitude + line width
        footprint_r = base_r + lobe_amp + line_width
        hole_r = params_obj.resin_hole_diameter / 2.0 if params_obj.resin_hole_diameter > 0 else 0.0
        hole_surfaces = (params_obj.resin_hole_surfaces or "top").strip().lower()
        tube_centers = []
        for cx, cy in candidates:
            fp = Point(cx, cy).buffer(footprint_r, resolution=32)
            valid = 0
            for m in layers_meta:
                union = unary_union(m["expolys"]) if m["expolys"] else None
                if union is not None and union.contains(fp):
                    valid += 1
            if valid >= 2:
                tube_centers.append((cx, cy))
        if lobes_on:
            _dbg(f"_at_pos_slice: lobes ON n={lobe_n} amp={lobe_amp} footprint_r={footprint_r:.2f}")

        _dbg(f"_at_pos_slice: candidates={len(candidates)} tube_centers={len(tube_centers)} {tube_centers}")

        if not tube_centers:
            return orca.ExecutionResult.success("No tube positions fit the part")

        # Inject tube footprint surfaces into each layer's slices.
        # At posSlice the surfaces are UNTYPED (is_top/is_bottom/is_solid all False),
        # so we detect skin layers by index: layer 0 = bottom skin, layer n-1 = top skin.
        # The tube wall stops before these; the resin-hole ring goes on every layer
        # (the hole is a continuous channel through all layers).
        host = orca.host
        injected = 0
        rings = 0
        pockets_filled = 0
        for idx, m in enumerate(layers_meta):
            layer = m["layer"]
            region = layer.regions()[0] if layer.regions() else None
            if region is None:
                continue
            is_skin = (idx == 0 or idx == n_layers - 1)
            if idx < 2 or idx >= n_layers - 2:
                _dbg(f"  layer {idx}: skin={is_skin} n_surfaces={len(list(region.slices.surfaces))}")

            new_surfaces = []
            for cx, cy in tube_centers:
                # Tube wall ring: INNER layers only — stop before the top/bottom skin.
                if not is_skin:
                    if lobes_on:
                        # Lobed outer wall: the lobes ARE the perimeter (anti-rotation teeth).
                        poly = _lobed_polygon(cx, cy, base_r, 0.0, lobe_amp, lobe_n)
                        ep = _shapely_to_host_expolygon(poly)
                        if ep is None:
                            continue
                        surf = host.Surface(host.stPerimeter, ep)
                        # extra_perimeters ADDS to wall_loops; lobed perimeter uses lobe_walls.
                        surf.extra_perimeters = max(0, max(2, params_obj.lobe_walls) - wall_loops)
                        new_surfaces.append(surf)
                        injected += 1
                        # Optional inner circular tube walls create the lobe void.
                        # lobe_tube_walls=False => lobes are the ONLY outer wall, so the
                        # interior is open for resin to fill all the way.
                        if params_obj.lobe_tube_walls:
                            inner_r = base_r + line_width
                            inner_poly = Point(cx, cy).buffer(inner_r, resolution=32)
                            inner_ep = _shapely_to_host_expolygon(inner_poly)
                            if inner_ep is not None:
                                isurf = host.Surface(host.stPerimeter, inner_ep)
                                isurf.extra_perimeters = max(0, params_obj.wall_count - wall_loops)
                                new_surfaces.append(isurf)
                                injected += 1
                            # Lobe-void fill: when lobe_hollow_void is False, print the
                            # pockets (teeth) between the lobed outer wall and the inner
                            # tube wall solid (legacy behaviour). Injected as
                            # stInternalSolid so the slicer fills them; resin bore
                            # subtraction later re-hollows them when resin_hollow_interior
                            # is on. With lobe_tube_walls=False there is no inner wall and
                            # the interior is fully open for resin, so no pockets exist.
                            if not params_obj.lobe_hollow_void:
                                for pocket in _lobe_pocket_polygons(
                                    cx, cy, base_r, lobe_amp, lobe_n, line_width):
                                    pep = _shapely_to_host_expolygon(pocket)
                                    if pep is None:
                                        continue
                                    psurf = host.Surface(host.stInternalSolid, pep)
                                    new_surfaces.append(psurf)
                                    pockets_filled += 1
                    else:
                        outer_r = base_r + line_width
                        poly = Point(cx, cy).buffer(outer_r, resolution=32)
                        ep = _shapely_to_host_expolygon(poly)
                        if ep is None:
                            continue
                        surf = host.Surface(host.stPerimeter, ep)
                        # extra_perimeters ADDS to the region's wall_loops; total = wall_loops + extra.
                        surf.extra_perimeters = max(0, params_obj.wall_count - wall_loops)
                        new_surfaces.append(surf)
                        injected += 1

                # Resin-hole ring: only on surface (skin) layers, not through the
                # interior of the tube. The hole itself is punched through all solid
                # surfaces in posPrepareInfill; the ring is just the perimeter wall.
                if hole_r > 0 and hole_surfaces != "none" and is_skin:
                    outer = Point(cx, cy).buffer(hole_r + line_width, resolution=32)
                    inner = Point(cx, cy).buffer(hole_r, resolution=32)
                    annulus = outer.difference(inner)
                    ep = _shapely_to_host_expolygon(annulus)
                    if ep is None:
                        continue
                    surf = host.Surface(host.stPerimeter, ep)
                    surf.extra_perimeters = 1
                    new_surfaces.append(surf)
                    rings += 1

            if new_surfaces:
                # append() takes (ExPolygons, surface_type) and cannot carry extra_perimeters;
                # set(list_of_Surfaces) preserves types and per-surface extra_perimeters.
                existing = list(region.slices.surfaces)
                region.slices.set(existing + new_surfaces)
            layer.make_slices()

        return orca.ExecutionResult.success(
            f"Injected {injected} tube wall surface(s) + {rings} resin-hole ring(s) "
            f"+ {pockets_filled} lobe-pocket fill(s) across {n_layers} layer(s); "
            f"2 skin layer(s) skipped for walls")

    # ------------------------------------------------------------------
    # posPrepareInfill: subtract bores and resin holes from fill surfaces
    # ------------------------------------------------------------------
    def _at_pos_prepare_infill(self, ctx):
        params = self._load_params()
        obj = ctx.object
        if obj is None:
            return orca.ExecutionResult.skipped("No object context")

        host = orca.host
        line_width = self._config_float(ctx, "extrusion_width", 0.45)
        base_r = params.diameter / 2.0
        lobes_on = bool(params.use_lobes) and params.interlock_lobes >= 3 and params.lobe_amplitude > 0.0
        lobe_amp = params.lobe_amplitude if lobes_on else 0.0
        lobe_n = params.interlock_lobes if lobes_on else 0
        # Bore: circular interior minus walls. In lobed mode with lobe_tube_walls=False,
        # the bore is the lobed interior so resin fills the whole lobed volume.
        if lobes_on and not params.lobe_tube_walls:
            bore_r = max(0.5, base_r + lobe_amp - max(2, params.lobe_walls) * line_width)
        else:
            bore_r = max(0.5, base_r - params.wall_count * line_width)
        hole_r = params.resin_hole_diameter / 2.0 if params.resin_hole_diameter > 0 else 0.0
        surfaces = (params.resin_hole_surfaces or "top").strip().lower()

        layers = obj.layers()
        n = len(layers)
        clipped = 0
        holes_punched = 0

        for idx, layer in enumerate(layers):
            for region in layer.regions():
                fs = region.fill_surfaces
                if fs.empty():
                    continue
                edited = []
                for surf in fs.surfaces:
                    ep = surf.expolygon
                    sp = _host_expolygon_to_shapely(ep)
                    if sp.is_empty:
                        edited.append(surf)
                        continue

                    # Subtract tube bores (hollow interior) from SPARSE INFILL only.
                    # Top/bottom stay solid (except the small resin hole) so the bore
                    # is capped, not open at full width.
                    if params.resin_hollow_interior and surf.surface_type == host.stInternal:
                        for cx, cy in self._tube_centers_for_layer(params, layer, idx):
                            if lobes_on and not params.lobe_tube_walls:
                                # Lobed bore: subtract the lobed interior shape
                                bore = _lobed_polygon(cx, cy, base_r, 0.0, lobe_amp, lobe_n,
                                                     inset=max(2, params.lobe_walls) * line_width)
                            else:
                                bore = Point(cx, cy).buffer(bore_r, resolution=32)
                            sp = sp.difference(bore)
                            clipped += 1

                    # Punch resin hole through ALL solid surfaces (skins AND solid
                    # transition layers) so the channel is continuous through every
                    # surface layer, not just the stTop/stBottom skin.
                    if hole_r > 0 and surfaces != "none" and surf.is_solid():
                        for cx, cy in self._tube_centers_for_layer(params, layer, idx):
                            hole = Point(cx, cy).buffer(hole_r, resolution=32)
                            sp = sp.difference(hole)
                            holes_punched += 1

                    new_ep = _shapely_to_host_expolygon(sp) if not sp.is_empty else None
                    if new_ep is not None:
                        ns = host.Surface(surf.surface_type, new_ep)
                        ns.extra_perimeters = surf.extra_perimeters
                        edited.append(ns)

                if edited:
                    fs.set(edited)

        return orca.ExecutionResult.success(
            f"Clipped {clipped} fill surface(s); punched {holes_punched} resin hole(s)")

    def _tube_centers_for_layer(self, params, layer, idx):
        # Reuse the same candidate grid; return all centers (bores subtracted everywhere)
        # For simplicity, return manual coords or grid centers derived from bounding box
        if params.manual_coords:
            return params.manual_coords
        # Derive from the layer's own slices bounding box
        xs, ys = [], []
        for ep in layer.lslices():
            for p in ep.contour.points:
                xs.append(_scaled_to_mm(p.x))
                ys.append(_scaled_to_mm(p.y))
        if not xs:
            return []
        minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
        spacing = params.grid_spacing
        mid_x = (minx + maxx) / 2.0
        mid_y = (miny + maxy) / 2.0
        half_x = int(math.floor(((maxx - minx) / 2.0) / spacing))
        half_y = int(math.floor(((maxy - miny) / 2.0) / spacing))
        return [(mid_x + i * spacing, mid_y + j * spacing)
                for i in range(-half_x, half_x + 1)
                for j in range(-half_y, half_y + 1)]




@orca.plugin
class RebarTubesPlugin(orca.base):
    def register_capabilities(self) -> None:
        home = os.path.expanduser("~")
        orca.request_permissions(
            fs_read=[home],
            fs_readwrite=[home],
        )
        orca.register_capability(RebarTubeSliceCapability)