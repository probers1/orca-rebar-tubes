"""Smoke test for orca_rebar_tubes_any.py.

Runs the GCodeRebarProcessor against a synthetic OrcaSlicer-style G-code
fixture (no real slicer needed). Requires only shapely:

    python -m venv .venv && .venv/bin/pip install shapely
    .venv/bin/python tests/test_smoke.py
"""
import os
import re
import sys
import tempfile
import types

# --- Stub the OrcaSlicer plugin host API so the module imports standalone ---
def _install_orca_stub():
    orca = types.ModuleType("orca")
    slicing = types.ModuleType("orca.slicing")

    class Step:
        posSlice = "posSlice"
        posPrepareInfill = "posPrepareInfill"
        psGCodePostProcess = "psGCodePostProcess"

    class SlicingPipelineCapabilityBase:
        def get_config(self):
            return ""

    class base:
        pass

    SF = 1000000

    class Point:
        def __init__(self, x=0, y=0):
            self.x = int(x)
            self.y = int(y)

    class Polygon:
        def __init__(self):
            self._pts = []

        def append(self, pt):
            self._pts.append(pt)

        @property
        def points(self):
            return list(self._pts)

        @property
        def size(self):
            return len(self._pts)

    class ExPolygon:
        def __init__(self, contour, holes=None):
            self.contour = contour
            self.holes = holes or []

    class Surface:
        def __init__(self, surface_type, expolygon=None):
            self.surface_type = surface_type
            self.expolygon = expolygon
            self.extra_perimeters = 0

        def is_top(self):
            return self.surface_type == "stTop"

        def is_bottom(self):
            return self.surface_type in ("stBottom", "stBottomBridge")

        def is_solid(self):
            return self.surface_type in ("stTop", "stBottom", "stBottomBridge", "stInternalSolid", "stInternalBridge")

    class SurfaceCollection:
        def __init__(self):
            self._surfaces = []

        @property
        def surfaces(self):
            return list(self._surfaces)

        def empty(self):
            return not self._surfaces

        def append(self, surfaces):
            self._surfaces.extend(surfaces)

        def set(self, surfaces):
            self._surfaces = list(surfaces)

    host = types.ModuleType("orca.host")
    host.Point = Point
    host.Polygon = Polygon
    host.ExPolygon = ExPolygon
    host.Surface = Surface
    host.SurfaceCollection = SurfaceCollection
    host.stPerimeter = "stPerimeter"
    host.stInternal = "stInternal"
    host.stInternalSolid = "stInternalSolid"
    host.stTop = "stTop"
    host.stBottom = "stBottom"
    orca.host = host

    def unscale(coord):
        return coord / SF

    slicing.unscale = unscale

    class PluginResult:
        Success = "Success"
        Skipped = "Skipped"
        RecoverableError = "RecoverableError"
        FatalError = "FatalError"

    class ExecutionResult:
        def __init__(self, status, message="", data=""):
            self.status = status
            self.message = message
            self.data = data

        @staticmethod
        def success(message="", data=""):
            return ExecutionResult(PluginResult.Success, message, data)

        @staticmethod
        def skipped(message=""):
            return ExecutionResult(PluginResult.Skipped, message)

        @staticmethod
        def failure(status, message, data=""):
            return ExecutionResult(status, message, data)

    slicing.Step = Step
    slicing.SlicingPipelineCapabilityBase = SlicingPipelineCapabilityBase
    orca.base = base
    orca.slicing = slicing
    orca.PluginResult = PluginResult
    orca.ExecutionResult = ExecutionResult
    orca.plugin = lambda cls: cls
    orca.request_permissions = lambda **kw: None
    orca.register_capability = lambda cap: None
    sys.modules["orca"] = orca
    sys.modules["orca.slicing"] = slicing


_install_orca_stub()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import orca_rebar_tubes_any as rt  # noqa: E402

LAYER_HEIGHT = 0.2
LAYERS = 5
ORIGIN = 10.0
SIZE = 40.0


