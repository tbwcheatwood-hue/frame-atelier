"""Local LM Studio client (OpenAI-compatible + native management endpoints)."""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Iterable

from fa.contracts import LLMConfig, LLMResponse

log = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_STREAM_BYTES = 8 * 1024 * 1024


class LLMError(RuntimeError):
    """LM Studio is offline, rejected the request or returned bad data."""


class LLMCancelled(LLMError):
    """The user cancelled a text generation request."""


def _headers(token: str = "") -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    clean = str(token or "").replace("\r", "").replace("\n", "").strip()
    if clean:
        headers["Authorization"] = f"Bearer {clean}"
    return headers


def _parse(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeDecodeError):
        return None


def validate_url(url: str) -> str:
    text = str(url or "").strip()
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise LLMError(f"LM Studio needs an http:// or https:// URL, got: {text[:120]}")
    return text


def http_json(url: str, payload: bytes | None = None,
              headers: dict[str, str] | None = None, timeout: float = 15,
              method: str | None = None) -> tuple[int, Any, bytes]:
    request = urllib.request.Request(
        validate_url(url), data=payload, headers=headers or {},
        method=method or ("POST" if payload is not None else "GET"))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(response.status)
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raw = exc.read(MAX_RESPONSE_BYTES + 1)
        return int(exc.code), _parse(raw), raw
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        raise LLMError(f"Cannot reach LM Studio: {reason}") from exc
    if len(raw) > MAX_RESPONSE_BYTES:
        raise LLMError("LM Studio returned an oversized response")
    return status, _parse(raw), raw


def http_stream(url: str, payload: bytes | None = None,
                headers: dict[str, str] | None = None,
                timeout: float = 120) -> Iterable[bytes]:
    """Yield raw SSE lines and always close the response."""
    hdrs = dict(headers or {})
    hdrs.setdefault("Accept", "text/event-stream")
    request = urllib.request.Request(validate_url(url), data=payload, headers=hdrs,
                                     method="POST" if payload is not None else "GET")
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        raise LLMError(f"LM Studio returned HTTP {exc.code}: {_short(raw)}") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        raise LLMError(f"Cannot reach LM Studio: {reason}") from exc
    try:
        for line in response:
            yield line
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        raise LLMError(f"LM Studio stream failed: {reason}") from exc
    finally:
        try:
            response.close()
        except OSError as exc:
            log.debug("LM Studio stream close failed: %s", exc)


def _short(raw: bytes, limit: int = 400) -> str:
    value = raw.decode("utf-8", errors="replace").strip()
    return value[:limit] or "no response body"


def _cancelled(cancel) -> bool:
    if cancel is None:
        return False
    return bool(cancel.is_set()) if hasattr(cancel, "is_set") else bool(cancel)


