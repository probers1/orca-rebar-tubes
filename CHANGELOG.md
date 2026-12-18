# Changelog

## 1.1.0

- **Slice-time rewrite:** tubes are injected during slicing (`posSlice` / `posPrepareInfill`), so they appear in the G-code preview and print on the Slice button — no post-processing step.
- **Lobed anti-rotation mode:** cosine-modulated lobe teeth key the tube against rotation; optional inner tube walls create the lobe void; lobe pockets print solid when `lobe_hollow_void` is off.
- **Resin injection:** hollow tube bore, resin holes punched through top/bottom/both surfaces, perimeter ring on skin layers.
- **HTML config UI:** dropdowns, number inputs, checkboxes and per-parameter descriptions replace the JSON editor.
- **Skin-aware injection:** tube walls on inner layers only; resin-hole ring on skin layers only.

## 1.0.0

- Initial G-code post-processing plugin: circular reinforcement tubes, infill clipping, M83 relative-extrusion output.
