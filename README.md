# Frame Atelier (v0.8.0)

A native Linux offline 2.5D shot editor, still compositor and video exporter built with PySide6, OpenGL 3.3 EGL (`moderngl`), Pillow, and FFmpeg. An optional local AI Studio adds text-to-image, image-to-image, text-to-video and image-to-video generation through ComfyUI, a local `diffusers` pipeline or a custom HTTP endpoint. A federated Asset Hub searches Wikimedia, Openverse, NASA, Library of Congress, The Met, Internet Archive, Smithsonian Open Access, third-party stock APIs and local folders, and imports image sets from a GitHub repository or a direct URL. An optional LM Studio drawer writes prompts, titles, scene direction and repo queries locally.

Frame Atelier opens directly onto **Stormglass Station**—a 10-second, 30 fps looping multi-plane scene made of original procedural plates—with no cloud account, no external model download, and no background daemon required.

![Frame Atelier default workspace showing Stormglass Station](docs/images/workspace-default.png)

*Default workspace on launch: **Stormglass Station** at `00.00 s` running on the OpenGL EGL compositor (`OpenGL · NVIDIA GeForce RTX 3050/PCIe/SSE2`), with the canvas-first three-zone shell: a slim action bar, the collapsed Layers rail and contextual inspector, and the frame timeline.*

---

## Highlights

