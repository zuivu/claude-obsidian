"""Per-page PDF text extraction router.

Every extraction tool is optional and detected at runtime; nothing is ever
installed. Pages are probed through the text layer and image list, classified
as simple, complex, or scanned, then routed: simple pages to the text layer,
complex and scanned pages to Docling page-range runs, then to a local Ollama
vision model, then to a consent-gated host-model read that this module only
plans. Pages nothing could read become ``ocr-needed`` stubs.
"""

from __future__ import annotations

import base64
import functools
import importlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping

SCHEMA = "claude-obsidian.pdf-extraction.v1"
ENGINES = ("auto", "pdftotext", "docling", "ollama", "ai")
VISION_MODEL_ENV = "CLAUDE_OBSIDIAN_PDF_VISION_MODEL"
ALLOW_DOWNLOAD_ENV = "CLAUDE_OBSIDIAN_ALLOW_MODEL_DOWNLOAD"
OLLAMA_URL = "http://127.0.0.1:11434"
SCANNED_MAX_CHARS = 50
MERGE_GAP = 2
TOOL_TIMEOUT = 300.0
DOCLING_TIMEOUT = 3600.0
VISION_TIMEOUT = 900.0
MAX_OLLAMA_RESPONSE = 8 * 1024 * 1024
MAX_OUTPUT = 64 * 1024 * 1024
VISION_PROMPT = (
    "Transcribe every piece of text on this PDF page as Markdown, in reading "
    "order. Reproduce tables as Markdown tables and describe each figure in one "
    "sentence. Output only the transcription."
)

HINTS = {
    "poppler": "install poppler for pdftotext/pdfimages/pdftoppm "
    "(macOS: brew install poppler; Debian/Ubuntu: apt install poppler-utils)",
    "pypdf": "or install pypdf for a text-only fallback (python3 -m pip install pypdf)",
    "docling": "install Docling for tables, figures, and OCR "
    "(pipx install docling or uv tool install docling)",
    "docling-models": "Docling models are not cached, so Docling was skipped rather than "
    "downloading them from Hugging Face; prefetch with `docling-tools models download` "
    f"or pass --allow-model-download ({ALLOW_DOWNLOAD_ENV}=1)",
    "ollama": "run Ollama locally with a vision model and set "
    f"{VISION_MODEL_ENV} (or pass --ollama-model)",
}

TextTool = str  # "pdftotext" or "pypdf"
Vision = Callable[[bytes], str]
Docling = Callable[[int | None, int | None], str]  # (first, last) -> Markdown


class PdfExtractError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class ToolFailure(RuntimeError):
    pass


@dataclass(frozen=True)
class PageProbe:
    page: int
    chars: int
    images: int | None  # None when pdfimages is unavailable
    tabular: bool
    columns: bool


_CELL_GAP = re.compile(r"\S\s{2,}\S")
_COLUMN_GAP = re.compile(r"\S{3}.*?\S\s{4,}\S.*\S{3}")


def probe_page(page: int, layout_text: str, images: int | None) -> PageProbe:
    lines = [line for line in layout_text.splitlines() if line.strip()]
    table_rows = sum(
        1 for line in lines if len(_CELL_GAP.findall(line.strip())) >= 2
    )
    column_rows = sum(
        1 for line in lines if len(line.strip()) >= 40 and _COLUMN_GAP.search(line)
    )
    return PageProbe(
        page=page,
        chars=sum(1 for char in layout_text if not char.isspace()),
        images=images,
        tabular=table_rows >= 3,
        columns=column_rows >= 5 and column_rows * 2 >= len(lines),
    )


def classify(probe: PageProbe) -> str:
    if probe.chars < SCANNED_MAX_CHARS:
        # A text-free page with no known images is blank, not scanned; without
        # pdfimages the caller records image-info-unavailable instead of
        # asking for a host-model read of every blank page.
        blank = probe.images == 0 or (probe.images is None and probe.chars == 0)
        return "simple" if blank else "scanned"
    if probe.images or probe.tabular or probe.columns:
        return "complex"
    return "simple"


def route(
    probes: Iterable[PageProbe],
    *,
    text_tool: TextTool,
    docling: bool,
    vision: bool,
) -> dict[int, str]:
    """Assign one tool per page. Pure: availability is passed in."""

    ordered = sorted(probes, key=lambda item: item.page)
    classes = {probe.page: classify(probe) for probe in ordered}
    assignment: dict[int, str] = {}
    for probe in ordered:
        kind = classes[probe.page]
        if kind == "simple":
            assignment[probe.page] = text_tool
        elif docling:
            assignment[probe.page] = "docling"
        elif kind == "scanned":
            assignment[probe.page] = "ollama" if vision else "host-read"
        elif vision and probe.images:
            assignment[probe.page] = "ollama"
        else:
            assignment[probe.page] = text_tool
    if docling:
        _merge_docling_gaps(assignment, classes)
    return assignment