def make_gcode(absolute_e=False):
    """Synthetic 40x40 mm box, 5 layers, outer wall perimeter + sparse infill."""
    lo, hi = ORIGIN, ORIGIN + SIZE
    lines = [
        "; nozzle_diameter = 0.4\n",
        "; filament_diameter = 1.75\n",
        "; filament_flow_ratio = 1.0\n",
        "; sparse_infill_line_width = 0.42\n",
        "; sparse_infill_speed = 100\n",
        "; inner_wall_speed = 60\n",
        "; travel_speed = 300\n",
        "; retraction_length = 0.8\n",
        "; retraction_speed = 40\n",
        "; z_hop = 0.4\n",
        "; filament_max_volumetric_speed = 15\n",
        "M82\n" if absolute_e else "M83\n",
    ]
    for i in range(LAYERS):
        z = (i + 1) * LAYER_HEIGHT
        lines.append(";LAYER_CHANGE\n")
        lines.append(f";Z:{z:.3f}\n")
        lines.append(f";HEIGHT:{LAYER_HEIGHT:.6f}\n")
        lines.append(";TYPE:Outer wall\n")
        lines.append(f"G0 X{lo:.3f} Y{lo:.3f}\n")
        for x, y in [(hi, lo), (hi, hi), (lo, hi), (lo, lo)]:
            lines.append(f"G1 X{x:.3f} Y{y:.3f} E0.50000 F3600.0\n")
        lines.append(";TYPE:Sparse infill\n")
        # Horizontal lines every 5 mm; the y=30 line passes through the tube center.
        for y in (20.0, 25.0, 30.0, 35.0, 40.0):
            lines.append(f"G0 X12.000 Y{y:.3f}\n")
            lines.append(f"G1 X48.000 Y{y:.3f} E0.50000 F6000.0\n")
        if i == 0:
            lines.append(";TYPE:Bottom surface\n")
            lines.append("G0 X12.000 Y30.000\n")
            lines.append("G1 X48.000 Y30.000 E0.50000 F6000.0\n")
        if i == LAYERS - 1:
            lines.append(";TYPE:Top surface\n")
            lines.append("G0 X12.000 Y30.000\n")
            lines.append("G1 X48.000 Y30.000 E0.50000 F6000.0\n")
    lines.append("; EXECUTABLE_BLOCK_END\n")
    lines.append("; filament used[0] = 1.00\n")
    return "".join(lines)


def run_processor(gcode_text, params=None):
    with tempfile.TemporaryDirectory() as td:
        in_path = os.path.join(td, "fixture.gcode")
        out_path = os.path.join(td, "fixture_rebar.gcode")
        with open(in_path, "w", encoding="utf-8") as f:
            f.write(gcode_text)
        processor = rt.GCodeRebarProcessor(in_path, out_path, params or rt.TubeParams())
        summary = processor.process()
        with open(out_path, "r", encoding="utf-8") as f:
            output = f.read()
        return summary, output


def test_circular_mode():
    summary, output = run_processor(make_gcode())
    assert "Scheduled 1 unbroken tube(s) across 5 layer(s)" in summary, summary
    assert "clipped 5 infill segment(s)" in summary, summary  # y=30 line, 5 layers
    assert ";TYPE:Reinforcement tube wall\n" in output
    assert ";TYPE:Reinforcement tube wall (interlock flange)\n" in output  # layers 0,2,4
    assert ";TYPE:Reinforcement tube core fill\n" in output  # layer 3 (hollow_layers=3)
    assert ";TYPE:Reinforcement tube molten center plug\n" in output
    # Header/footer preserved
    assert output.startswith("; nozzle_diameter = 0.4\n")
    assert "; EXECUTABLE_BLOCK_END\n" in output
    assert "; filament used[0] = 1.00\n" in output
    print("PASS circular mode:", summary)


def test_lobed_mode():
    params = rt.TubeParams(use_lobes=True, interlock_lobes=4, lobe_amplitude=0.9,
                           diameter=4.0, grid_spacing=25.0)
    summary, output = run_processor(make_gcode(), params)
    assert "Scheduled 1 unbroken tube(s)" in summary, summary
    assert "4-lobe x2 walls" in output
    assert ";TYPE:Reinforcement tube inner circular walls\n" in output
    assert ";TYPE:Reinforcement tube lobe-void fill" in output
    print("PASS lobed mode:", summary)


def test_resin_mode():
    params = rt.TubeParams(resin_hole_diameter=0.4)
    summary, output = run_processor(make_gcode(), params)
    assert "Scheduled 1 unbroken tube(s)" in summary, summary
    # Resin mode hollows the bore: no core fill / molten plug emitted.
    assert ";TYPE:Reinforcement tube core fill\n" not in output
    assert ";TYPE:Reinforcement tube molten center plug\n" not in output
    # Walls still printed.
    assert ";TYPE:Reinforcement tube wall\n" in output
    # Single-wall perimeter ring around the hole.
    assert ";TYPE:Reinforcement tube hole perimeter\n" in output
    print("PASS resin mode (hollow bore):", summary)