- **100% Offline Native Desktop App**: Runs locally on Linux x86-64 with a dark, high-contrast PySide6 Fusion UI (`1380×900` default window, `960×640` minimum).
- **Canvas First, One Drawer**: A slim action bar keeps Undo, Redo, Fit, 100%, Export and Settings at hand. The left rail switches between **Layers**, **Asset Hub**, **Generate** and **AI Text**, with exactly one drawer open; click the active icon or the collapse arrow to give the canvas the full width. The default viewport keeps at least 70% of the window width.
- **Contextual Inspector**: The right side shows only controls that apply to the selected layer: text content, transform, blend/effects, clip timing or metadata. Advanced generation, Asset Hub and LM Studio parameters sit behind **Advanced** accordions and the Settings dialog (`Ctrl+,`).
- **Hardware-Accelerated OpenGL 3.3 EGL + CPU Fallback**: Composites premultiplied RGBA layers in `moderngl` over EGL and transparently falls back to Pillow on the CPU (`--backend cpu` or when EGL is unavailable). The top-right status badge shows the live renderer.
- **2.5D Depth Parallax Camera**: Each layer carries `depth`, `scale`, `rotation`, `x`/`y` offset and `opacity`. The global **Drift** camera animates a seamless closed-loop parallax orbit over the project duration.
- **Keyframed Motion**: Add keys for position, scale, rotation, opacity and depth at the playhead, with linear, ease-in, ease-out or ease-in/out motion. Keys live in the `.frame.json` document, evaluate in the preview and in every export, and the sampled time is part of the sprite cache key so a keyed layer never shows a stale frame.
- **Audio Track**: Import one music or sound bed, set its offset, volume and mute, and see its waveform over the clip span in the timeline. MP4 exports get AAC audio and WebM exports get Opus audio, trimmed to the export range; GIF stays silent. Missing files do not block an export.
- **Layers, Groups & Media**: Reorder layers front-to-back by drag or with **Front** / **Back**; group layers into folders; lock and solo layers; import stills (`.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`) or animated clips (`.mp4`, `.webm`, `.gif`); and drag files straight onto the canvas.
- **Studio Viewport**: Smooth wheel zoom and spacebar-drag pan, **Fit** and **100%** zoom, toggleable rule-of-thirds, center crosshair and safe-margin guides, direct on-canvas selection, drag, scale and rotate handles, Shift constraint, and edge/center snapping.
- **Non-Destructive Compositing**: Six blend modes (**Normal**, **Multiply**, **Screen**, **Overlay**, **Soft Light**, **Add**) plus per-layer opacity, Gaussian blur, drop shadow, glow, tint and exposure. Effects and rotation stay live and reversible.
- **Aspect Presets**: Work and export in **16:9 landscape**, **9:16 portrait**, **1:1 square** or **4:5 portrait**. The preset drives the live viewport, stills and video.
- **High-DPI Still Export**: Supersampled 2× renders saved as PNG, WebP or JPEG in a background worker with cancellation.
- **Video Export**: FFmpeg-backed **H.264 MP4**, **VP9 WebM** and **GIF**, rendered on a worker thread with progress and safe cancellation. Long CPU MP4/WebM exports without an audible track split the frames across worker processes and join the segments, so a 1080p shot uses more than one core. During an export, each video layer is decoded in batches of up to 12 frames in one FFmpeg run; previews still decode one frame at a time.
- **Clip Upscale & Interpolation**: After a generated clip finishes, the **Queue** tab can write a larger or smoother copy. **Upscale** scales 1.5× to 4× with Lanczos, **Frame rate** interpolates to 24, 30, 60 or 120 fps with FFmpeg `minterpolate`, and both can combine in one pass. This also works when ComfyUI has no upscale or RIFE nodes. The source clip stays untouched and a new file is added to the job.
- **Live Playback with Sound**: Playback follows the wall clock, so a slow render drops frames instead of slowing the shot. The project audio track plays in sync when an audio device and QtMultimedia are available; otherwise playback stays silent and the status bar says why.
- **Motion Track**: A key track under the timeline shows the active layer's current property. Click a key to select it, drag it to retime between its neighbours, or double-click empty space to add a key. A drag is one undo step.
- **Group Transforms**: A group's scale, position, rotation, depth and opacity now reach every child. Animated group keys move the whole folder.
- **Camera Moves**: **Keys…** beside **Drift** stores camera keys that replace the fixed drift value during the shot.
- **Per-Layer Clip Audio**: A video layer can carry its own sound with volume, mute and fade. MP4 and WebM exports mix it with the project track. A looping clip's sound plays for its first pass.
- **Text Styling**: Text layers choose a serif, sans or mono face, size, left/centre/right alignment, colour and outline, with up to four lines.
- **Start Window & Recovery**: **File → Start window…** (`Ctrl+Shift+O`) lists recent projects with thumbnails. At launch, a newer autosave offers **Restore**, **Discard** or **Keep both**.
- **Mask Refinement**: Feather and invert control a still layer's alpha, and **Edit points…** reopens the stored cutout polygon to rebuild the masked image.
- **Local AI Studio**: The **Generate** drawer has **Image (T2I/I2I)**, **Video (T2V/I2V)**, **Queue/History** and **Backend Settings** tabs. Primary backend is a local ComfyUI server (HTTP + optional WebSocket progress/previews, editable workflow JSONs). Optional local `diffusers` and generic OpenAI-compatible/custom HTTP image endpoints are also supported. Generated media lands in the project-local `generated/` folder and can be inserted or used to replace a layer, with full generation metadata (engine, model, prompt, negative prompt, seed, steps, CFG). Seed, CFG, steps, negative prompt, workflow JSON and acceleration options are under **Advanced**. Finished and failed jobs are saved to the per-user generation history, and **Reuse settings** loads a past job's prompt, model, seed, size, frame count and FPS into the panel without starting a new job. A finished video result can be **upscaled** or **frame-interpolated** from the **ENHANCE RESULT** area of the **Queue** tab. **Variations** queues up to four takes with walking seeds, **Lock seed** keeps the last finished seed, and a **COMPARE** strip shows the still results of the selected job. ComfyUI users can pick an installed **LoRA** and its strength under **Advanced**; the backend inserts the loader node between the checkpoint and the sampler.
- **Image-to-Video Source Prep**: An I2V job can use the rendered canvas, the selected layer or an imported image. The source is converted to RGB, resized to the target aspect with **Crop to fill** or **Letterbox**, and rounded so both sides divide by 16. This stops latent-size errors and out-of-memory failures in video nodes. The **Generate** drawer shows a preview of the imported source and a **Clear** button.
- **Federated Asset Hub**: Search Wikimedia Commons, Openverse, NASA, Library of Congress, The Met, Internet Archive, Smithsonian Open Access, Unsplash, Pexels, Pixabay and local folders at the same time. Results show license, author and size with cached thumbnails; insert them as layers, replace a layer, send them to Img2Img/I2V, or copy attribution. Unreachable sources back off for 60 seconds so one slow service cannot stall a search. Local folders are indexed in a background thread and the first search returns a partial page within a short budget instead of waiting on a huge folder. A **RECENT IMPORTS** shelf keeps the last 60 imported assets across restarts, and **File → Export credits…** writes a Markdown or CSV credit sheet from the stored source, author and license.
- **GitHub & Direct URL Import**: Type `owner/repo`, `owner/repo@branch#subfolder` or a full GitHub URL to list every PNG, JPEG and WebP in that tree, then insert results like any search hit. A direct `http(s)` image URL downloads one file into `assets/imported/`; only image content types are accepted, and the file is capped at 40 MB. An optional GitHub token raises the API rate limit.
- **AI Text · LM Studio**: Optional local LM Studio workflows for prompt enhancement, title/copy, repo queries and **Scene Art Director**. Scene direction receives the current stage aspect, and the handoff can unload LM Studio before T2I/T2V to release VRAM.
- **Named Versions**: **File → Versions…** saves a named snapshot of the shot, lists the last 20 per project with their time and size, and restores one without changing the current file path. A damaged snapshot is skipped instead of blocking the list.
- **Export Range & Presets**: Render the whole shot or an in/out range, and save range presets with a name and format. The export dialog shows the range and the progress text repeats it.
- **Portable Projects**: `schema_version` migration for legacy `.frame.json` files, atomic saves, crash-safe autosave and recovery, one-click asset relinking, and **Package Project** to bundle the document plus referenced assets as a portable folder or zip.
- **Shared Undo/Redo**: Transforms, reordering, visibility, property edits, AI layer insertions and deletions all go through one command stack (`Ctrl+Z` / `Ctrl+Shift+Z`).
- **Responsive Editing**: A latest-wins preview queue and background still/video encoders keep the window responsive while you drag, scrub or export.