def _merge_docling_gaps(assignment: dict[int, str], classes: Mapping[int, str]) -> None:
    """Fold short runs of simple pages between Docling runs into one run.

    Each Docling run reloads its models, so a gap of at most MERGE_GAP simple
    pages is cheaper to convert than to split around.
    """

    pages = sorted(page for page, tool in assignment.items() if tool == "docling")
    for left, right in zip(pages, pages[1:]):
        gap = range(left + 1, right)
        if 0 < len(gap) <= MERGE_GAP and all(classes[p] == "simple" for p in gap):
            for page in gap:
                assignment[page] = "docling"


def runs(pages: Iterable[int]) -> list[tuple[int, int]]:
    """Group sorted page numbers into inclusive contiguous ranges."""

    result: list[tuple[int, int]] = []
    for page in sorted(pages):
        if result and result[-1][1] == page - 1:
            result[-1] = (result[-1][0], page)
        else:
            result.append((page, page))
    return result


def _run(
    argv: list[str],
    timeout: float = TOOL_TIMEOUT,
    limit: int = MAX_OUTPUT,
    env: Mapping[str, str] | None = None,
) -> bytes:
    """Run a tool with stderr discarded and stdout capped at ``limit`` bytes."""

    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
    except OSError as exc:
        raise ToolFailure(f"{argv[0]} could not start") from exc
    timer = threading.Timer(timeout, process.kill)
    timer.start()
    try:
        output = process.stdout.read(limit + 1)  # type: ignore[union-attr]
        if len(output) > limit:
            process.kill()
        returncode = process.wait()
    finally:
        timer.cancel()
        process.stdout.close()  # type: ignore[union-attr]
    if len(output) > limit:
        raise ToolFailure(f"{argv[0]} output exceeds {limit} bytes")
    if returncode != 0:
        raise ToolFailure(f"{argv[0]} exited {returncode}")
    return output


def _pdftotext_pages(path: Path, limit: int) -> list[str]:
    output = _run(
        ["pdftotext", "-enc", "UTF-8", "-layout", str(path), "-"], limit=limit
    ).decode("utf-8", "replace")
    pages = output.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return pages


def _pypdf_pages(path: Path, limit: int) -> list[str] | None:
    try:
        pypdf = importlib.import_module("pypdf")
    except ImportError:
        return None
    try:
        pages = [page.extract_text() or "" for page in pypdf.PdfReader(str(path)).pages]
    except Exception as exc:  # pypdf raises many parser-specific types
        raise ToolFailure("pypdf could not read the PDF") from exc
    if sum(len(page.encode("utf-8")) for page in pages) > limit:
        raise ToolFailure(f"pypdf output exceeds {limit} bytes")
    return pages


def _image_counts(path: Path) -> dict[int, int]:
    counts: dict[int, int] = {}
    lines = _run(["pdfimages", "-list", str(path)]).decode("utf-8", "replace").splitlines()
    for line in lines[2:]:
        fields = line.split()
        if len(fields) >= 3 and fields[0].isdigit() and fields[2] == "image":
            counts[int(fields[0])] = counts.get(int(fields[0]), 0) + 1
    return counts


def _docling_options(allow_download: bool) -> tuple[list[str], dict[str, str] | None] | None:
    """Docling's extra argv and env, or None when running it would download models.

    Only a prefetched model directory (``docling-tools models download``) counts
    as cached; without the download opt-in Docling also runs with the Hugging
    Face hub offline.
    """

    configured = os.environ.get("DOCLING_ARTIFACTS_PATH")
    models = Path(configured) if configured else Path.home() / ".cache" / "docling" / "models"
    argv = ["--artifacts-path", str(models)] if models.is_dir() else []
    if allow_download:
        return argv, None
    if not argv:
        return None
    return argv, {**os.environ, "HF_HUB_OFFLINE": "1"}