def make_gcode_embedded_tube():
    """7-layer box: sparse infill layers 0-4, solid gap layer 5, top surface layer 6.

    The tube spans layers 0-4 only, so it is embedded: resin channels must be
    punched through the solid gap layer to reach the top surface hole.
    """
    lo, hi = ORIGIN, ORIGIN + SIZE
    lines = [
        "; nozzle_diameter = 0.4\n",
        "; filament_diameter = 1.75\n",
        "; filament_flow_ratio = 1.0\n",
        "; sparse_infill_line_width = 0.42\n",
        "; sparse_infill_speed = 100\n",
        "; inner_wall_speed = 60\n",
        "; travel_speed = 300\n",
        "; retraction_length = 0.8\n",
        "; retraction_speed = 40\n",
        "; z_hop = 0.4\n",
        "; filament_max_volumetric_speed = 15\n",
        "M83\n",
    ]
    for i in range(7):
        z = (i + 1) * LAYER_HEIGHT
        lines.append(";LAYER_CHANGE\n")
        lines.append(f";Z:{z:.3f}\n")
        lines.append(f";HEIGHT:{LAYER_HEIGHT:.6f}\n")
        lines.append(";TYPE:Outer wall\n")
        lines.append(f"G0 X{lo:.3f} Y{lo:.3f}\n")
        for x, y in [(hi, lo), (hi, hi), (lo, hi), (lo, lo)]:
            lines.append(f"G1 X{x:.3f} Y{y:.3f} E0.50000 F3600.0\n")
        if i == 0:
            lines.append(";TYPE:Bottom surface\n")
            lines.append("G0 X12.000 Y30.000\n")
            lines.append("G1 X48.000 Y30.000 E0.50000 F6000.0\n")
        elif i <= 4:
            lines.append(";TYPE:Sparse infill\n")
            for y in (20.0, 25.0, 30.0, 35.0, 40.0):
                lines.append(f"G0 X12.000 Y{y:.3f}\n")
                lines.append(f"G1 X48.000 Y{y:.3f} E0.50000 F6000.0\n")
        elif i == 5:
            lines.append(";TYPE:Internal solid infill\n")
            lines.append("G0 X12.000 Y30.000\n")
            lines.append("G1 X48.000 Y30.000 E0.50000 F6000.0\n")
        elif i == 6:
            lines.append(";TYPE:Top surface\n")
            lines.append("G0 X12.000 Y30.000\n")
            lines.append("G1 X48.000 Y30.000 E0.50000 F6000.0\n")
    lines.append("; EXECUTABLE_BLOCK_END\n")
    lines.append("; filament used[0] = 1.00\n")
    return "".join(lines)


def test_resin_embedded_tube():
    # Tube ends at layer 4; top surface at layer 6; gap layer 5 must be channeled.
    params = rt.TubeParams(resin_hole_diameter=0.4, resin_hole_surfaces="top")
    summary, output = run_processor(make_gcode_embedded_tube(), params)
    assert "punched 2 surface hole segment(s)" in summary, summary
    lines = output.splitlines()
    # Gap layer solid infill must be split.
    si_idx = lines.index(";TYPE:Internal solid infill")
    si_block = lines[si_idx + 1:si_idx + 6]
    si_g1 = sum(1 for l in si_block if l.startswith("G1 "))
    assert si_g1 == 2, f"gap solid infill should be split, got {si_block}"
    # Top surface must be split.
    ts_idx = lines.index(";TYPE:Top surface")
    ts_block = lines[ts_idx + 1:ts_idx + 6]
    ts_g1 = sum(1 for l in ts_block if l.startswith("G1 "))
    assert ts_g1 == 2, f"top surface should be split, got {ts_block}"
    print("PASS resin embedded tube (top channel):", summary)

    # "both": bottom surface hole too (tube starts at layer 0, so no bottom gap).
    params = rt.TubeParams(resin_hole_diameter=0.4, resin_hole_surfaces="both")
    summary, output = run_processor(make_gcode_embedded_tube(), params)
    assert "punched 3 surface hole segment(s)" in summary, summary
    print("PASS resin embedded tube (both):", summary)


