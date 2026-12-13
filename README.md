# Frame Atelier (v0.1.0)

A native Linux offline 2.5D shot editor and H.264 compositor built with PySide6, OpenGL 3.3 EGL (`moderngl`), Pillow, and FFmpeg.

Frame Atelier opens directly onto **Stormglass Station**—a 10-second, 30 fps looping multi-plane scene made of original procedural plates—with no cloud account, no external model download, and no background daemon required.

![Frame Atelier default workspace showing Stormglass Station](docs/images/workspace-default.png)

*Default workspace on launch: **Stormglass Station** at `00.00 s` running on the OpenGL EGL compositor (`OpenGL · NVIDIA GeForce RTX 3050/PCIe/SSE2`), with the five scene layers, inspector, compositing order diagram, and frame timeline.*

---

## Highlights

- **100% Offline Native Desktop App**: Runs locally on Linux x86-64 with a dark PySide6 Fusion UI (`1350×850` default window, `900×600` minimum).
- **Hardware-Accelerated OpenGL 3.3 EGL + CPU Fallback**: Composites premultiplied RGBA layers in `moderngl` over EGL and transparently falls back to Pillow on the CPU (`--backend cpu` or when EGL is unavailable). The top-right status badge displays the live renderer in use.
- **2.5D Depth Parallax Camera**: Each layer carries a `depth`, `scale`, `x`/`y` offset, and `opacity`. The global **Drift** camera parameter animates a seamless closed-loop parallax orbit over the project duration.
- **Editable Layer Stack & Compositing Order**: Reorder layers front-to-back, toggle visibility, add custom text titles, import stills (`.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`), and inspect the live compositing flow.
- **Interactive Polygon Cutouts**: Select any still layer and click **Mask Polygon** to draw a multi-vertex matte; Frame Atelier writes a masked RGBA PNG cutout and inserts it as a new layer above the original without altering the source file.
- **Landscape & Portrait Framing**: Toggle between **Landscape** (`16:9`) and **Portrait** (`9:16`) right in the stage bar, and export matching stills or MP4 videos.
- **Atomic `.frame.json` Projects**: Validates schema invariants (max 16 MB JSON, max 1024 layers), writes via temp-file + `fsync` + `os.replace`, keeps project-local asset paths relative for portability, and supports missing-asset relinking (`File → Relink selected image`).
- **Real H.264 MP4 Export**: Pipes raw `rgb24` frames directly to `ffmpeg` (`libx264`, `yuv420p`, `bt709`, `+faststart`) asynchronously in a worker thread with progress feedback and safe cancellation.

---

## Visual Tour

### Reordering Depth & Scrubbing Parallax

In the default **Stormglass Station** scene, **Stormglass Title** (`depth 0.45`) sits behind **Steel Truss** (`depth 0.75`), partially occluding the lettering. Selecting **Stormglass Title** and clicking **Front** moves it in front of the truss—updating both the viewport and the **COMPOSITING ORDER** diagram—while scrubbing the timeline demonstrates the parallax drift across depths.

![Stormglass Title moved in front of Steel Truss at 01.93 s](docs/images/workspace-title-front.png)

*After clicking **Front** on **Stormglass Title** and scrubbing to frame 58 (`01.93 s`): the title clears the steel truss, the **COMPOSITING ORDER** diagram reflects the updated stack, and `•` in the title bar tracks unsaved edits (`Ctrl+Z` / `Ctrl+Shift+Z` to undo/redo).*

### Portrait (`9:16`) Framing Preview

Switch the aspect selector beside the timecode from **Landscape** to **Portrait** to preview vertical `9:16` framing before exporting a vertical still or `1080×1920` MP4.

![Portrait 9:16 aspect preview in the Frame Atelier viewport](docs/images/workspace-portrait.png)

*Stage aspect switched to **Portrait** (`9:16`), showing the centered vertical crop in the live viewport.*

### Full `1920×1080` Rendered Output

![Full 1920x1080 OpenGL render of Stormglass Station](docs/images/render-stormglass-1080p.png)

*Full `1920×1080` frame rendered directly from the five Stormglass Station layers at `t = 2.0 s`.*