def _docling_run(
    path: Path,
    first: int | None,
    last: int | None,
    *,
    limit: int,
    options: tuple[list[str], dict[str, str] | None],
) -> str:
    with tempfile.TemporaryDirectory(prefix="co-docling-") as tmp:
        argv = [
            "docling",
            str(path),
            "--to",
            "md",
            "--image-export-mode",
            "placeholder",
            "--output",
            tmp,
            *options[0],
        ]
        if first is not None:
            argv += ["--page-range", f"{first}-{last}"]
        _run(argv, timeout=DOCLING_TIMEOUT, env=options[1])
        produced = Path(tmp) / f"{path.stem}.md"
        if not produced.is_file():
            raise ToolFailure("docling produced no Markdown output")
        if produced.stat().st_size > limit:
            raise ToolFailure(f"docling output exceeds {limit} bytes")
        return produced.read_text(encoding="utf-8", errors="replace")


def _render_page(path: Path, page: int) -> bytes:
    with tempfile.TemporaryDirectory(prefix="co-pdfpage-") as tmp:
        stem = Path(tmp) / "page"
        _run(
            [
                "pdftoppm",
                "-f",
                str(page),
                "-l",
                str(page),
                "-r",
                "150",
                "-png",
                "-singlefile",
                str(path),
                str(stem),
            ]
        )
        return stem.with_suffix(".png").read_bytes()


def ollama_vision(model: str) -> Vision:
    """Return a loopback-only Ollama vision call that proves the model is local first."""

    from .ollama import (
        open_direct,
        prove_local_model,
        read_json_object,
        validate_model_response,
    )

    def request(endpoint: str, payload: dict | None, timeout: float) -> dict:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{OLLAMA_URL}/api/{endpoint}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="GET" if payload is None else "POST",
        )
        deadline = time.monotonic() + timeout
        try:
            with open_direct(req, timeout) as response:
                return read_json_object(
                    response,
                    req,
                    limit=MAX_OLLAMA_RESPONSE,
                    deadline=deadline,
                    label="Ollama",
                )
        except (OSError, ValueError) as exc:
            raise ToolFailure(f"local Ollama request failed: {exc}") from exc

    proof: dict = {}

    def call(png: bytes) -> str:
        if not proof:
            try:
                proof.update(
                    prove_local_model(
                        model,
                        lambda endpoint: request(endpoint, None, 10.0),
                        lambda endpoint, payload: request(endpoint, payload, 10.0),
                    )
                )
            except ValueError as exc:
                raise ToolFailure(f"Ollama model is not proven local: {exc}") from exc
        response = request(
            "generate",
            {
                "model": proof["model"],
                "prompt": VISION_PROMPT,
                "images": [base64.b64encode(png).decode("ascii")],
                "stream": False,
                "options": {"temperature": 0, "seed": 0},
            },
            VISION_TIMEOUT,
        )
        try:
            validate_model_response(response, proof)
        except ValueError as exc:
            raise ToolFailure(str(exc)) from exc
        text = response.get("response")
        if not isinstance(text, str):
            raise ToolFailure("Ollama response has no text")
        return text

    return call


@dataclass
class _Segment:
    first: int
    last: int
    tool: str
    text: str