def test_resin_surface_holes():
    # Default "top": hole only in the top surface (last layer).
    params = rt.TubeParams(resin_hole_diameter=0.4)
    summary, output = run_processor(make_gcode(), params)
    assert "punched 1 surface hole segment(s)" in summary, summary
    # The top-surface line through the tube center must be split into two segments.
    lines = output.splitlines()
    top_idx = lines.index(";TYPE:Top surface")
    top_block = lines[top_idx + 1:top_idx + 6]
    g1_count = sum(1 for l in top_block if l.startswith("G1 "))
    assert g1_count == 2, f"expected split top-surface line, got {g1_count}: {top_block}"
    # Bottom surface (first layer) must remain unsplit.
    bot_idx = lines.index(";TYPE:Bottom surface")
    bot_block = lines[bot_idx + 1:bot_idx + 4]
    bot_g1 = sum(1 for l in bot_block if l.startswith("G1 "))
    assert bot_g1 == 1, f"bottom surface should be untouched, got {bot_block}"
    print("PASS resin surface holes (top):", summary)

    # "both": holes in top and bottom surfaces.
    params = rt.TubeParams(resin_hole_diameter=0.4, resin_hole_surfaces="both")
    summary, output = run_processor(make_gcode(), params)
    assert "punched 2 surface hole segment(s)" in summary, summary
    lines = output.splitlines()
    for feat in (";TYPE:Top surface", ";TYPE:Bottom surface"):
        idx = lines.index(feat)
        block = lines[idx + 1:idx + 6]
        g1_count = sum(1 for l in block if l.startswith("G1 "))
        assert g1_count == 2, f"{feat} should be split, got {g1_count}: {block}"
    print("PASS resin surface holes (both):", summary)

    # "none": no surface holes.
    params = rt.TubeParams(resin_hole_diameter=0.4, resin_hole_surfaces="none")
    summary, output = run_processor(make_gcode(), params)
    assert "punched 0 surface hole segment(s)" in summary, summary
    print("PASS resin surface holes (none):", summary)


def test_absolute_extrusion_rejected():
    try:
        run_processor(make_gcode(absolute_e=True))
    except ValueError as exc:
        assert "M82" in str(exc)
        print("PASS M82 rejection:", exc)
    else:
        raise AssertionError("expected ValueError for M82 input")


def _make_slice_ctx(step):
    orca = sys.modules["orca"]
    host = orca.host
    SF = 1000000

    class Region:
        def __init__(self, expolys):
            self.slices = host.SurfaceCollection()
            self.slices.append([host.Surface(host.stInternal, ep) for ep in expolys])
            self.fill_surfaces = host.SurfaceCollection()

    class Layer:
        def __init__(self, expolys):
            self._expolys = expolys
            self._region = Region(expolys)

        def regions(self):
            return [self._region]

        def make_slices(self):
            pass

        def lslices(self):
            return self._expolys

    class Obj:
        def __init__(self, layers):
            self._layers = layers

        def layers(self):
            return self._layers

    class Ctx:
        def __init__(self, step, obj):
            self.step = step
            self.object = obj

        def config_value(self, key):
            return None

    lo, hi = int(ORIGIN * SF), int((ORIGIN + SIZE) * SF)
    box = host.ExPolygon(host.Polygon())
    for x, y in [(lo, lo), (hi, lo), (hi, hi), (lo, hi)]:
        box.contour.append(host.Point(x, y))

    layers = [Layer([box]) for _ in range(5)]
    obj = Obj(layers)
    return Ctx(step, obj)


def test_slice_time_pos_slice():
    orca = sys.modules["orca"]
    cap = rt.RebarTubeSliceCapability()
    ctx = _make_slice_ctx(orca.slicing.Step.posSlice)
    result = cap.execute(ctx)
    assert result.status == orca.PluginResult.Success, result.status
    assert "Injected" in result.message, result.message
    print("PASS slice-time posSlice:", result.message)


def test_slice_time_pos_prepare_infill():
    orca = sys.modules["orca"]
    host = orca.host
    SF = 1000000

    lo, hi = int(ORIGIN * SF), int((ORIGIN + SIZE) * SF)
    fill_ep = host.ExPolygon(host.Polygon())
    for x, y in [(lo, lo), (hi, lo), (hi, hi), (lo, hi)]:
        fill_ep.contour.append(host.Point(x, y))

    fs = host.SurfaceCollection()
    fs.append([host.Surface(host.stInternal, fill_ep)])

    ctx = _make_slice_ctx(orca.slicing.Step.posPrepareInfill)
    for layer in ctx.object.layers():
        layer.regions()[0].fill_surfaces = fs

    cap = rt.RebarTubeSliceCapability()
    result = cap.execute(ctx)
    assert result.status == orca.PluginResult.Success, result.status
    assert "Clipped" in result.message, result.message
    print("PASS slice-time posPrepareInfill:", result.message)