### Stormglass Station Procedural Plate Stack

All demo artwork is generated deterministically in Python (`tools/make_demo_assets.py`) with no external images or imported assets. Below are the four `1600×900` RGBA image plates (composited over a dark transparency grid to show alpha cutouts) alongside the procedural title layer:

![Breakdown of the four procedural RGBA plates in Stormglass Station](docs/images/layers-breakdown.png)

| Stack Order (Back → Front) | Layer ID | Display Name | Kind | Default Depth | Default Scale |
| :--- | :--- | :--- | :--- | :---: | :---: |
| 1 (backmost) | `city` | Flooded City | `image` (`assets/city.png`) | `0.04` | `1.12` |
| 2 | `train` | Platform & Train | `image` (`assets/train.png`) | `0.30` | `1.15` |
| 3 | `title` | Stormglass Title | `text` (`"S T O R M G L A S S"`) | `0.45` | `1.00` |
| 4 | `truss` | Steel Truss | `image` (`assets/truss.png`) | `0.75` | `1.22` |
| 5 (frontmost) | `rain` | Rain on Glass | `image` (`assets/rain.png`) | `0.94` | `1.22` |

---

## Installation

### System Requirements

- **OS**: 64-bit Linux desktop (x86-64)
- **Python**: Python `3.10` or newer with `venv` (verified on Python `3.14.4`)
- **Graphics**: Qt-compatible desktop graphics stack (`libxcb-cursor0` on Debian/Ubuntu); OpenGL 3.3 EGL optional (falls back to CPU Pillow)
- **Video Export**: `ffmpeg` (with `libx264` encoder) and `ffprobe` on `PATH`

On Debian / Ubuntu, install system prerequisites with:

```bash
sudo apt install python3-venv ffmpeg libxcb-cursor0
```

### Per-User Install

Clone the repository and run the installer from inside the directory:

```bash
git clone https://github.com/tbwcheatwood-hue/frame-atelier.git
cd frame-atelier
bash ./install.sh --desktop
```

What `install.sh` installs (strictly per-user; no root access, background service, or driver changes):

- Application files & private virtual environment: `~/.local/share/frame-atelier/` (`.venv/` with `PySide6-Essentials`, `Pillow`, and `moderngl`)
- CLI launcher executable: `~/.local/bin/frame-atelier`
- Application icons: `~/.local/share/icons/hicolor/{64x64,128x128,256x256,512x512}/apps/frame-atelier.png`
- Application menu entry: `~/.local/share/applications/frame-atelier.desktop`
- Desktop shortcut (when `~/Desktop` exists or `--desktop` is passed): `~/Desktop/Frame-Atelier.desktop` (trusted automatically via `gio` on GNOME when available)

### Launching

- From your desktop applications menu (**Frame Atelier**) or desktop shortcut, or
- From a terminal:

```bash
frame-atelier
# or explicit path if ~/.local/bin is not in PATH:
~/.local/bin/frame-atelier
```

### Uninstalling

Remove the per-user files created by `install.sh`:

```bash
rm -rf ~/.local/share/frame-atelier \
       ~/.local/bin/frame-atelier \
       ~/.local/share/applications/frame-atelier.desktop \
       ~/Desktop/Frame-Atelier.desktop \
       ~/.local/share/icons/hicolor/*/apps/frame-atelier.png
```

---

## First Edit Walkthrough

