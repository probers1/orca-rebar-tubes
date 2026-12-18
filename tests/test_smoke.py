"""Smoke test for orca_rebar_tubes.py.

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
        psGCodePostProcess = "psGCodePostProcess"

    class SlicingPipelineCapabilityBase:
        def get_config(self):
            return ""

    class base:
        pass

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
    orca.plugin = lambda cls: cls
    orca.request_permissions = lambda **kw: None
    orca.register_capability = lambda cap: None
    sys.modules["orca"] = orca
    sys.modules["orca.slicing"] = slicing


_install_orca_stub()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import orca_rebar_tubes as rt  # noqa: E402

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


if __name__ == "__main__":
    test_circular_mode()
    test_lobed_mode()
    test_resin_mode()
    test_resin_embedded_tube()
    test_resin_surface_holes()
    test_absolute_extrusion_rejected()
    print("All smoke tests passed.")