---

## Visual Tour

### Reordering Depth & Scrubbing Parallax

In the default **Stormglass Station** scene, **Stormglass Title** (`depth 0.45`) sits behind **Steel Truss** (`depth 0.75`), partially occluding the lettering. Open the **Layers** rail, select **Stormglass Title** and click **Front** to move it in front of the truss—the viewport and front-to-back layer stack update together—while scrubbing the timeline demonstrates the parallax drift across depths.

![Stormglass Title moved in front of Steel Truss at 01.93 s](docs/images/workspace-title-front.png)

*After clicking **Front** on **Stormglass Title** and scrubbing to frame 58 (`01.93 s`): the title clears the steel truss, the **Layers** drawer reflects the updated front-to-back stack, and `•` in the title bar tracks unsaved edits (`Ctrl+Z` / `Ctrl+Shift+Z` to undo/redo).*

### Aspect Presets

Use the aspect selector beside the timecode to switch between **Landscape 16:9**, **Portrait 9:16**, **Square 1:1** and **Portrait 4:5**. The viewport and every export use the selected preset.

![Portrait 9:16 aspect preview in the Frame Atelier viewport](docs/images/workspace-portrait.png)

*Stage aspect switched to **Portrait 9:16**, showing the centered vertical crop in the live viewport. Square 1:1 and Portrait 4:5 use the same controls.*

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
- **Video Export**: `ffmpeg` (with `libx264` and `libvpx-vp9`) and `ffprobe` on `PATH`

