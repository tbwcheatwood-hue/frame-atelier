"""Optional local diffusers backend. Every ML import is lazy."""

from __future__ import annotations

import time
import uuid
from pathlib import Path

from fa.contracts import GenRequest, GenResult, GenSettings

from .base import BackendError, CancelledError, GenerationBackend, emit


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
        except Exception:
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
        model = request.model or settings.model or "runwayml/stable-diffusion-v1-5"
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
                image = image.resize((request.width, request.height))
                generator = torch.Generator(device=device).manual_seed(
                    request.seed if request.seed >= 0 else torch.seed())
                emit(progress, status="running", progress=0.25, message="Denoising")
                result = pipeline(prompt=request.prompt, negative_prompt=request.negative_prompt,
                                  image=image, strength=request.denoise, num_inference_steps=request.steps,
                                  guidance_scale=request.cfg, generator=generator)
            else:
                pipeline = AutoPipelineForText2Image.from_pretrained(model, torch_dtype=dtype)
                generator = torch.Generator(device=device).manual_seed(
                    request.seed if request.seed >= 0 else torch.seed())
                emit(progress, status="running", progress=0.25, message="Denoising")
                result = pipeline(prompt=request.prompt, negative_prompt=request.negative_prompt,
                                  width=request.width, height=request.height,
                                  num_inference_steps=request.steps, guidance_scale=request.cfg,
                                  num_images_per_prompt=max(1, request.batch), generator=generator)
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
            "negative_prompt": request.negative_prompt, "seed": request.seed,
            "steps": request.steps, "cfg": request.cfg,
            "width": request.width, "height": request.height,
        }
        return GenResult(paths=[str(path) for path in paths], metadata=metadata, seed=request.seed)

    def free_vram(self, settings: GenSettings | None = None) -> None:
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass


# Compatibility alias for the dispatcher in base.make_backend.
DiffusersLocalBackend = DiffusersBackend
