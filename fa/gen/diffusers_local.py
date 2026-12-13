"""Optional local diffusers backend. Every ML import is lazy."""

from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path

from fa.contracts import GenRequest, GenResult, GenSettings

from .base import BackendError, CancelledError, GenerationBackend, emit, random_seed

log = logging.getLogger(__name__)


def _validate_model(model: str) -> str:
    """Accept a Hugging Face repo id or local model directory only."""
    text = str(model or "").strip()
    if not text:
        raise BackendError("No diffusers model selected.")
    if text.startswith(("http://", "https://", "file://")):
        raise BackendError("diffusers needs a model id or local folder, not a URL")
    candidate = Path(text).expanduser()
    if candidate.is_absolute():
        if not candidate.is_dir():
            raise BackendError(f"diffusers model folder not found: {candidate}")
        return str(candidate)
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts) or len(parts) > 2:
        raise BackendError(f"Invalid diffusers model id: {text!r}")
    return text


class DiffusersBackend(GenerationBackend):
    name = "diffusers (local)"

    def __init__(self, settings: GenSettings | None = None, output_dir=None):
        super().__init__(settings)
        self.settings = settings or GenSettings()
        self.output_dir = Path(output_dir or (self.settings.extra or {}).get("output_dir")
                               or Path.cwd() / "generated")

    def available(self) -> bool:
        try:
            import diffusers  # noqa: F401
            import torch  # noqa: F401
        except ImportError:
            return False
        return True

    def test_connection(self) -> tuple[bool, str]:
        try:
            import diffusers  # noqa: F401
            import torch  # noqa: F401
        except Exception as exc:
            return False, f"diffusers/torch are not installed: {exc}"
        return True, "diffusers is installed"

    def generate(self, request: GenRequest, settings: GenSettings,
                 progress, cancel) -> GenResult:
        if request.mode in ("t2v", "i2v"):
            raise BackendError(
                "The local diffusers backend supports image generation only. "
                "Use ComfyUI for text-to-video and image-to-video.")
        try:
            import torch
            from diffusers import AutoPipelineForImage2Image, AutoPipelineForText2Image
        except Exception as exc:
            raise BackendError(
                "diffusers is not installed. Install torch and diffusers, or use ComfyUI.") from exc
        self._check_cancel(cancel)
        model = _validate_model(
            request.model or settings.model or "runwayml/stable-diffusion-v1-5")
        width = max(64, min(2048, int(request.width) // 8 * 8))
        height = max(64, min(2048, int(request.height) // 8 * 8))
        seed = int(request.seed) if request.seed >= 0 else random_seed()
        device = "cuda" if torch.cuda.is_available() else "cpu"
        dtype = torch.float16 if device == "cuda" else torch.float32
        emit(progress, status="running", progress=0.05, message=f"Loading {model}")
        try:
            if request.mode == "i2i" and not request.init_image:
                raise BackendError("Image-to-image needs a source image.")
            if request.mode == "i2i" and request.init_image:
                from io import BytesIO
                from PIL import Image
                pipeline = AutoPipelineForImage2Image.from_pretrained(model, torch_dtype=dtype)
                image = Image.open(BytesIO(request.init_image)).convert("RGB")
                image = image.resize((width, height))
                generator = torch.Generator(device=device).manual_seed(seed)
                emit(progress, status="running", progress=0.25, message="Denoising")
                result = pipeline(prompt=request.prompt, negative_prompt=request.negative_prompt,
                                  image=image, strength=request.denoise, num_inference_steps=request.steps,
                                  guidance_scale=request.cfg, generator=generator)
                self._check_cancel(cancel)
            else:
                pipeline = AutoPipelineForText2Image.from_pretrained(model, torch_dtype=dtype)
                generator = torch.Generator(device=device).manual_seed(seed)
                emit(progress, status="running", progress=0.25, message="Denoising")
                result = pipeline(prompt=request.prompt, negative_prompt=request.negative_prompt,
                                  width=width, height=height,
                                  num_inference_steps=max(1, int(request.steps)),
                                  guidance_scale=float(request.cfg),
                                  num_images_per_prompt=max(1, int(request.batch)),
                                  generator=generator)
                self._check_cancel(cancel)
        except CancelledError:
            raise
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError(f"diffusers generation failed: {exc}") from exc
        finally:
            self.free_vram()
        if not getattr(result, "images", None):
            raise BackendError("diffusers returned no image.")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        stamp = int(time.time())
        short = uuid.uuid4().hex[:6]
        paths: list[Path] = []
        for index, image in enumerate(result.images):
            target = self.output_dir / f"gen_{request.mode}_{stamp}_{short}_{index + 1}.png"
            image.save(target)
            paths.append(target)
        metadata = {
            "engine": "diffusers", "model": model, "prompt": request.prompt,
            "negative_prompt": request.negative_prompt, "seed": seed,
            "steps": request.steps, "cfg": request.cfg,
            "width": width, "height": height,
        }
        return GenResult(paths=[str(path) for path in paths], metadata=metadata, seed=seed)

    def free_vram(self, settings: GenSettings | None = None) -> None:
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except (ImportError, RuntimeError, OSError) as exc:
            log.debug("diffusers VRAM cleanup failed: %s", exc)


# Compatibility alias for the dispatcher in base.make_backend.
DiffusersLocalBackend = DiffusersBackend
