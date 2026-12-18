# Publishing to OrcaCloud (Plugin Hub)

OrcaCloud Plugin Hub: https://cloud.orcaslicer.com → **Plugins** → **Create Plugin**.

## Listing values (copy-paste)

| Field | Value |
|---|---|
| Name | Rebar Reinforcement Tubes |
| Description | Generates continuous, unbroken vertical reinforcement tubes at slice time, clips sparse infill around each tube, and optionally punches resin-injection holes through the part. Supports circular and lobed anti-rotation modes. |
| Version | `1.1.0` (SemVer 2.0.0) |
| Compatible OrcaSlicer version | `2.5.4` (tested on Linux Flatpak; plugin uses the slicing-pipeline API) |
| Icon | `icon.png` (repo root, 512×512) |
| Plugin files | `orca_rebar_tubes_any.py` (single `.py`, ~80 KB) |
| Changelog | see `CHANGELOG.md` (must be ≤ 4000 characters) |
| Tags | `rebar`, `reinforcement`, `resin`, `infill`, `tubes`, `slicing` (≤ 50 tags, ≤ 32 chars each) |
| Visibility | Public or Private — your choice |

## Steps

1. Sign in at cloud.orcaslicer.com with an Orca Cloud account and accept the Plugin Hub Publisher Agreement.
2. Open **Plugins → Create Plugin**.
3. Fill in the fields above; upload `icon.png` as the plugin image and `orca_rebar_tubes_any.py` as the plugin file.
4. Publish. Users install it from Plugin Hub in OrcaSlicer's Plugins dialog.

## Notes

- Plugin files must be `.py` or `.whl`, and the filename must end with a supported OS/arch target before the extension (e.g. `my_plugin_win_x86_64.whl`). Valid targets: `macosx_arm64`, `macosx_x86_64`, `macosx_universal`, `macosx`, `linux`, `linux_arm64`, `linux_x86_64`, `win_arm64`, `win_x86_64`, `win`, `any`. This plugin is pure Python with the `shapely` dependency declared in the PEP 723 header (installed by the host on every OS), so it uses the `any` target: `orca_rebar_tubes_any.py`.
- The PEP 723 header (`[tool.orcaslicer.plugin]`) carries name / description / author / version / icon / license / keywords / summary — keep it in sync with the listing.
- Bump the version whenever plugin files change (Plugin Hub requires it).
- The GitHub repo is https://github.com/probers1/orca-rebar-tubes.git (branch `main`). OrcaCloud also offers a GitHub-publisher flow that links a repository to a plugin listing.