On Debian / Ubuntu, install system prerequisites with:

```bash
sudo apt install python3-venv ffmpeg libxcb-cursor0
```

The AI Studio is optional and local-first. Install and start ComfyUI separately if you want generation; Frame Atelier starts and edits normally without it. `diffusers` and `torch` are optional extras and are imported only when that backend is used.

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
2. **Reorder a layer**: Select **Stormglass Title** in **SHOT LAYERS · FRONT TO BACK** and click **Front** once to place it ahead of **Steel Truss**. Press `Ctrl+Z` / `Ctrl+Shift+Z` to undo/redo; the shared stack covers reordering, transforms, visibility and property edits.
3. **Navigate the viewport**: Scroll to zoom, hold `Space` and drag to pan, click **Fit** or **100%**, and enable **Thirds**, **Center** or **Safe** guides from the **View** menu. Drag a layer to move it, use the corner handles to scale and the top handle to rotate; hold `Shift` to constrain.
4. **Pick an aspect preset**: Switch between **Landscape 16:9**, **Portrait 9:16**, **Square 1:1** and **Portrait 4:5** in the stage bar. The viewport and exports follow the preset.
5. **Import and mask**: Click **Import** to add a still or clip, or drop files onto the canvas. Select an image layer, click **Mask Polygon**, click at least 3 vertices around the region to keep, and confirm **OK**. A new `<name> cutout` layer is inserted above the original without changing the source file. In **MASK**, set **Feather** or **Invert**, or use **Edit points…** to reopen the polygon. For a music bed, use **File → Import audio…** (`Ctrl+Shift+I`).
6. **Composite**: In **LAYER INSPECTOR**, set **Blend**, **Opacity**, **Blur**, **Exposure**, **Drop shadow**, **Glow** and **Tint**. Use **Group**, **Lock** and **Solo** in the layer panel to organise and isolate work. To animate a transform, move the playhead and click **◆** beside **X offset**, **Y offset**, **Scale**, **Rotation**, **Opacity** or **Depth**. The key track under the timeline shows the current property; drag a key to retime it, or double-click empty space to add one. **Keys…** beside **Drift** edits camera moves.
7. **Generate locally (optional)**: Open the **Gen** rail (`Ctrl+G`) and choose **Image** or **Video**. Set the prompt and **Match Canvas**, set **Variations** for up to four takes, and enable **Lock seed** to reuse the last finished seed. Open **Advanced** for the negative prompt, model, seed, steps, CFG and resolution, then **Generate**. The **COMPARE** strip shows the still results of the selected job. For **Canvas to Video (I2V)** pick the source, the **Fit** mode and the aspect in the same **Advanced** panel. ComfyUI users can pick a **LoRA** and strength there too. Watch progress in **Queue/History**, cancel a job, or use **Free VRAM** after a batch. Insert the result as a layer or replace the selected layer.
8. **Search and import assets (optional)**: Open the **Assets** rail (`Ctrl+Shift+A`), type a query and press **Search**. Filter by repository or shape; Wikimedia, Openverse, NASA, Library of Congress, The Met, Internet Archive and local folders need no key. Use the import row for a GitHub repository or a direct image URL, then double-click any result to insert it. Send a result to Img2Img/I2V, or copy its attribution from the card menu. Add local folders and optional API keys under **Advanced** or **Settings** (`Ctrl+,`).
9. **Direct text locally (optional)**: Open **AI Text** (`Ctrl+Shift+T`) to run LM Studio workflows. **Scene Art Director** sends the current stage aspect with the scene; **AI Keywords** fills the Asset Hub search from a scene concept.
10. **Save, package and recover**: Save (`Ctrl+S`) to `.frame.json`. **Package** (`Ctrl+P`) bundles the document and every referenced asset as a zip. If an asset moves, select the layer and use **Relink** (`Ctrl+L`). Autosave keeps a crash-safe recovery document; **File → Recover autosave** restores it.
11. **Export**:
   - Long CPU MP4/WebM exports without sound use parallel segment workers automatically.
   - **Save still** (`Ctrl+Shift+S`): supersampled PNG, WebP or JPEG in the selected preset, rendered in a background worker.
   - **Export** (`Ctrl+E`): H.264 MP4, VP9 WebM or GIF in the selected preset. Set a start and end time, or pick a saved range preset. MP4 and WebM mux the imported audio; GIF is silent. The render runs with progress and cancellation.

