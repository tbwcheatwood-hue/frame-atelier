"""Local ComfyUI backend: HTTP workflow execution with optional live previews.

The adapter speaks ComfyUI's API-format workflow protocol.  It never imports a
machine-learning package: HTTP uses :mod:`urllib` and the live WebSocket feed
uses the optional ``websocket-client`` package when it is installed, with a
plain ``/history`` poll as the fallback.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import tempfile
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from fa.contracts import GEN_MODES, GenRequest, GenResult, GenSettings

from .base import (
    BackendError,
    GenerationBackend,
    check_cancel,
    download_url,
    emit,
    http_request,
    output_filename,
    random_seed,
    resolve_output_dir,
)

WORKFLOW_DIR = Path(__file__).resolve().parent / "workflows"
DEFAULT_MODEL = "v1-5-pruned-emaonly.safetensors"
MAX_PREVIEW_BYTES = 8 * 1024 * 1024

log = logging.getLogger(__name__)

_PLACEHOLDER = re.compile(r"%([A-Za-z_][A-Za-z0-9_]*)%")


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, number))


def _clamp_float(value: Any, low: float, high: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if number != number:  # NaN
        return default
    return max(low, min(high, number))


def substitute(value: Any, context: dict[str, Any]) -> Any:
    """Replace ``%name%`` placeholders, preserving JSON types for whole values."""
    if isinstance(value, dict):
        return {key: substitute(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [substitute(item, context) for item in value]
    if isinstance(value, str):
        matches = _PLACEHOLDER.findall(value)
        if len(matches) == 1 and value.strip() == f"%{matches[0]}%":
            return context.get(matches[0], value)

        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in context:
                return match.group(0)
            return str(context[key])

        return _PLACEHOLDER.sub(replace, value)
    return value


def _strip_comments(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_comments(item)
            for key, item in value.items()
            if not str(key).startswith("_")
        }
    if isinstance(value, list):
        return [_strip_comments(item) for item in value]
    return value


def _short(raw: bytes, limit: int = 400) -> str:
    text = raw.decode("utf-8", errors="replace").strip()
    return text[:limit] if text else "no response body"


def _is_link(value: Any) -> bool:
    """True for an API-format link such as ``["4", 0]``."""
    return (isinstance(value, list) and len(value) == 2
            and isinstance(value[0], str) and isinstance(value[1], int))


def _sanitize_graph(value: Any) -> dict[str, Any]:
    """Keep only API-format nodes, dropping UI wrappers and comments."""
    if not isinstance(value, dict):
        return {}
    graph: dict[str, Any] = {}
    for key, node in value.items():
        if not isinstance(node, dict):
            continue
        class_type = node.get("class_type")
        inputs = node.get("inputs")
        if not class_type or not isinstance(inputs, dict):
            continue
        graph[str(key)] = {"class_type": str(class_type), "inputs": inputs}
    return graph


def _normalize_graph(graph: dict[str, Any]) -> None:
    """Coerce sampler and latent values to types and defaults ComfyUI accepts."""
    for node in graph.values():
        class_type = node.get("class_type")
        inputs = node.get("inputs")
        if class_type in ("KSampler", "KSamplerAdvanced"):
            if not _is_link(inputs.get("seed")):
                inputs["seed"] = _clamp_int(inputs.get("seed"), 0, 2 ** 32 - 1, 0)
            if not _is_link(inputs.get("steps")):
                inputs["steps"] = _clamp_int(inputs.get("steps"), 1, 150, 20)
            if not _is_link(inputs.get("cfg")):
                inputs["cfg"] = _clamp_float(inputs.get("cfg"), 0.0, 30.0, 7.0)
            if not _is_link(inputs.get("denoise")):
                inputs["denoise"] = _clamp_float(inputs.get("denoise"), 0.0, 1.0, 1.0)
            for key, default in (("sampler_name", "euler"), ("scheduler", "normal")):
                value = inputs.get(key)
                if _is_link(value):
                    continue
                text = str(value).strip() if value is not None else ""
                inputs[key] = text or default
        elif class_type == "EmptyLatentImage":
            for key, default in (("width", 1024), ("height", 1024)):
                value = inputs.get(key)
                if _is_link(value):
                    continue
                size = _clamp_int(value, 64, 4096, default)
                inputs[key] = max(64, size // 8 * 8)
            if not _is_link(inputs.get("batch_size")):
                inputs["batch_size"] = _clamp_int(inputs.get("batch_size"), 1, 16, 1)


class ComfyUIBackend(GenerationBackend):
    name = "comfyui"

    def __init__(self, settings: GenSettings | None = None):
        super().__init__(settings)
        self.host = (self.settings.host or "127.0.0.1").strip()
        try:
            self.port = int(self.settings.port or 8188)
        except (TypeError, ValueError):
            self.port = 8188

    # -- endpoint helpers -------------------------------------------------
    def _base(self, settings: GenSettings | None = None) -> str:
        settings = settings or self.settings
        host = (settings.host or self.host or "127.0.0.1").strip()
        if "://" in host:
            parsed = urllib.parse.urlparse(host)
            host = parsed.hostname or "127.0.0.1"
        host = host.strip().strip("/")
        try:
            port = int(settings.port or self.port or 8188)
        except (TypeError, ValueError):
            port = 8188
        if not 0 < port < 65536:
            port = 8188
        return f"http://{host or '127.0.0.1'}:{port}"

    def available(self) -> bool:
        return True

    # -- model and node discovery ----------------------------------------
    def object_info(self, class_type: str | None = None,
                    settings: GenSettings | None = None) -> dict[str, Any]:
        """Return ComfyUI's node definitions, or ``{}`` when unavailable."""
        base = self._base(settings)
        url = base + "/object_info"
        if class_type:
            url += "/" + urllib.parse.quote(str(class_type))
        try:
            status, raw = http_request(url, timeout=8)
        except BackendError:
            return {}
        if status != 200:
            return {}
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def _checkpoint_list(self, settings: GenSettings | None = None) -> list[str] | None:
        """Return installed checkpoints, or ``None`` when ComfyUI cannot say."""
        base = self._base(settings)
        try:
            status, raw = http_request(base + "/models/checkpoints", timeout=5)
        except BackendError:
            status, raw = 0, b""
        if status == 200:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                payload = None
            if isinstance(payload, list):
                return [str(item).strip() for item in payload if str(item).strip()]
        info = self.object_info("CheckpointLoaderSimple", settings)
        required = ((info.get("CheckpointLoaderSimple") or {}).get("input") or {}) \
            .get("required") or {}
        entry = required.get("ckpt_name")
        if isinstance(entry, (list, tuple)) and entry and isinstance(entry[0], list):
            return [str(item).strip() for item in entry[0] if str(item).strip()]
        return None

    def list_checkpoints(self, settings: GenSettings | None = None) -> list[str]:
        return self._checkpoint_list(settings) or []

    def _lora_list(self, settings: GenSettings | None = None) -> list[str] | None:
        """Return installed LoRAs, or ``None`` when ComfyUI cannot say."""
        info = self.object_info("LoraLoader", settings)
        node = info.get("LoraLoader") if isinstance(info, dict) else None
        if not isinstance(node, dict):
            full = self.object_info(None, settings)
            node = full.get("LoraLoader") if isinstance(full, dict) else None
        if not isinstance(node, dict):
            return None
        required = (node.get("input") or {}).get("required") or {}
        entry = required.get("lora_name")
        if isinstance(entry, (list, tuple)) and entry and isinstance(entry[0], list):
            return [str(item).strip() for item in entry[0] if str(item).strip()]
        return None

    def list_loras(self, settings: GenSettings | None = None) -> list[str]:
        """Return installed LoRA names, or an empty list when unsure."""
        return self._lora_list(settings) or []

    @staticmethod
    def _installed_lora(requested: str, available: list[str]) -> str | None:
        """Match an installed LoRA exactly, then case-insensitively."""
        if requested in available:
            return requested
        lowered = requested.lower()
        for name in available:
            if name.lower() == lowered:
                return name
        return None

    @staticmethod
    def _next_node_id(graph: dict[str, Any]) -> str:
        numbers = [int(str(key)) for key in graph if str(key).isdigit()]
        candidate = max(numbers, default=0) + 1
        while str(candidate) in graph:
            candidate += 1
        return str(candidate)

    def apply_lora(self, graph: dict[str, Any], request: GenRequest,
                   settings: GenSettings | None = None) -> str | None:
        """Wire the requested LoRA into an API graph and return its name.

        An existing ``LoraLoader`` is updated in place. Otherwise one is
        inserted after the checkpoint loader, and the model and clip links
        that pointed at the checkpoint are moved to the new node.
        """
        requested = str(getattr(request, "lora", "") or "").strip()
        if not requested:
            return None
        strength = _clamp_float(getattr(request, "lora_strength", 1.0), 0.0, 2.0, 1.0)
        available = self._lora_list(settings)
        chosen = requested
        if available is not None:
            match = self._installed_lora(requested, available)
            if match is None:
                shown = ", ".join(available[:12])
                if len(available) > 12:
                    shown += f", +{len(available) - 12} more"
                raise BackendError(
                    f"LoRA not installed in ComfyUI/models/loras: {requested!r}. "
                    + ("Installed: " + shown if shown else "No LoRAs are installed."))
            chosen = match
        existing = [node for node in graph.values()
                    if isinstance(node, dict) and node.get("class_type") == "LoraLoader"]
        if existing:
            for node in existing:
                inputs = node.setdefault("inputs", {})
                inputs["lora_name"] = chosen
                inputs["strength_model"] = strength
                inputs["strength_clip"] = strength
            return chosen
        loaders = [(str(node_id), node) for node_id, node in graph.items()
                   if isinstance(node, dict)
                   and node.get("class_type") == "CheckpointLoaderSimple"]
        if not loaders:
            raise BackendError(
                "The workflow has no checkpoint loader to attach the LoRA to.")
        checkpoint_id = loaders[0][0]
        lora_id = self._next_node_id(graph)
        graph[lora_id] = {
            "class_type": "LoraLoader",
            "inputs": {
                "lora_name": chosen,
                "strength_model": strength,
                "strength_clip": strength,
                "model": [checkpoint_id, 0],
                "clip": [checkpoint_id, 1],
            },
        }
        for node_id, node in graph.items():
            if node_id == lora_id or not isinstance(node, dict):
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            for key, value in list(inputs.items()):
                if not _is_link(value) or value[0] != checkpoint_id:
                    continue
                if value[1] == 0:
                    inputs[key] = [lora_id, 0]
                elif value[1] == 1:
                    inputs[key] = [lora_id, 1]
        return chosen

    def missing_nodes(self, graph: dict[str, Any],
                      settings: GenSettings | None = None) -> list[str]:
        """Return class types this ComfyUI install does not expose."""
        info = self.object_info(None, settings)
        if not info:
            return []
        used = sorted({str(node.get("class_type")) for node in graph.values()
                       if isinstance(node, dict) and node.get("class_type")})
        return [name for name in used if name not in info]

    def _resolve_checkpoint(self, graph: dict[str, Any],
                            settings: GenSettings | None = None) -> str | None:
        """Point every checkpoint loader at an installed checkpoint."""
        nodes = [node for node in graph.values()
                 if isinstance(node, dict) and node.get("class_type") == "CheckpointLoaderSimple"]
        if not nodes:
            return None
        available = self._checkpoint_list(settings)
        if available is None:
            return None
        if not available:
            raise BackendError("No checkpoints installed in ComfyUI/models/checkpoints")
        current = str((nodes[0].get("inputs") or {}).get("ckpt_name") or "").strip()
        chosen = current if current in available else available[0]
        for node in nodes:
            inputs = node.setdefault("inputs", {})
            inputs["ckpt_name"] = chosen
        return chosen

    def test_connection(self, settings: GenSettings | None = None) -> tuple[bool, str]:
        base = self._base(settings)
        try:
            status, raw = http_request(base + "/system_stats", timeout=3)
            if status == 200:
                device = ""
                try:
                    info = json.loads(raw.decode("utf-8"))
                    devices = info.get("devices") or []
                    if devices:
                        device = str(devices[0].get("name") or "")
                except (ValueError, UnicodeDecodeError, AttributeError):
                    pass
                return True, f"ComfyUI ready at {base}" + (f" ({device})" if device else "")
            status, _ = http_request(base + "/queue", timeout=3)
            if status < 500:
                return True, f"ComfyUI responding at {base} (HTTP {status})"
            return False, f"ComfyUI returned HTTP {status} at {base}"
        except BackendError as exc:
            return False, str(exc)

    def free_vram(self, settings: GenSettings | None = None) -> None:
        base = self._base(settings)
        try:
            http_request(
                base + "/free",
                json.dumps({"unload_models": True, "free_memory": True}).encode("utf-8"),
                {"Content-Type": "application/json"},
                timeout=10,
            )
        except BackendError:
            # Cleanup is best-effort; a stopped server must not fail the job.
            pass

    def _interrupt(self, settings: GenSettings | None = None) -> None:
        base = self._base(settings)
        try:
            http_request(base + "/interrupt", b"", {"Content-Type": "application/json"}, timeout=5)
        except BackendError:
            pass

    # -- workflow construction -------------------------------------------
    def load_workflow_template(self, request: GenRequest,
                               settings: GenSettings | None = None) -> tuple[dict[str, Any], str]:
        settings = settings or self.settings
        candidates: list[Path] = []
        for raw in (getattr(request, "workflow", None), getattr(settings, "workflow", None)):
            if not raw:
                continue
            if isinstance(raw, str) and raw.lstrip().startswith("{"):
                try:
                    return json.loads(raw), "inline"
                except ValueError as exc:
                    raise BackendError(f"Invalid inline workflow JSON: {exc}") from exc
            candidates.append(Path(str(raw)).expanduser())
        candidates.append(WORKFLOW_DIR / f"{request.mode}.json")
        for candidate in candidates:
            if candidate.is_file():
                try:
                    return json.loads(candidate.read_text(encoding="utf-8")), str(candidate)
                except (OSError, ValueError) as exc:
                    raise BackendError(f"Could not read workflow {candidate}: {exc}") from exc
        raise BackendError(
            f"No ComfyUI workflow found for {request.mode!r}; "
            f"expected {WORKFLOW_DIR / (request.mode + '.json')}"
        )

    def _context(self, request: GenRequest, settings: GenSettings,
                 init_image: str | None) -> dict[str, Any]:
        seed = _clamp_int(request.seed, 0, 2 ** 32 - 1, 0) if request.seed >= 0 else random_seed()
        steps = _clamp_int(request.steps, 1, 150, 20)
        fps = _clamp_int(request.fps, 1, 60, 8)
        frames = _clamp_int(request.frames, 1, 600, 24)
        width = _clamp_int(request.width, 64, 4096, 1024)
        height = _clamp_int(request.height, 64, 4096, 1024)
        duration = request.duration or (frames / fps)
        return {
            "prompt": str(request.prompt or ""),
            "negative_prompt": str(request.negative_prompt or ""),
            "seed": seed,
            "steps": steps,
            "cfg": _clamp_float(request.cfg, 0.0, 30.0, 7.0),
            "width": max(64, width // 8 * 8),
            "height": max(64, height // 8 * 8),
            "batch": _clamp_int(request.batch, 1, 16, 1),
            "model": str(request.model or settings.model or DEFAULT_MODEL),
            "init_image": init_image or "",
            "denoise": _clamp_float(request.denoise, 0.0, 1.0, 0.55),
            "frames": frames,
            "fps": fps,
            "motion": _clamp_float(request.motion_strength, 0.0, 4.0, 1.0),
            "duration": round(float(duration), 3),
            "mode": request.mode,
            "lora": str(getattr(request, "lora", "") or "").strip(),
            "lora_strength": _clamp_float(
                getattr(request, "lora_strength", 1.0), 0.0, 2.0, 1.0),
        }

    def build_workflow(self, request: GenRequest, settings: GenSettings | None = None,
                       init_image: bytes | str | None = None) -> tuple[dict[str, Any], dict[str, Any], str]:
        settings = settings or self.settings
        if request.mode not in GEN_MODES:
            raise BackendError(f"Unsupported generation mode: {request.mode!r}")
        template, source = self.load_workflow_template(request, settings)
        uploaded: str | None = None
        if request.mode in ("i2i", "i2v"):
            if isinstance(init_image, str) and init_image:
                uploaded = init_image
            elif isinstance(init_image, (bytes, bytearray)) and init_image:
                uploaded = self._upload_image(bytes(init_image), settings)
            else:
                raise BackendError("Image-to-image and image-to-video need a source image.")
        context = self._context(request, settings, uploaded)
        graph = _strip_comments(substitute(template, context))
        if not isinstance(graph, dict) or not graph:
            raise BackendError("The ComfyUI workflow is empty.")
        graph = _sanitize_graph(graph)
        if not graph:
            raise BackendError(
                "The ComfyUI workflow has no API-format nodes; "
                "each node needs class_type and inputs.")
        _normalize_graph(graph)
        return graph, context, source

    def build_graph(self, request: GenRequest, settings: GenSettings | None = None,
                    init_image: bytes | str | None = None) -> dict[str, Any]:
        """Return only the substituted ComfyUI API graph."""
        graph, _, _ = self.build_workflow(request, settings, init_image)
        return graph

    # Compatibility aliases used by tests and older callers.
    def _build_workflow(self, request: GenRequest, settings: GenSettings | None = None,
                        init_image: bytes | str | None = None):
        return self.build_workflow(request, settings, init_image)

    def upload_image(self, local_path, subfolder: str = "", overwrite: bool = True,
                     settings: GenSettings | None = None) -> str:
        """Upload one prepared image file and return ComfyUI's stored name."""
        path = Path(str(local_path)).expanduser()
        if not path.is_file():
            raise BackendError(f"Source image not found: {path}")
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise BackendError(f"Could not read the source image {path}: {exc}") from exc
        suffix = path.suffix.lower()
        if suffix not in (".png", ".jpg", ".jpeg", ".webp"):
            suffix = ".png"
        return self._upload_bytes(data, settings or self.settings,
                                  subfolder=subfolder, overwrite=overwrite,
                                  suffix=suffix)

    def _upload_image(self, data: bytes, settings: GenSettings) -> str:
        return self._upload_bytes(data, settings)

    def _upload_bytes(self, data: bytes, settings: GenSettings,
                      subfolder: str = "", overwrite: bool = True,
                      suffix: str = ".png") -> str:
        if not data:
            raise BackendError("The source image is empty.")
        base = self._base(settings)
        boundary = "----frameatelier" + uuid.uuid4().hex
        filename = f"frame-atelier-init-{uuid.uuid4().hex[:10]}{suffix}"
        content_type = mimetypes.guess_type("image" + suffix)[0] or "image/png"
        body = bytearray()
        body += f"--{boundary}\r\n".encode()
        body += (
            f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode()
        body += data
        body += b"\r\n"
        clean_subfolder = str(subfolder or "").strip().strip("/")
        if ".." in clean_subfolder:
            raise BackendError("ComfyUI upload subfolder must not contain '..'")
        if clean_subfolder:
            body += f"--{boundary}\r\n".encode()
            body += b'Content-Disposition: form-data; name="subfolder"\r\n\r\n'
            body += clean_subfolder.encode("utf-8")
            body += b"\r\n"
        body += f"--{boundary}\r\n".encode()
        body += (
            b'Content-Disposition: form-data; name="overwrite"\r\n\r\n'
            + (b"true" if overwrite else b"false") + b"\r\n"
        )
        body += f"--{boundary}--\r\n".encode()
        status, raw = http_request(
            base + "/upload/image",
            bytes(body),
            {"Content-Type": f"multipart/form-data; boundary={boundary}"},
            timeout=60,
        )
        if status != 200:
            raise BackendError(
                f"ComfyUI rejected the source image (HTTP {status}): {_short(raw)}")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise BackendError(f"ComfyUI returned an invalid upload response: {exc}") from exc
        name = payload.get("name") or payload.get("filename") or filename
        subfolder = payload.get("subfolder") or ""
        return f"{subfolder}/{name}" if subfolder else str(name)

    # -- live progress ----------------------------------------------------
    def _start_websocket(self, settings: GenSettings, client_id: str,
                         state: dict[str, Any], stop: threading.Event,
                         outdir: Path, job_id: str) -> threading.Thread | None:
        if (settings.extra or {}).get("disable_websocket"):
            return None
        try:
            import websocket  # type: ignore
        except Exception:
            return None
        url = f"ws://{settings.host or self.host}:{settings.port or self.port}/ws?clientId={client_id}"

        def run() -> None:
            try:
                ws = websocket.create_connection(url, timeout=5)
            except Exception:
                return
            try:
                ws.settimeout(1.0)
                while not stop.is_set():
                    try:
                        message = ws.recv()
                    except Exception:
                        if stop.is_set():
                            break
                        continue
                    if not message:
                        continue
                    if isinstance(message, bytes):
                        preview = self._save_preview(message, outdir, job_id)
                        if preview:
                            state["preview"] = preview
                        continue
                    try:
                        payload = json.loads(message)
                    except ValueError:
                        continue
                    kind = payload.get("type")
                    data = payload.get("data") or {}
                    if kind == "progress":
                        state["step"] = _clamp_int(data.get("value"), 0, 1_000_000, 0)
                        state["total"] = _clamp_int(data.get("max"), 0, 1_000_000, 0)
                        state["message"] = f"Step {state['step']} of {state['total']}"
                    elif kind == "execution_start":
                        state["message"] = "Workflow started"
                    elif kind == "executing":
                        node = data.get("node")
                        if node is None:
                            state["done"] = True
                        else:
                            state.setdefault("message", f"Executing node {node}")
                    elif kind == "execution_error":
                        state["error"] = str(data.get("exception_message") or "ComfyUI execution error")
                    elif kind == "executed":
                        state["message"] = "Rendering output"
            finally:
                try:
                    ws.close()
                except Exception as exc:
                    log.debug("ComfyUI websocket close failed: %s", exc)

        thread = threading.Thread(target=run, daemon=True, name=f"comfy-ws-{client_id[:8]}")
        thread.start()
        return thread

    @staticmethod
    def _save_preview(message: bytes, outdir: Path, job_id: str) -> str | None:
        # ComfyUI binary preview frame: 4 byte event type, 4 byte format, image.
        if len(message) < 9 or len(message) > MAX_PREVIEW_BYTES:
            return None
        kind = int.from_bytes(message[0:4], "big")
        if kind != 1:  # 1 = preview image
            return None
        fmt = int.from_bytes(message[4:8], "big")
        ext = ".jpg" if fmt == 1 else ".png"
        path = outdir / f"preview_{job_id[:10]}{ext}"
        fd, temp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".part", dir=outdir)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(message[8:])
            os.replace(temp, path)
        except OSError as exc:
            log.debug("Could not write the ComfyUI preview: %s", exc)
            return None
        finally:
            try:
                os.unlink(temp)
            except OSError:
                pass
        return str(path)

    # -- execution --------------------------------------------------------
    @staticmethod
    def _is_complete(entry: dict[str, Any]) -> bool:
        status = entry.get("status") or {}
        if status.get("completed") is True:
            return True
        if status.get("status_str") in ("success", "error"):
            return True
        return bool(entry.get("outputs"))

    def _collect_outputs(self, base: str, entry: dict[str, Any], outdir: Path,
                         mode: str, job_id: str) -> list[str]:
        items: list[dict[str, Any]] = []
        for node in (entry.get("outputs") or {}).values():
            if not isinstance(node, dict):
                continue
            for key in ("images", "gifs", "videos", "video", "files"):
                value = node.get(key)
                if isinstance(value, dict):
                    value = [value]
                if not isinstance(value, list):
                    continue
                for item in value:
                    if isinstance(item, str):
                        item = {"filename": item}
                    if isinstance(item, dict) and item.get("filename"):
                        items.append(item)
        paths: list[str] = []
        for index, item in enumerate(items):
            filename = str(item["filename"])
            query = urllib.parse.urlencode({
                "filename": filename,
                "subfolder": item.get("subfolder") or "",
                "type": item.get("type") or "output",
            })
            ext = Path(filename).suffix or (".mp4" if mode in ("t2v", "i2v") else ".png")
            dest = output_filename(outdir, mode, job_id, ext,
                                   index=index if len(items) > 1 else None)
            download_url(f"{base}/view?{query}", dest)
            paths.append(str(dest))
        return paths

    @staticmethod
    def describe_prompt_error(raw: bytes) -> str:
        """Turn a rejected ``/prompt`` body into exact node and field details."""
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return _short(raw)
        if not isinstance(payload, dict):
            return _short(raw)
        lines: list[str] = []
        error = payload.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "").strip()
            details = str(error.get("details") or "").strip()
            if message:
                lines.append(message)
            if details:
                lines.append(details)
        elif error:
            lines.append(str(error))
        node_errors = payload.get("node_errors")
        if isinstance(node_errors, dict):
            for node_id, entry in node_errors.items():
                entry = entry if isinstance(entry, dict) else {}
                class_type = str(entry.get("class_type") or "node")
                for item in entry.get("errors") or []:
                    if not isinstance(item, dict):
                        continue
                    extra = item.get("extra_info") or {}
                    field_name = extra.get("input_name") or item.get("parameter") or ""
                    detail = str(item.get("message") or item.get("type") or "invalid input").strip()
                    text = f"Node {node_id} ({class_type})"
                    if field_name:
                        text += f" field '{field_name}'"
                    text += f": {detail}"
                    if extra.get("received_value") is not None:
                        text += f" (received {extra['received_value']!r})"
                    more = str(item.get("details") or "").strip()
                    if more:
                        text += f" — {more}"
                    lines.append(text)
        return "\n".join(line for line in lines if line) or _short(raw)

    def generate(self, request: GenRequest, settings: GenSettings | None = None,
                 progress=None, cancel=None) -> GenResult:
        settings = settings or self.settings
        if request.mode not in GEN_MODES:
            raise BackendError(f"Unsupported generation mode: {request.mode!r}")
        check_cancel(cancel)
        base = self._base(settings)
        graph, context, source = self.build_workflow(request, settings, request.init_image)
        checkpoint = self._resolve_checkpoint(graph, settings)
        if checkpoint:
            context["model"] = checkpoint
        lora = self.apply_lora(graph, request, settings)
        if lora:
            context["lora"] = lora
        builtin = WORKFLOW_DIR / f"{request.mode}.json"
        custom = source == "inline" or Path(source).resolve() != builtin.resolve()
        if request.mode in ("t2v", "i2v") or custom:
            missing = self.missing_nodes(graph, settings)
            if missing:
                raise BackendError(
                    "ComfyUI cannot run this workflow. These nodes are not installed: "
                    + ", ".join(missing)
                    + ". Install the matching custom node pack and restart ComfyUI.")
        total = context["steps"] if request.mode in ("t2i", "i2i") else context["frames"]
        emit(progress, progress=0.02, step=0, total_steps=total,
             message=f"Submitting {request.mode} workflow")
        client_id = uuid.uuid4().hex
        payload = json.dumps({"prompt": graph, "client_id": client_id}).encode("utf-8")
        status, raw = http_request(base + "/prompt", payload,
                                   {"Content-Type": "application/json"}, timeout=30)
        check_cancel(cancel)
        if status != 200:
            raise BackendError(
                f"ComfyUI rejected the workflow (HTTP {status}): "
                f"{self.describe_prompt_error(raw)}")
        try:
            submitted = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise BackendError(f"ComfyUI returned invalid prompt JSON: {exc}") from exc
        if submitted.get("node_errors"):
            raise BackendError(
                "ComfyUI workflow error: " + self.describe_prompt_error(raw))
        prompt_id = submitted.get("prompt_id")
        if not prompt_id:
            raise BackendError("ComfyUI did not return a prompt ID.")

        outdir = resolve_output_dir((settings.extra or {}).get("output_dir"))
        job_id = str((settings.extra or {}).get("job_id") or uuid.uuid4().hex)
        state: dict[str, Any] = {"step": 0, "total": total, "preview": None, "message": ""}
        stop = threading.Event()
        ws = self._start_websocket(settings, client_id, state, stop, outdir, job_id)
        entry: dict[str, Any] | None = None
        deadline = time.monotonic() + 600
        try:
            while time.monotonic() < deadline:
                try:
                    check_cancel(cancel)
                except BackendError:
                    self._interrupt(settings)
                    raise
                if state.get("error"):
                    break
                status, raw = http_request(
                    base + f"/history/{urllib.parse.quote(str(prompt_id))}", timeout=10)
                if status == 200:
                    try:
                        history = json.loads(raw.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        history = {}
                    entry = history.get(str(prompt_id)) if isinstance(history, dict) else None
                    if isinstance(entry, dict) and self._is_complete(entry):
                        break
                emit(
                    progress,
                    progress=min(0.95, 0.05 + (state["step"] / max(1, state["total"])) * 0.9),
                    step=state["step"],
                    total_steps=state["total"] or total,
                    message=state.get("message") or "Rendering",
                    preview=state.get("preview"),
                )
                time.sleep(0.25)
            else:
                raise BackendError("ComfyUI did not finish the workflow within 10 minutes.")
        finally:
            stop.set()
            if ws is not None:
                ws.join(timeout=0.5)

        if state.get("error"):
            raise BackendError(str(state["error"]))
        if not isinstance(entry, dict):
            raise BackendError("ComfyUI finished without returning history.")
        status_info = entry.get("status") or {}
        if status_info.get("status_str") == "error":
            messages = status_info.get("messages") or []
            raise BackendError(f"ComfyUI execution failed: {str(messages)[:400]}")
        paths = self._collect_outputs(base, entry, outdir, request.mode, job_id)
        if not paths:
            raise BackendError("ComfyUI finished without an output file.")
        emit(progress, progress=1.0, step=total, total_steps=total,
             message="Generation complete", preview=state.get("preview"))
        metadata = {
            "engine": "comfyui",
            "model": context["model"],
            "prompt": context["prompt"],
            "negative_prompt": context["negative_prompt"],
            "seed": context["seed"],
            "steps": context["steps"],
            "cfg": context["cfg"],
            "width": context["width"],
            "height": context["height"],
            "frames": context["frames"] if request.mode in ("t2v", "i2v") else None,
            "fps": context["fps"] if request.mode in ("t2v", "i2v") else None,
            "duration": context["duration"] if request.mode in ("t2v", "i2v") else None,
            "workflow": source,
            "lora": context["lora"] or None,
            "lora_strength": context["lora_strength"] if context["lora"] else None,
            "created": time.time(),
        }
        return GenResult(paths=paths, metadata=metadata, seed=int(context["seed"]))
