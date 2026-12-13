# Editable ComfyUI workflow templates

These files are **ComfyUI API-format** graphs (`{"node_id": {"class_type": ..., "inputs": {...}}}`).
They are read at generation time and can be replaced with any graph that your
local ComfyUI install actually exposes.

| File | Mode | Purpose |
| --- | --- | --- |
| `t2i.json` | text-to-image | prompt → still |
| `i2i.json` | image-to-image | current canvas + prompt → still |
| `t2v.json` | text-to-video | prompt → clip (Wan / LTX-Video / CogVideoX / SVD style) |
| `i2v.json` | image-to-video | current canvas + prompt → animated clip |

## Placeholders

Whole-value placeholders keep their JSON type (numbers, booleans). Placeholders
inside a larger string are replaced with their text.

| Placeholder | Value |
| --- | --- |
| `%prompt%` | positive prompt |
| `%negative_prompt%` | negative prompt |
| `%model%` | checkpoint/model name (request model, else Backend Settings model) |
| `%seed%` | fixed seed, or a random seed when the request uses `-1` |
| `%steps%` | sampler steps |
| `%cfg%` | CFG scale |
| `%width%`, `%height%` | render size |
| `%batch%` | batch count (T2I/I2I) |
| `%denoise%` | img2img strength |
| `%frames%`, `%fps%`, `%motion%` | video frame count, frame rate, motion strength |
| `%duration%` | clip duration in seconds |
| `%init_image%` | uploaded source filename for I2I/I2V |

Keys that start with `_` (such as the `_comment` field) are comments and are
removed before the graph is sent to ComfyUI.