### Keyframed Motion

The **MOTION** section of the inspector edits one property track at a time.

1. Select a layer and move the playhead to the time you want.
2. Click **◆** beside a transform value. This writes a key at the playhead with the field value.
3. Move the playhead, change the value, and click **◆** again. The preview shows the move between the two keys.
4. Pick the property under **Property** to see its keys. **Set key** writes the time and value in the editor, **Remove** deletes the selected key, and **Go to** seeks the playhead to it.
5. Set **Ease** on a key to control the move from that key to the next one: **Linear**, **Ease in**, **Ease out** or **Ease in/out**.

A property with keys ignores its base field during playback. Remove every key for that property to edit the base value again. Each keyframe edit is one undo step.

---

## Archive Sources & Importers

### Search Repositories

The Asset Hub queries every enabled repository in parallel and merges the results. Each provider has its own timeout and circuit breaker; two failures pause a source for 60 seconds.

| Repository | API key | Content |
| :--- | :--- | :--- |
| Wikimedia Commons | none | Free-licensed photographs, art and diagrams |
| Openverse | none | CC-licensed images from many collections |
| NASA | none | Public-domain space and Earth imagery |
| Library of Congress | none | Public-domain photos from the LoC collections |
| The Met | none | Public-domain objects from the Met collection |
| Internet Archive | none | Images from Archive.org items |
| Smithsonian Open Access | `smithsonian_key` | Museum images and objects (free key) |
| Unsplash, Pexels, Pixabay | stock keys | Stock photos |
| Local Library | none | Folders you add on this machine |

Set keys under **Settings** (`Ctrl+,`) or in the Asset Hub **Advanced** area. The archive and museum sources show license, author and object page; use **Copy Attribution** on the card menu to take the credit line.

### GitHub Repository Import

Type a repository spec in the import row and press **Import GitHub**:

| Spec | Example |
| :--- | :--- |
| `owner/repo` | `octocat/Hello-World` |
| `owner/repo@branch` | `owner/assets@dev` |
| `owner/repo#subfolder` | `owner/assets#textures/rock` |
| `owner/repo@branch#subfolder` | `owner/assets@dev#textures/rock` |
| GitHub URL | `https://github.com/owner/assets/tree/dev/textures` |

Only `.png`, `.jpg`, `.jpeg` and `.webp` files are listed. The tree comes from the GitHub API; a token in **Settings** raises the rate limit. Results load in pages of 60 and insert or send to I2V like a search hit.

### Direct URL Import

**Import URL** downloads one image over `http` or `https`. The importer checks the content type, accepts only image data, stops above 40 MB and writes the file with an atomic rename into `assets/imported/`. It rejects a bad scheme, a redirect to a non-image type and an oversized file with a clear message.

### Image-to-Video Prep

Every I2V job passes its source through one prep step before upload. The source can be the rendered canvas, the selected layer or an imported image. The step:

- applies the EXIF orientation and converts the image to RGB;
- scales it to the target size with **Crop to fill** (`cover`) or **Letterbox** (`contain`);
- rounds both sides to a multiple of 16 between 16 and 4096 pixels.