def extract_pdf(
    path: Path,
    *,
    engine: str = "auto",
    vision: Vision | None = None,
    vision_model: str | None = None,
    max_bytes: int = MAX_OUTPUT,
    allow_model_download: bool = False,
) -> dict:
    """Extract a PDF page by page and return text, page->tool map, and plan steps.

    ``vision`` overrides the Ollama client (tests inject a fake). Otherwise a
    model from ``vision_model`` or the environment enables the local Ollama
    step. Host-model reads are never executed; they are returned as
    consent-required pending steps. Each tool's text output is capped at
    ``max_bytes``; an oversized output counts as that tool failing. Docling
    runs only with prefetched models unless ``allow_model_download`` or the
    environment opts in.
    """

    if engine not in ENGINES:
        raise PdfExtractError("PDF_ENGINE_INVALID", f"unknown PDF engine: {engine}")
    source = Path(path)
    flags: list[str] = []
    hints: list[str] = []

    has = {
        name: shutil.which(name) is not None
        for name in ("pdftotext", "pdfimages", "pdftoppm", "docling")
    }
    model = vision_model or os.environ.get(VISION_MODEL_ENV) or None
    if vision is None and model:
        vision = ollama_vision(model)
    can_vision = vision is not None and has["pdftoppm"]
    allow_download = allow_model_download or os.environ.get(ALLOW_DOWNLOAD_ENV) == "1"
    options = _docling_options(allow_download) if has["docling"] else None
    docling: Docling | None = None
    if options is not None:
        docling = functools.partial(_docling_run, source, limit=max_bytes, options=options)
    docling_hint = "docling-models" if has["docling"] else "docling"

    forced_requirements = {
        "pdftotext": ("pdftotext", "poppler"),
        "ollama": ("pdftoppm", "poppler"),
    }
    if engine in forced_requirements:
        tool, key = forced_requirements[engine]
        if not has[tool]:
            raise PdfExtractError("PDF_TOOL_MISSING", f"{tool} is not installed; {HINTS[key]}")
        if engine == "ollama" and vision is None:
            raise PdfExtractError("PDF_TOOL_MISSING", f"no vision model configured; {HINTS['ollama']}")
    if engine == "docling" and docling is None:
        raise PdfExtractError("PDF_TOOL_MISSING", f"Docling is unavailable; {HINTS[docling_hint]}")

    text_tool, text_pages = _text_layer(source, has["pdftotext"], engine, max_bytes, flags, hints)
    if text_tool is None:
        return _whole_document(engine, docling, docling_hint, flags, hints)

    images: dict[int, int] | None = None
    try:
        images = _image_counts(source) if has["pdfimages"] else None
    except ToolFailure:
        pass
    if images is None:
        flags.append("image-info-unavailable")
    probes = [
        probe_page(index, text, None if images is None else images.get(index, 0))
        for index, text in enumerate(text_pages, start=1)
    ]
    classes = {probe.page: classify(probe) for probe in probes}

    if engine == "auto":
        assignment = route(probes, text_tool=text_tool, docling=docling is not None, vision=can_vision)
        if docling is None and any(kind != "simple" for kind in classes.values()):
            _hint(hints, docling_hint)
    else:
        forced = {"pdftotext": text_tool, "docling": "docling", "ollama": "ollama", "ai": "host-read"}
        assignment = {probe.page: forced[engine] for probe in probes}

    segments: list[_Segment] = []
    for first, last in runs(page for page, tool in assignment.items() if tool == "docling"):
        try:
            whole = first == 1 and last == len(probes)
            text = docling(None if whole else first, None if whole else last)  # type: ignore[misc]
        except ToolFailure as exc:
            if engine == "docling":
                raise PdfExtractError("PDF_TOOL_FAILED", str(exc)) from exc
            flags.append(f"docling-failed: pages {_ranges(range(first, last + 1))}")
            assignment.update(
                route(probes[first - 1 : last], text_tool=text_tool, docling=False, vision=can_vision)
            )
            continue
        segments.append(_Segment(first, last, "docling", text))

    vision_failed = []
    for page in sorted(page for page, tool in assignment.items() if tool == "ollama"):
        try:
            text = vision(_render_page(source, page))  # type: ignore[misc]
        except ToolFailure as exc:
            if engine == "ollama":
                raise PdfExtractError("PDF_TOOL_FAILED", str(exc)) from exc
            vision_failed.append(page)
            assignment[page] = "host-read"
            continue
        segments.append(_Segment(page, page, "ollama", text))
    if vision_failed:
        flags.append(f"ollama-failed: pages {_ranges(vision_failed)}")

    if engine == "auto":
        degraded = [p for p, kind in classes.items() if kind == "complex" and assignment[p] == text_tool]
        if degraded:
            flags.append(f"figures-tables-may-be-missing: pages {_ranges(degraded)}")

    for page, tool in assignment.items():
        if tool == text_tool and (text_pages[page - 1].strip() or classes[page] != "scanned"):
            segments.append(_Segment(page, page, tool, text_pages[page - 1]))
        elif tool in (text_tool, "host-read"):
            assignment[page] = "host-read"
            segments.append(_Segment(page, page, "ocr-needed", ""))

    unread = sorted(page for page, tool in assignment.items() if tool == "host-read")
    if unread and not can_vision:
        _hint(hints, "ollama")
    return _result(
        engine=engine,
        page_count=len(probes),
        classes=classes,
        segments=segments,
        unread=unread,
        flags=flags,
        hints=hints,
    )


def _text_layer(
    source: Path, has_pdftotext: bool, engine: str, limit: int, flags: list[str], hints: list[str]
) -> tuple[TextTool | None, list[str]]:
    """Read the text layer with pdftotext, else pypdf; a tool failure falls through."""

    if has_pdftotext:
        try:
            return "pdftotext", _pdftotext_pages(source, limit)
        except ToolFailure as exc:
            if engine == "pdftotext":
                raise PdfExtractError("PDF_TOOL_FAILED", str(exc)) from exc
            flags.append("pdftotext-failed")
    else:
        _hint(hints, "poppler")
    try:
        pages = _pypdf_pages(source, limit)
    except ToolFailure:
        flags.append("pypdf-failed")
        return None, []
    if pages is None:
        _hint(hints, "pypdf")
        return None, []
    flags.append("pypdf-text-only")
    return "pypdf", pages