def test_slice_time_skin_and_hole_ring():
    """Tube wall must skip skin layers; resin hole gets a perimeter ring on solid layers."""
    import json
    orca = sys.modules["orca"]
    host = orca.host
    SF = 1000000

    lo, hi = int(ORIGIN * SF), int((ORIGIN + SIZE) * SF)

    def box_ep():
        ep = host.ExPolygon(host.Polygon())
        for x, y in [(lo, lo), (hi, lo), (hi, hi), (lo, hi)]:
            ep.contour.append(host.Point(x, y))
        return ep

    class Region:
        def __init__(self, surface_type):
            self.slices = host.SurfaceCollection()
            self.slices.append([host.Surface(surface_type, box_ep())])
            self.fill_surfaces = host.SurfaceCollection()

    class Layer:
        def __init__(self, surface_type):
            self._region = Region(surface_type)

        def regions(self):
            return [self._region]

        def make_slices(self):
            pass

        def lslices(self):
            return [box_ep()]

    class Obj:
        def __init__(self, layers):
            self._layers = layers

        def layers(self):
            return self._layers

    class Ctx:
        def __init__(self, step, obj):
            self.step = step
            self.object = obj

        def config_value(self, key):
            return None

    layers = [Layer(host.stBottom), Layer(host.stInternal), Layer(host.stInternal),
              Layer(host.stInternal), Layer(host.stTop)]
    obj = Obj(layers)
    ctx = Ctx(orca.slicing.Step.posSlice, obj)

    cap = rt.RebarTubeSliceCapability()
    cap.get_config = lambda: json.dumps({
        "diameter": 6, "grid_spacing": 25, "manual_coords": [],
        "resin_hole_diameter": 0.8, "resin_hole_surfaces": "both",
        "resin_hollow_interior": True, "wall_count": 2,
    })
    result = cap.execute(ctx)
    assert result.status == orca.PluginResult.Success, result.status
    # Walls on 3 inner layers only (first/last are skins); rings ONLY on the
    # 2 skin layers (the hole itself is punched through all solid surfaces in
    # posPrepareInfill, so the channel stays continuous without interior rings).
    assert "3 tube wall surface(s)" in result.message, result.message
    assert "2 resin-hole ring(s)" in result.message, result.message
    assert "2 skin layer(s) skipped" in result.message, result.message
    print("PASS slice-time skin+hole-ring:", result.message)



def test_slice_time_lobed():
    """Lobed mode: lobes are the outer wall; lobe_tube_walls=False opens interior for resin."""
    import json
    orca = sys.modules["orca"]
    host = orca.host
    SF = 1000000

    lo, hi = int(ORIGIN * SF), int((ORIGIN + SIZE) * SF)

    def box_ep():
        ep = host.ExPolygon(host.Polygon())
        for x, y in [(lo, lo), (hi, lo), (hi, hi), (lo, hi)]:
            ep.contour.append(host.Point(x, y))
        return ep

    class Region:
        def __init__(self, surface_type):
            self.slices = host.SurfaceCollection()
            self.slices.append([host.Surface(surface_type, box_ep())])
            self.fill_surfaces = host.SurfaceCollection()

    class Layer:
        def __init__(self, surface_type):
            self._region = Region(surface_type)

        def regions(self):
            return [self._region]

        def make_slices(self):
            pass

        def lslices(self):
            return [box_ep()]

    class Obj:
        def __init__(self, layers):
            self._layers = layers

        def layers(self):
            return self._layers

    class Ctx:
        def __init__(self, step, obj):
            self.step = step
            self.object = obj

        def config_value(self, key):
            return None

    layers = [Layer(host.stInternal) for _ in range(7)]
    obj = Obj(layers)
    ctx = Ctx(orca.slicing.Step.posSlice, obj)

    cap = rt.RebarTubeSliceCapability()
    cap.get_config = lambda: json.dumps({
        "diameter": 6, "grid_spacing": 25, "manual_coords": [],
        "use_lobes": True, "interlock_lobes": 6, "lobe_amplitude": 1.1,
        "lobe_walls": 2, "lobe_tube_walls": False,
        "resin_hole_diameter": 0.0, "resin_hollow_interior": True, "wall_count": 2,
    })
    result = cap.execute(ctx)
    assert result.status == orca.PluginResult.Success, result.status
    # 7 layers: first/last are skins, 5 inner layers get the lobed outer wall
    # (lobe_tube_walls=False => no inner circular tube walls)
    assert "5 tube wall surface(s)" in result.message, result.message
    print("PASS slice-time lobed:", result.message)


