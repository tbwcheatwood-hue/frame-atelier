"""Credits and licence report for imported assets. No Qt imports.

The Asset Hub stores ``source``, ``source_url``, ``license``, ``author`` and
``attribution`` on each imported layer. This module turns those fields into a
Markdown or CSV credit sheet so a published shot can name its sources.
"""

from __future__ import annotations

import csv
import io
import os
from pathlib import Path
import tempfile

FIELDS = ("name", "title", "author", "license", "source",
          "attribution", "page_url", "local_path")
CSV_HEADER = ("Asset", "Title", "Author", "Licence", "Source",
              "Attribution", "Page URL", "Local path")


def _text(value) -> str:
    return str(value or "").strip()


def collect_credits(project) -> list[dict]:
    """Return one credit record per imported asset, newest layer order kept."""
    records: list[dict] = []
    seen: set[tuple] = set()
    for layer in project.get("layers", ()):
        source = _text(layer.get("source"))
        if not source:
            continue
        title = _text(layer.get("title")) or _text(layer.get("name"))
        page_url = _text(layer.get("source_url"))
        author = _text(layer.get("author"))
        if page_url:
            key = ("url", page_url.casefold())
        else:
            key = ("text", title.casefold(), author.casefold())
        if key in seen:
            continue
        seen.add(key)
        records.append({
            "name": _text(layer.get("name")),
            "title": title,
            "author": author,
            "license": _text(layer.get("license")),
            "source": source,
            "attribution": _text(layer.get("attribution")),
            "page_url": page_url,
            "local_path": _text(layer.get("path")),
        })
    return records


def _cell(value) -> str:
    """Make one Markdown table cell safe for pipes and line breaks."""
    return " ".join(_text(value).replace("|", "\\|").split())


def credits_markdown(project) -> str:
    records = collect_credits(project)
    heading = f"# Credits — {_text(project.get('title')) or 'Untitled shot'}\n"
    if not records:
        return heading + "\nNo imported assets with source credits.\n"
    lines = [
        heading,
        "| Asset | Title | Author | Licence | Source | Page |\n",
        "| :--- | :--- | :--- | :--- | :--- | :--- |\n",
    ]
    for record in records:
        lines.append(
            f"| {_cell(record['name'])} "
            f"| {_cell(record['title'])} "
            f"| {_cell(record['author'])} "
            f"| {_cell(record['license'])} "
            f"| {_cell(record['source'])} "
            f"| {_cell(record['page_url'])} |\n")
    return "".join(lines)


def credits_csv(project) -> str:
    records = collect_credits(project)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_HEADER)
    for record in records:
        writer.writerow([record["name"], record["title"], record["author"],
                         record["license"], record["source"],
                         record["attribution"], record["page_url"],
                         record["local_path"]])
    return buffer.getvalue()


def credits_text(project, fmt: str = "md") -> str:
    """Return the report for ``md`` or ``csv``; other formats raise."""
    key = str(fmt or "").lower().lstrip(".")
    if key in ("md", "markdown"):
        return credits_markdown(project)
    if key == "csv":
        return credits_csv(project)
    raise ValueError(f"Unsupported credits format: {fmt!r}")


def write_credits(project, path):
    """Write a credit sheet atomically and return the destination path."""
    target = Path(path).expanduser()
    fmt = "csv" if target.suffix.lower() == ".csv" else "md"
    text = credits_text(project, fmt)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp",
                                dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, target)
    finally:
        try:
            os.unlink(temp)
        except FileNotFoundError:
            pass
    return target