1. **Launch Frame Atelier**: **Stormglass Station** opens automatically with 5 layers and a 10-second loop (`300` frames at `30 fps`).
2. **Reorder a layer**: Select **Stormglass Title** in **SHOT LAYERS · FRONT TO BACK** and click **Front** once to place it ahead of **Steel Truss**. Press `Ctrl+Z` / `Ctrl+Shift+Z` to undo/redo.
3. **Preview parallax**: Click **Play** (or press `Space`) or drag the scrubber / timeline bar. Adjust **Drift** (`0.00–2.00`) in **SHOT CAMERA** and per-layer **Opacity** (`0–1`), **Depth** (`0–1`), **X/Y offset** (`-2` to `2`), and **Scale** (`0.05–4.0`) in **LAYER INSPECTOR**.
4. **Test vertical framing**: Switch the aspect dropdown from **Landscape** to **Portrait** to inspect the `9:16` crop.
5. **Import & mask a still**: Click **Import Still** to add a PNG/JPEG/WebP/BMP layer (up to 32 MP). Select an image layer, click **Mask Polygon**, click at least 3 vertices around the region to keep, and confirm **OK**. A new `<name> cutout` image layer is inserted above the original; uncheck the original layer to isolate the cutout.
6. **Save & relink**: Save your scene as a `.frame.json` file (`Ctrl+S`). Keep source stills accessible—if a file moves, select the layer and choose **File → Relink selected image** (`Ctrl+L`).
7. **Export**:
   - **Snapshot PNG**: Saves a single frame (`1920×1080` in Landscape or `1080×1920` in Portrait).
   - **Export MP4** (`Ctrl+E`): Choose **1080p landscape · 1920 × 1080**, **1080p portrait · 1080 × 1920**, or **720p draft · 1280 × 720** to render an H.264 MP4 asynchronously.

---

## CLI Usage & Options

```text
usage: frame-atelier [-h] [--backend {auto,gpu,cpu}] [--render-demo MP4]
                     [--portrait] [--version]
                     [project]
```

| Flag / Argument | Description |
| :--- | :--- |
| `project` | Optional path to a `.frame.json` project file to open on startup |
| `--backend {auto,gpu,cpu}` | `auto` (default) tries OpenGL 3.3 EGL and falls back to Pillow CPU; `gpu` requires EGL; `cpu` forces Pillow |
| `--render-demo MP4` | Headlessly render the bundled **Stormglass Station** demo to an MP4 file and exit |
| `--portrait` | With `--render-demo`, render at `1080×1920` instead of `1920×1080` |
| `--version` | Print version (`0.1.0`) and exit |

Examples:

```bash
# Open a saved project on CPU backend
frame-atelier ~/Shots/Stormglass.frame.json --backend cpu

# Headless 1080p landscape & portrait demo encodes
frame-atelier --render-demo ./Stormglass.mp4
frame-atelier --render-demo ./Stormglass-vertical.mp4 --portrait
```

---

## Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Ctrl+N` | New empty shot (`Untitled Shot`) |
| `Ctrl+O` | Open `.frame.json` / `.json` project |
| `Ctrl+S` | Save project |
| `Ctrl+Shift+S` | Save project as |
| `Ctrl+D` | Reset / reload **Stormglass Station** demo |
| `Ctrl+L` | Relink selected image layer |
| `Ctrl+E` | Export H.264 MP4 video |
| `Ctrl+Z` | Undo (up to 40 steps) |
| `Ctrl+Shift+Z` | Redo |
| `Space` | Play / Pause timeline |

---

## Project Format (`.frame.json` v1)

Scenes are stored as UTF-8 JSON validated by `fa/model.py` (`Stormglass.frame.json` is included as a reference document):

```json
{
  "version": 1,
  "title": "Stormglass Station",
  "duration": 10,
  "fps": 30,
  "camera": 0.8,
  "layers": [
    {
      "id": "city",
      "name": "Flooded City",
      "kind": "image",
      "path": "assets/city.png",
      "visible": true,
      "opacity": 1.0,
      "depth": 0.04,
      "x": 0.0,
      "y": 0.0,
      "scale": 1.12
    },
    {
      "id": "title",
      "name": "Stormglass Title",
      "kind": "text",
      "text": "S T O R M G L A S S",
      "visible": true,
      "opacity": 1.0,
      "depth": 0.45,
      "x": 0.0,
      "y": -0.19,
      "scale": 1.0
    }
  ]
}
```