def test_slice_time_lobe_pocket_fill():
    """Lobed + lobe_tube_walls=True + lobe_hollow_void=False => pockets print solid."""
    import json
    orca = sys.modules["orca"]
    host = orca.host
    SF = 1000000
    lo, hi = int(ORIGIN * SF), int((ORIGIN + SIZE) * SF)

    def box_ep():
        ep = host.ExPolygon(host.Polygon())
        for x, y in [(lo, lo), (hi, lo), (hi, hi), (lo, hi)]:
            ep.contour.append(host.Point(x, y))
        return ep

    class Region:
        def __init__(self, surface_type):
            self.slices = host.SurfaceCollection()
            self.slices.append([host.Surface(surface_type, box_ep())])
            self.fill_surfaces = host.SurfaceCollection()

    class Layer:
        def __init__(self, surface_type):
            self._region = Region(surface_type)

        def regions(self):
            return [self._region]

        def make_slices(self):
            pass

        def lslices(self):
            return [box_ep()]

    class Obj:
        def __init__(self, layers):
            self._layers = layers

        def layers(self):
            return self._layers

    class Ctx:
        def __init__(self, step, obj):
            self.step = step
            self.object = obj

        def config_value(self, key):
            return None

    layers = [Layer(host.stInternal) for _ in range(7)]
    obj = Obj(layers)
    ctx = Ctx(orca.slicing.Step.posSlice, obj)

    cap = rt.RebarTubeSliceCapability()
    cap.get_config = lambda: json.dumps({
        "diameter": 6, "grid_spacing": 25, "manual_coords": [],
        "use_lobes": True, "interlock_lobes": 6, "lobe_amplitude": 1.1,
        "lobe_walls": 2, "lobe_tube_walls": True, "lobe_hollow_void": False,
        "resin_hole_diameter": 0.0, "resin_hollow_interior": True, "wall_count": 2,
    })
    result = cap.execute(ctx)
    assert result.status == orca.PluginResult.Success, result.status
    # 7 layers: 5 inner layers get lobed wall + inner tube wall + 6 pockets each
    assert "30 lobe-pocket fill(s)" in result.message, result.message
    print("PASS slice-time lobe-pocket fill:", result.message)


def test_config_ui():
    """Config UI: has_config_ui True, HTML has controls for every field,
    get_default_config returns full defaults, None values keep defaults."""
    cap = rt.RebarTubeSliceCapability()
    assert cap.has_config_ui() is True
    html = cap.get_config_ui()
    assert "<select" in html and 'data-key="resin_hole_surfaces"' in html
    assert 'data-key="use_lobes"' in html and 'type="checkbox"' in html
    assert 'data-key="diameter"' in html and 'type="number"' in html
    # every UI field has a control and a description
    for key, kind, label, desc, *_ in rt._CONFIG_UI_FIELDS:
        assert f'data-key="{key}"' in html, key
        assert f"<b>{label}</b>" in html, label
    # defaults dict matches TubeParams
    defaults = cap.get_default_config()
    p = rt.TubeParams()
    for f in rt.TubeParams.__dataclass_fields__.values():
        assert defaults[f.name] == getattr(p, f.name), f.name
    # None from an empty UI field keeps the dataclass default
    params = rt.TubeParams()
    rt._apply_config_to_params(params, {"diameter": None, "wall_count": 3})
    assert params.diameter == 6.0 and params.wall_count == 3
    print("PASS config UI: controls + defaults + None-skip")


if __name__ == "__main__":
    test_circular_mode()
    test_lobed_mode()
    test_resin_mode()
    test_resin_embedded_tube()
    test_resin_surface_holes()
    test_absolute_extrusion_rejected()
    test_slice_time_pos_slice()
    test_slice_time_pos_prepare_infill()
    test_slice_time_skin_and_hole_ring()
    test_slice_time_lobed()
    test_slice_time_lobe_pocket_fill()
    test_config_ui()
    print("All smoke tests passed.")