The aspect presets map to `1280×720` (16:9), `720×1280` (9:16) and `960×960` (1:1). A custom width and height are rounded the same way. With ComfyUI, the prepared PNG is uploaded through `/upload/image` and its name fills the `LoadImage` node.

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
| `--version` | Print version (`0.8.0`) and exit |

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
| `Ctrl+Shift+O` | Start window with recent projects |
| `Ctrl+S` | Save project |
| `Ctrl+Alt+S` | Save project as |
| `Ctrl+Shift+S` | Save a still (PNG / WebP / JPEG) |
| `Ctrl+D` | Reset / reload **Stormglass Station** demo |
| `Ctrl+L` | Relink selected image or video layer |
| `Ctrl+P` | Package project and assets as a zip |
| `Ctrl+E` | Export MP4 / WebM / GIF |
| `Ctrl+Z` | Undo (up to 100 steps) |
| `Ctrl+Shift+Z` | Redo |
| `Ctrl+Space` | Play / pause timeline |
| `Ctrl+0` | Fit to view |
| `Ctrl+1` | Zoom 100% |
| `Ctrl+G` | Show the Generate drawer |
| `Ctrl+Shift+A` | Show the Asset Hub drawer |
| `Ctrl+Shift+T` | Show the AI Text drawer |
| `Ctrl+Shift+I` | Import an audio track |
| `Ctrl+,` | Open Settings (Asset Hub and AI Text) |
| `F1` | Keyboard shortcut cheat sheet |

Viewport: wheel zooms, `Space`+drag pans, drag the layer to move, corner handles scale, the top handle rotates, and `Shift` constrains movement or snaps rotation.

---

## Project Format (`.frame.json` v1 + `schema_version` 2)

Scenes are UTF-8 JSON validated by `fa/model.py` (`Stormglass.frame.json` is included as a reference document). The core stays `version: 1`; new files also write `schema_version: 2`. Legacy documents without it load unchanged and are migrated in memory.

```json
{
  "version": 1,
  "schema_version": 2,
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
      "scale": 1.12,
      "rotation": 0.0,
      "locked": false,
      "solo": false,
      "parent": null,
      "blend_mode": "normal",
      "effects": {"blur": 0.0, "exposure": 0.0, "tint": [1, 1, 1], "shadow": 0.0, "glow": 0.0}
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

- **Layer kinds**: `image`, `text`, `video` and `group`. Video layers add `fps`, `loop_mode` (`loop`, `pingpong`, `once`), `trim_in` and `trim_out`.
- **Keyframes**: A layer may add `keyframes`, a mapping from `x`, `y`, `scale`, `rotation`, `opacity` or `depth` to a list of `{"t": seconds, "v": value, "ease": "linear"}` entries. Eases are `linear`, `ease_in`, `ease_out` and `ease_in_out`; each key's ease controls the move to the next key. Values hold before the first key and after the last. Times must increase, times stay within `0–600` seconds, and a track may hold up to `256` keys. A document without `keyframes` renders exactly as before.
- **Camera keys**: An optional project key `camera_keys` holds the same `{"t", "v", "ease"}` entries for the camera. Keys replace the fixed `camera` value while they exist; an empty or absent list keeps the current drift.
- **Scene controls**: A layer may add `text_font` (`serif`, `sans`, `mono`), `text_size` (`0.1–8`), `text_align` (`left`, `center`, `right`), `text_color` (`#rrggbb`), `text_outline` (`0–24`), `audio_volume` (`0–2`), `audio_muted`, `audio_fade` (`0–10` s), `mask_feather` (`0–64` px), `mask_invert`, and for an edited cutout `mask_polygon` (normalised points) with `mask_source`. Absent fields keep the previous look.
- **Group transforms**: A layer's `parent` group contributes its scale, offset, rotation, depth and opacity to the child, and animated group keys apply at the current time.
- **Audio**: An optional project key `audio` holds `path`, `offset` (seconds, may be negative), `volume` (`0–2`) and `muted`. **Package Project** copies the track into `assets/`. A missing file is reported but does not block opening or a silent export.
- **Groups and AI metadata**: `parent` points at a group layer; `generation_metadata` records `engine`, `model`, `prompt`, `negative_prompt`, `seed`, `steps`, `cfg`, dimensions, frames and duration for generated media.
- **Additive migration**: Unknown keys are preserved on round-trip; missing optional fields get defaults when the app migrates a document. `load_project()` without `migrate=True` returns a legacy document exactly as written.
- **Schema limits**: `version` must be `1`; `duration` `0.01–600` seconds; `fps` integer `1–120`; up to `1024` unique-ID layers; `opacity` `0–1`; positive `scale`; max JSON file size `16 MiB`; max source media resolution `32 MP`.
- **Portable asset paths**: Assets inside the project directory are written as relative POSIX paths; external assets remain absolute paths. **Package Project** copies every referenced asset into `assets/` and rewrites the saved document.
- **Atomic writes**: `save_project()` writes to a temporary file in the destination directory, `fsync`s file and directory, and swaps via `os.replace()`. Invalid documents fail validation before touching the existing file.
- **Autosave**: A saved project keeps a hidden sibling `.<name>.autosave.frame.json`; an untitled shot uses `~/.local/share/frame-atelier/autosave/`. Recovery documents are written atomically and discarded on a successful save.