Key schema and persistence guarantees:
- **Schema limits**: `version` must be `1`; `duration` `0.01–600` seconds; `fps` integer `1–120`; `layers` up to `1024` unique-ID entries (`image` or `text`); `opacity` `0–1`; positive `scale`; max JSON file size `16 MiB`; max source image resolution `32 MP` (thumbnailed to `3840×2160` for compositing).
- **Portable asset paths**: Assets inside the project directory are written as relative POSIX paths; external assets remain absolute paths.
- **Atomic writes**: `save_project()` writes to a temporary file in the destination directory, `fsync`s file and directory, and swaps via `os.replace()`. Invalid documents fail validation before touching the existing file.

---

## Renderer, Hardware & Current Scope

- **Renderer readout**: The top-right status label shows `Renderer.backend_name` (`OpenGL · <GL_RENDERER>` or `Pillow · CPU`). If it reports `llvmpipe`/`swrast` (`(software)`), EGL fell back to software rasterization. Force CPU mode anytime with `--backend cpu`.
- **v0.1.0 scope**:
  - MP4 exports are silent video-only streams (`-an`, `libx264`, `crf 19`, `veryfast`, `bt709`, `yuv420p`, `+faststart`).
  - The **COMPOSITING ORDER** panel is a live visual diagram of visible layers back-to-front; reorder layers using **Front** / **Back** in the layer list.
  - Project files reference source stills on disk (except polygon cutouts, which are written beside the project under `frame-assets/` or in user app data if unsaved); back up source plates alongside `.frame.json` files.
  - Local AI generation workers (ComfyUI / Ollama / LM Studio), multi-track audio/timeline editing, and Deep OpenEXR are not included in v0.1.0.

---

## Project Structure & Development

```text
frame-atelier/
├── assets/
│   ├── AUTHORSHIP.md          # Provenance of the procedural demo plates
│   ├── city.png               # Layer 1: Flooded City (1600x900 RGBA)
│   ├── train.png              # Layer 2: Platform & Train (1600x900 RGBA)
│   ├── truss.png              # Layer 4: Steel Truss (1600x900 RGBA)
│   └── rain.png               # Layer 5: Rain on Glass (1600x900 RGBA)
├── docs/images/               # README screenshots and plate breakdown
├── fa/
│   ├── __init__.py            # Package version (0.1.0)
│   ├── app.py                 # PySide6 Studio window, timeline, inspector, mask pad
│   ├── demo.py                # Stormglass Station demo project builder
│   ├── model.py               # v1 schema validation & atomic JSON load/save
│   └── render.py              # OpenGL 3.3 EGL + Pillow CPU renderer & FFmpeg MP4 export
├── tests/
│   ├── gui_smoke.py           # Offscreen Qt UI, undo/redo, portrait, save/load, MP4 smoke test
│   ├── test_model.py          # Schema validation, relative paths, atomic save tests
│   └── test_render.py         # CPU/GPU parity, masking, loop closure, FFmpeg export/cancel tests
├── tools/
│   └── make_demo_assets.py    # Deterministic generator for Stormglass Station plates
├── Stormglass.frame.json      # Reference v1 project file
├── install.sh                 # Per-user Linux installer (.venv + launcher + .desktop)
├── launch.py                  # Entry point
└── requirements.txt           # PySide6-Essentials, Pillow, moderngl
```

### Running Tests & Development Checks

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Unit tests (model validation, CPU/GPU render parity, atomic FFmpeg export & cancel)
.venv/bin/python -m unittest discover -s tests -v

# Headless Qt UI & async export smoke test
QT_QPA_PLATFORM=offscreen PYTHONPATH=. .venv/bin/python tests/gui_smoke.py

# Launch from checkout or render demo clips headlessly
.venv/bin/python launch.py
.venv/bin/python launch.py --render-demo ./Stormglass.mp4
.venv/bin/python launch.py --render-demo ./Stormglass-vertical.mp4 --portrait
```

To regenerate the four demo plates in `assets/` (requires `numpy` in addition to `Pillow`):

```bash
.venv/bin/python tools/make_demo_assets.py
```

---

## Asset Authorship

The Stormglass Station plates (`assets/city.png`, `assets/train.png`, `assets/truss.png`, `assets/rain.png`) are original procedural artwork rendered deterministically by `tools/make_demo_assets.py`. See [assets/AUTHORSHIP.md](assets/AUTHORSHIP.md) for details.
