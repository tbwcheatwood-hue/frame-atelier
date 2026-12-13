"""Creative LM Studio workflows and tolerant response parsers."""

from __future__ import annotations

import re

TITLE_STYLES = ("Cinematic", "Minimal", "Cyberpunk", "Editorial", "Bold")
WORKFLOWS = ("prompt_enhancer", "title_copy", "scene_director", "repo_query")

_SYSTEM = {
    "prompt_enhancer": (
        "You are a senior prompt engineer for diffusion image and video models. "
        "Expand the user's rough idea into one vivid, production-ready positive prompt "
        "and one short negative prompt. Mention subject, composition, lighting, lens, "
        "colour and atmosphere. For video, also mention motion, camera move and pace. "
        "Reply exactly in this format:\nPOSITIVE:\n<one paragraph>\nNEGATIVE:\n<comma list>"),
    "title_copy": (
        "You are a concise copywriter for title cards, lower thirds and posters. "
        "Return one line per title with no numbering, quotes or explanation."),
    "scene_director": (
        "You are a film art director. Inspect the scene summary and suggest concrete "
        "composition, lighting, colour palette and missing foreground/background ideas. "
        "Return short bullet lines that a shot editor can act on."),
    "repo_query": (
        "You convert a natural-language scene description into targeted stock-image "
        "search queries. Return 4 to 6 short queries, one per line, no numbering."),
}


def system_prompt(workflow: str) -> str:
    return _SYSTEM.get(workflow, _SYSTEM["prompt_enhancer"])


def summarize_project(project: dict) -> str:
    layers = project.get("layers") or []
    names = []
    for layer in layers[:24]:
        if not isinstance(layer, dict):
            continue
        names.append(f"{layer.get('name', 'Layer')} ({layer.get('kind', 'image')})")
    aspect = project.get("aspect") or project.get("aspect_preset") or "16:9"
    return (
        f"Title: {project.get('title', 'Untitled')}\n"
        f"Aspect: {aspect}\n"
        f"Duration: {project.get('duration', 10)} s at {project.get('fps', 30)} fps\n"
        f"Camera drift: {project.get('camera', 0)}\n"
        f"Layers (back to front): {', '.join(names) or 'none'}"
    )


def build_messages(workflow: str, payload: dict) -> list[dict]:
    payload = payload or {}
    user = ""
    if workflow == "prompt_enhancer":
        mode = str(payload.get("mode") or "image").lower()
        prompt = str(payload.get("prompt") or "").strip()
        user = f"Target: {mode} generation.\nRough idea: {prompt}"
    elif workflow == "title_copy":
        style = str(payload.get("style") or "Cinematic")
        try:
            count = int(payload.get("count") or 3)
        except (TypeError, ValueError):
            count = 3
        count = max(1, min(8, count))
        user = (f"Style: {style}. Write {count} titles for this shot:\n"
                f"{payload.get('brief') or ''}")
    elif workflow == "scene_director":
        summary = payload.get("summary")
        if not summary and isinstance(payload.get("project"), dict):
            summary = summarize_project(payload["project"])
        user = f"Scene summary:\n{summary or 'No scene data'}"
    elif workflow == "repo_query":
        user = f"Scene concept: {payload.get('concept') or ''}"
    else:
        raise ValueError(f"Unknown LM Studio workflow: {workflow!r}")
    return [{"role": "system", "content": system_prompt(workflow)},
            {"role": "user", "content": user}]


def _clean(text: str) -> str:
    value = str(text or "").strip()
    if value.startswith("```"):
        value = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", value)
        value = re.sub(r"\s*```$", "", value)
    return value.strip()


def _lines(text: str) -> list[str]:
    values = []
    for line in _clean(text).splitlines():
        line = re.sub(r"^\s*[-*#>]+\s*", "", line)
        line = re.sub(r"^\s*\d+[.)]\s*", "", line)
        line = line.strip().strip("\"'`").strip()
        if not line or line.startswith("```"):
            continue
        if line.endswith(":") and len(line.split()) <= 4:
            continue
        values.append(line)
    return values


def parse_enhanced(text: str) -> dict:
    """Split a positive/negative reply in either order."""
    value = _clean(text)
    label = re.compile(
        r"\b(positive|negative)(?:\s*prompt)?\s*[:\-]\s*"
        r"|^\s*prompt\s*[:\-]\s*",
        re.IGNORECASE | re.MULTILINE)
    matches = list(label.finditer(value))
    positive = ""
    negative = ""
    if matches:
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(value)
            body = value[match.end():end].strip()
            name = (match.group(1) or "positive").lower()
            if name == "negative":
                negative = body
            else:
                positive = body
        if not positive and not negative:
            positive = value
    else:
        positive = re.sub(r"(?is)^\s*(?:positive|prompt)\s*[:\-]\s*", "", value).strip()
    positive = re.sub(r"\s+", " ", positive).strip()
    negative = re.sub(r"\s+", " ", negative).strip()
    return {"positive": positive, "negative": negative}


def parse_response(workflow: str, text: str) -> dict:
    value = _clean(text)
    if workflow == "prompt_enhancer":
        return parse_enhanced(value)
    if workflow == "title_copy":
        titles = _lines(value)
        if not titles and value:
            titles = [value]
        return {"titles": titles}
    if workflow == "scene_director":
        return {"text": value, "suggestions": _lines(value)}
    if workflow == "repo_query":
        queries = _lines(value)
        if len(queries) < 3 and value:
            queries = [part.strip(" .'\"") for part in re.split(r"[,;\n]+", value)
                       if part.strip(" .'\"")]
        return {"queries": [query for query in queries if query][:6]}
    raise ValueError(f"Unknown LM Studio workflow: {workflow!r}")


def enhancer_messages(idea: str, mode: str = "image") -> list[dict]:
    return build_messages("prompt_enhancer", {"prompt": idea, "mode": mode})


def title_messages(brief: str, style: str = "Cinematic", count: int = 3) -> list[dict]:
    return build_messages("title_copy", {"brief": brief, "style": style, "count": count})


def scene_messages(project: dict) -> list[dict]:
    return build_messages("scene_director", {"project": project})


def repo_query_messages(concept: str) -> list[dict]:
    return build_messages("repo_query", {"concept": concept})
