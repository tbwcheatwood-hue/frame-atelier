"""Local ComfyUI backend: HTTP workflow execution with optional live previews.

The adapter speaks ComfyUI's API-format workflow protocol.  It never imports a
machine-learning package: HTTP uses :mod:`urllib` and the live WebSocket feed
uses the optional ``websocket-client`` package when it is installed, with a
plain ``/history`` poll as the fallback.
"""

from __future__ import annotations

import json
import re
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
        try:
            port = int(settings.port or self.port or 8188)
        except (TypeError, ValueError):
            port = 8188
        return f"http://{host}:{port}"

    def available(self) -> bool:
        return True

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

    def _upload_image(self, data: bytes, settings: GenSettings) -> str:
        if not data:
            raise BackendError("The source image is empty.")
        base = self._base(settings)
        boundary = "----frameatelier" + uuid.uuid4().hex
        filename = f"frame-atelier-init-{uuid.uuid4().hex[:10]}.png"
        body = bytearray()
        body += f"--{boundary}\r\n".encode()
        body += (
            f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'
            "Content-Type: image/png\r\n\r\n"
        ).encode()
        body += data
        body += b"\r\n"
        body += f"--{boundary}\r\n".encode()
        body += b'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
        body += f"--{boundary}--\r\n".encode()
        status, raw = http_request(
            base + "/upload/image",
            bytes(body),
            {"Content-Type": f"multipart/form-data; boundary={boundary}"},
            timeout=60,
        )
        if status != 200:
            raise BackendError(f"ComfyUI rejected the source image (HTTP {status}): {_short(raw)}")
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
                except Exception:
                    pass

        thread = threading.Thread(target=run, daemon=True, name=f"comfy-ws-{client_id[:8]}")
        thread.start()
        return thread

    @staticmethod
    def _save_preview(message: bytes, outdir: Path, job_id: str) -> str | None:
        # ComfyUI binary preview frame: 4 byte event type, 4 byte format, image.
        if len(message) < 9:
            return None
        kind = int.from_bytes(message[0:4], "big")
        if kind != 1:  # 1 = preview image
            return None
        fmt = int.from_bytes(message[4:8], "big")
        ext = ".jpg" if fmt == 1 else ".png"
        path = outdir / f"preview_{job_id[:10]}{ext}"
        try:
            path.write_bytes(message[8:])
        except OSError:
            return None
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

    def generate(self, request: GenRequest, settings: GenSettings | None = None,
                 progress=None, cancel=None) -> GenResult:
        settings = settings or self.settings
        if request.mode not in GEN_MODES:
            raise BackendError(f"Unsupported generation mode: {request.mode!r}")
        check_cancel(cancel)
        base = self._base(settings)
        graph, context, source = self.build_workflow(request, settings, request.init_image)
        total = context["steps"] if request.mode in ("t2i", "i2i") else context["frames"]
        emit(progress, progress=0.02, step=0, total_steps=total,
             message=f"Submitting {request.mode} workflow")
        client_id = uuid.uuid4().hex
        payload = json.dumps({"prompt": graph, "client_id": client_id}).encode("utf-8")
        status, raw = http_request(base + "/prompt", payload,
                                   {"Content-Type": "application/json"}, timeout=30)
        if status != 200:
            raise BackendError(f"ComfyUI rejected the workflow (HTTP {status}): {_short(raw)}")
        try:
            submitted = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise BackendError(f"ComfyUI returned invalid prompt JSON: {exc}") from exc
        if submitted.get("node_errors"):
            raise BackendError(f"ComfyUI workflow error: {json.dumps(submitted['node_errors'])[:400]}")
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
            "created": time.time(),
        }
        return GenResult(paths=paths, metadata=metadata, seed=int(context["seed"]))