def _whole_document(
    engine: str, docling: Docling | None, docling_hint: str, flags: list[str], hints: list[str]
) -> dict:
    """No text layer tool: one Docling run over everything, or a stub."""

    if engine in ("auto", "docling") and docling is not None:
        try:
            text = docling(None, None)
        except ToolFailure as exc:
            if engine == "docling":
                raise PdfExtractError("PDF_TOOL_FAILED", str(exc)) from exc
            flags.append("docling-failed")
        else:
            return _result(engine=engine, page_count=None, classes={},
                           segments=[_Segment(0, 0, "docling", text)], unread=[],
                           flags=flags, hints=hints)
    elif engine in ("pdftotext", "ollama"):
        raise PdfExtractError("PDF_TOOL_MISSING", f"no PDF text layer tool; {HINTS['poppler']}")
    elif engine == "auto":
        _hint(hints, docling_hint)
    return _result(engine=engine, page_count=None, classes={},
                   segments=[_Segment(0, 0, "ocr-needed", "")], unread=["all"],
                   flags=flags, hints=hints)


def _hint(hints: list[str], key: str) -> None:
    if HINTS[key] not in hints:
        hints.append(HINTS[key])


def _ranges(pages: Iterable[int]) -> str:
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs(pages))


def _result(*, engine, page_count, classes, segments, unread, flags, hints) -> dict:
    segments.sort(key=lambda item: item.first)
    page_tools: dict[str, str] = {}
    for segment in segments:
        if segment.first == 0:
            page_tools["all"] = segment.tool
        for page in range(segment.first, segment.last + 1) if segment.first else ():
            page_tools[str(page)] = segment.tool
    read = [s for s in segments if s.tool != "ocr-needed"]
    status = "complete" if not unread else ("partial" if read else "ocr-needed")
    pending = []
    if unread:
        pending.append(
            {
                "step": "host-model-read",
                "pages": unread,
                "requires_explicit_consent": True,
                "execute": False,
                "egress": "page content is sent to the host's model provider",
            }
        )
    return {
        "schema": SCHEMA,
        "engine": engine,
        "status": status,
        "page_count": page_count,
        "page_classes": {str(page): kind for page, kind in sorted(classes.items())},
        "page_tools": page_tools,
        "flags": flags,
        "install_hints": hints,
        "pending_steps": pending,
        "markdown": _markdown(segments),
    }


def _markdown(segments: list[_Segment]) -> str:
    parts = []
    for segment in segments:
        if segment.first == 0:
            heading = "## Document"
        elif segment.first == segment.last:
            heading = f"## Page {segment.first}"
        else:
            heading = f"## Pages {segment.first}-{segment.last}"
        if segment.tool == "ocr-needed":
            body = (
                "> [!warning] ocr-needed\n"
                "> No text was extracted here. Do not infer its content."
            )
        else:
            body = segment.text.strip() or "_(no text)_"
        parts.append(f"{heading}\n\n{body}\n")
    return "\n".join(parts)


def render_capture(result: Mapping, *, source_sha256: str, source_path: str, title: str) -> str:
    """Render an extraction as a raw Markdown payload with provenance frontmatter."""

    by_tool: dict[str, list[int]] = {}
    for page, tool in result["page_tools"].items():
        if page != "all":
            by_tool.setdefault(tool, []).append(int(page))
    page_tools = [
        f"{_ranges(pages)}: {tool}" for tool, pages in sorted(by_tool.items(), key=lambda kv: min(kv[1]))
    ]
    if "all" in result["page_tools"]:
        page_tools.append(f"all: {result['page_tools']['all']}")
    lines = [
        "---",
        f"title: {json.dumps(title, ensure_ascii=False)}",
        f"source: {json.dumps(source_path)}",
        "content_format: pdf",
        f"sha256: {source_sha256}",
    ]
    if result["page_count"] is not None:
        lines.append(f"page_count: {result['page_count']}")
    lines += [
        f"extraction_engine: {result['engine']}",
        f"extraction_status: {result['status']}",
        "page_tools:",
        *(f"  - {json.dumps(item)}" for item in page_tools),
    ]
    if result["flags"]:
        lines.append("extraction_flags:")
        lines += [f"  - {json.dumps(flag, ensure_ascii=False)}" for flag in result["flags"]]
    lines += ["---", "", result["markdown"]]
    return "\n".join(lines)