---

## Renderer, Hardware & Current Scope

- **Renderer readout**: The top-right status label shows `Renderer.backend_name` (`OpenGL · <GL_RENDERER>` or `Pillow · CPU`). If it reports `llvmpipe`/`swrast` (`(software)`), EGL fell back to software rasterization. Force CPU mode anytime with `--backend cpu`.
- **Render paths**: The OpenGL path composites normal, unaffected layers. Blend modes, effects and rotation use the Pillow CPU path so the result stays deterministic and identical between backends.
- **Per-layer cache**: Source images, video frames, text textures and transformed sprites are cached. Moving or editing one layer does not re-transform unchanged layers. Sprite cache keys include the sampled time, so a keyed layer is prepared again at each distinct moment. A project with any keyframes uses the CPU compositor, because opacity and rotation can animate.
- **Exports**: MP4 (`libx264`, `yuv420p`, `bt709`, `+faststart`), WebM (`libvpx-vp9`) and GIF. An audio track is muxed as AAC in MP4 and Opus in WebM, trimmed to the export range; GIF is silent. Stills are rendered at 2× and downsampled with Lanczos. Video layers are decoded in batches while an export runs: one FFmpeg process fills up to 12 frames or 32 MB, and the decoded frames stay in the bounded per-layer video cache. Scrub previews keep the single-frame path.
- **AI Studio scope**: Generation, Asset Hub and AI Text are optional and local-first. ComfyUI is the primary generation backend; `diffusers`, custom HTTP endpoints and LM Studio are optional. No cloud account is required, no machine-learning package is imported at startup, and local library indexing runs off the UI thread.
- **Not included**: a multi-track audio mixer, cloud generation, Deep OpenEXR, and collaboration features. Clip sound plays one pass, so a looping clip's audio does not repeat.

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
│   ├── __init__.py            # Package version (0.8.0)
│   ├── anim.py               # Keyframe tracks, easing and per-time layer copies
│   ├── audio.py              # Audio probe, waveform peaks and export filtering
│   ├── credits.py            # Markdown and CSV credit sheets for imported assets
│   ├── app.py                 # Studio window, three-zone shell and application wiring
│   ├── config.py              # Per-user config for Asset Hub and LM Studio
│   ├── contracts.py           # Shared schema, job and history contracts
│   ├── demo.py                # Stormglass Station demo project builder
│   ├── model.py               # Schema validation, migration, atomic save/package
│   ├── playback.py            # Wall-clock playback clock and optional audio player
│   ├── render.py              # OpenGL/CPU compositor, cache, still and video export
│   ├── export_parallel.py     # Segment workers and concat for fast CPU exports
│   ├── gen/                   # Local-first generation backends and job queue
│   │   ├── base.py            # Backend contract and dependency-free helpers
│   │   ├── comfyui.py         # ComfyUI HTTP + optional WebSocket adapter
│   │   ├── diffusers_local.py # Optional local diffusers pipeline
│   │   ├── enhance.py         # FFmpeg upscale and frame interpolation for clips
│   │   ├── http_api.py        # OpenAI-compatible / custom HTTP adapter
│   │   ├── i2v_prep.py        # RGB, fit and 16-divisible sizing for I2V sources
│   │   ├── history_store.py   # Persisted generation history and reuse mapping
│   │   ├── queue.py           # Background jobs, progress, cancellation, VRAM hook
│   │   └── workflows/         # Editable ComfyUI API-format templates
│   ├── llm/                   # LM Studio client, prompts and background worker
│   ├── repos/                 # Asset Hub providers, GitHub tree and URL importers
│   │   ├── loc.py             # Library of Congress photos
│   │   ├── met.py             # The Met Open Access
│   │   ├── internet_archive.py # Internet Archive image search
│   │   ├── smithsonian.py     # Smithsonian Open Access (API key)
│   │   ├── github_repo.py     # GitHub tree listing and raw downloads
│   │   ├── direct_url.py      # Direct image URL import with size and type checks
│   │   └── recent.py          # Recent-import shelf store
│   ├── state/                 # Shared history, session, dirty state and autosave
│   │   ├── projects.py        # Recent-project list and thumbnails
│   │   └── versions.py        # Named project snapshots
│   └── ui/                    # Canvas, rail/drawer shell, inspector, panels, settings
│       ├── camera_dialog.py   # Camera-move key editor
│       ├── export_dialog.py   # Range, format and saved export presets
│       ├── keytrack.py        # Draggable motion key track for the timeline
│       ├── versions_dialog.py # Named snapshot list, save, restore and delete
│       └── welcome_dialog.py  # Recent-project start window and recovery prompt
├── tests/
│   ├── gui_smoke.py           # Offscreen shelf, drawer, inspector and export checks
│   ├── test_gen_engine.py     # Mocked queue, ComfyUI payload, cancellation, VRAM
│   ├── test_gen_history.py    # Persisted job history, prune and reuse mapping
│   ├── test_lmstudio.py       # LM Studio API parsing, streaming and unload
│   ├── test_anim.py           # Keyframe easing, validation and render cache
│   ├── test_audio.py          # Audio schema, peaks, packaging and FFmpeg mux
│   ├── test_credits.py        # Credit collection, dedupe, Markdown and CSV
│   ├── test_export_range.py   # Range math, presets and real encoders
│   ├── test_lora.py           # LoRA discovery and ComfyUI node wiring
│   ├── test_versions.py       # Snapshot store, cap and restore
│   ├── test_enhance.py        # Clip upscale, interpolation, validation and naming
│   ├── test_gen_ui.py         # Queue tab enhance controls with a stub queue and real clip
│   ├── test_video_batch.py    # Batched video-layer decode and cache bounds
│   ├── test_export_parallel.py # Segment workers, concat, cancel and atomic output
│   ├── test_playback.py       # Wall-clock clock, frame drop and silent audio fallback
│   ├── test_projects.py       # Recent list, thumbnails, start window and recovery
│   ├── test_keytrack.py       # Key hit testing, drag clamping and signals
│   ├── test_scene_controls.py # Group transforms, camera keys, text and mask fields
│   ├── test_model.py          # Schema, migration, packaging, history, autosave
│   ├── test_render.py         # Cache, blend modes, effects, presets, FFmpeg
│   └── test_repos.py          # Asset Hub providers, importers, timeouts, dedupe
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
.venv/bin/pip install -r requirements.txt pytest

# Unit tests (model, migration, history, autosave, render, generation queue)
.venv/bin/python -m pytest tests -q

# Headless Qt UI, shared history, aspect presets and async export smoke test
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