class LMStudioClient:
    def __init__(self, config: LLMConfig | dict | None = None):
        if isinstance(config, LLMConfig):
            self.config = config
        elif isinstance(config, dict):
            self.config = LLMConfig.from_dict(config)
        else:
            self.config = LLMConfig()
        self.base_url = (self.config.base_url or "http://127.0.0.1:1234").rstrip("/")

    def _headers(self) -> dict[str, str]:
        return _headers(self.config.api_token)

    def _timeout(self, override=None) -> float:
        try:
            return float(override if override is not None else self.config.timeout)
        except (TypeError, ValueError):
            return 120.0

    def _management_timeout(self) -> float:
        """Model listing and unload must never wait on a chat-sized timeout."""
        return min(self._timeout(), 10.0)

    # -- models ---------------------------------------------------------
    def _models_response(self) -> tuple[list[dict], int, bytes]:
        status, payload, raw = http_json(self.base_url + "/v1/models",
                                         headers=self._headers(),
                                         timeout=self._management_timeout())
        if status in (404, 405):
            status, payload, raw = http_json(self.base_url + "/api/v1/models",
                                             headers=self._headers(),
                                             timeout=self._management_timeout())
        if status != 200 or not isinstance(payload, dict):
            raise LLMError(f"LM Studio models endpoint returned HTTP {status}: {_short(raw)}")
        models: list[dict] = []
        for key in ("data", "models"):
            value = payload.get(key)
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        models.append(item)
                    elif isinstance(item, str):
                        models.append({"id": item})
        return models, status, raw

    def model_info(self) -> list[dict]:
        return self._models_response()[0]

    @staticmethod
    def _model_names(item: dict) -> list[str]:
        names: list[str] = []
        for key in ("key", "id", "model", "name", "path"):
            value = item.get(key)
            if isinstance(value, str) and value.strip() and value.strip() not in names:
                names.append(value.strip())
        return names

    def list_models(self) -> list[str]:
        names: list[str] = []
        for item in self.model_info():
            for value in self._model_names(item):
                if value not in names:
                    names.append(value)
        return names

    def _native_models(self) -> list[dict]:
        """Return LM Studio's native model inventory (includes loaded instances)."""
        status, payload, raw = http_json(
            self.base_url + "/api/v1/models", headers=self._headers(),
            timeout=self._management_timeout())
        if status != 200 or not isinstance(payload, dict):
            raise LLMError(
                f"LM Studio native model list returned HTTP {status}: {_short(raw)}")
        models = payload.get("models")
        if not isinstance(models, list):
            raise LLMError("LM Studio returned an invalid native model list")
        return [item for item in models if isinstance(item, dict)]

    def test_connection(self) -> tuple[bool, str]:
        try:
            names = self.list_models()
        except LLMError as exc:
            return False, str(exc)
        if names:
            return True, f"LM Studio ready at {self.base_url} ({len(names)} models)"
        return True, f"LM Studio responding at {self.base_url} (no loaded models)"

    def load_model(self, model: str, context_length: int | None = None) -> dict:
        if not model:
            raise LLMError("No LM Studio model selected")
        payload: dict[str, Any] = {"model": model}
        if context_length:
            payload["context_length"] = int(context_length)
        status, parsed, raw = http_json(
            self.base_url + "/api/v1/models/load",
            json.dumps(payload).encode("utf-8"), self._headers(),
            timeout=self._timeout())
        if status != 200:
            raise LLMError(f"LM Studio could not load {model}: HTTP {status} {_short(raw)}")
        return parsed if isinstance(parsed, dict) else {}

    def _unload_targets(self, model: str | None) -> list[str]:
        """Resolve a model key (or no model) to native loaded instance IDs."""
        wanted = str(model or "").strip()
        targets: list[str] = []
        any_loaded = False
        for item in self._native_models():
            identifiers = set(self._model_names(item))
            instance_ids = []
            instances = item.get("loaded_instances")
            if isinstance(instances, list):
                for instance in instances:
                    if not isinstance(instance, dict):
                        continue
                    ident = instance.get("id") or instance.get("instance_id")
                    if isinstance(ident, str) and ident.strip():
                        instance_ids.append(ident.strip())
            any_loaded = any_loaded or bool(instance_ids)
            if wanted and wanted not in identifiers and wanted not in instance_ids:
                continue
            for ident in instance_ids:
                if ident not in targets:
                    targets.append(ident)
        if wanted and not targets:
            # Older servers may omit loaded_instances; the model key is also the
            # usual instance ID, so try that instead of silently doing nothing.
            targets.append(wanted)
        if not wanted and not any_loaded:
            return []
        return targets

    def unload_model(self, model: str | None = None) -> dict:
        targets = self._unload_targets(model)
        if not targets:
            return {}
        result: dict[str, Any] = {}
        for instance_id in targets:
            status, parsed, raw = http_json(
                self.base_url + "/api/v1/models/unload",
                json.dumps({"instance_id": instance_id}).encode("utf-8"),
                self._headers(), timeout=self._management_timeout())
            if status not in (200, 204):
                raise LLMError(
                    f"LM Studio could not unload {instance_id}: HTTP {status} {_short(raw)}")
            if isinstance(parsed, dict):
                result = parsed
            else:
                result = {"instance_id": instance_id}
        return result

    # -- chat -----------------------------------------------------------
    def chat(self, messages: list[dict], model: str | None = None,
             temperature: float | None = None, max_tokens: int | None = None,
             stream: bool | None = None, progress=None, cancel=None) -> LLMResponse:
        chosen = (model or self.config.model or "").strip()
        if not chosen:
            raise LLMError("No LM Studio model selected")
        use_stream = self.config.streaming if stream is None else bool(stream)
        try:
            temp = float(self.config.temperature if temperature is None else temperature)
        except (TypeError, ValueError):
            temp = 0.7
        try:
            token_limit = int(self.config.max_tokens if max_tokens is None else max_tokens)
        except (TypeError, ValueError):
            token_limit = int(self.config.max_tokens or 512)
        payload: dict[str, Any] = {
            "model": chosen,
            "messages": messages,
            "temperature": max(0.0, min(2.0, temp)),
            "max_tokens": max(16, min(32768, token_limit)),
            "stream": use_stream,
        }
        body = json.dumps(payload).encode("utf-8")
        url = self.base_url + "/v1/chat/completions"
        if _cancelled(cancel):
            raise LLMCancelled("Generation canceled.")
        if not use_stream:
            status, parsed, raw = http_json(url, body, self._headers(),
                                            timeout=self._timeout())
            if _cancelled(cancel):
                raise LLMCancelled("Generation canceled.")
            if status != 200 or not isinstance(parsed, dict):
                raise LLMError(f"LM Studio chat returned HTTP {status}: {_short(raw)}")
            choices = parsed.get("choices") or []
            message = (choices[0] or {}).get("message") if choices else {}
            text = str((message or {}).get("content") or "")
            return LLMResponse(text=text, model=str(parsed.get("model") or chosen),
                               usage=dict(parsed.get("usage") or {}),
                               finish_reason=str((choices[0] or {}).get("finish_reason") or ""),
                               raw=parsed)

        stream_lines = http_stream(url, body, self._headers(), timeout=self._timeout())
        pieces: list[str] = []
        usage: dict[str, Any] = {}
        finish = ""
        model_name = chosen
        finished = False
        pending: list[str] = []
        total_bytes = 0

        def consume_event(data: str) -> None:
            nonlocal usage, finish, model_name, finished
            data = data.strip()
            if not data or data == "[DONE]":
                finished = True
                return
            try:
                parsed = json.loads(data)
            except ValueError:
                return
            if not isinstance(parsed, dict):
                return
            model_name = str(parsed.get("model") or model_name)
            if isinstance(parsed.get("usage"), dict):
                usage = dict(parsed["usage"])
            choices = parsed.get("choices") or []
            if not choices:
                return
            choice = choices[0] or {}
            delta = choice.get("delta") or {}
            chunk = str(delta.get("content") or choice.get("text") or "")
            if chunk:
                pieces.append(chunk)
                if callable(progress):
                    progress("".join(pieces), chunk)
            if choice.get("finish_reason"):
                finish = str(choice["finish_reason"])

        try:
            stop = False
            for raw_line in stream_lines:
                if _cancelled(cancel):
                    raise LLMCancelled("Generation canceled.")
                total_bytes += len(raw_line)
                if total_bytes > MAX_STREAM_BYTES:
                    raise LLMError("LM Studio stream exceeded the size limit")
                chunk = (raw_line.decode("utf-8", errors="replace")
                         if isinstance(raw_line, bytes) else str(raw_line))
                for line in re.split(r"\r\n|\r|\n", chunk):
                    if not line:
                        if pending:
                            consume_event("\n".join(pending))
                            pending.clear()
                        if finished:
                            stop = True
                            break
                        continue
                    if line.startswith(":"):
                        continue
                    if line.startswith("data:"):
                        pending.append(line[5:].lstrip())
                if stop:
                    break
            if pending and not finished:
                consume_event("\n".join(pending))
        finally:
            close = getattr(stream_lines, "close", None)
            if callable(close):
                try:
                    close()
                except (OSError, RuntimeError) as exc:
                    log.debug("LM Studio stream generator close failed: %s", exc)
        return LLMResponse(text="".join(pieces), model=model_name, usage=usage,
                           finish_reason=finish, raw={})

    def complete(self, prompt: str, system: str | None = None, **kwargs) -> LLMResponse:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        return self.chat(messages, **kwargs)

    def close(self) -> None:
        return None
