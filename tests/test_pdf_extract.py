#!/usr/bin/env python3
"""Hermetic tests for the per-page PDF extraction router.

Poppler and Docling are replaced by PATH shims that read a JSON page spec, and
the Ollama step by an injected callable or a loopback fake server, so no real
tool, model, or network is required.
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from claude_obsidian import pdf_extract
from claude_obsidian.pdf_extract import (
    PageProbe,
    PdfExtractError,
    ToolFailure,
    classify,
    extract_pdf,
    probe_page,
    render_capture,
    route,
    runs,
)

PROSE = "This page is ordinary prose with enough characters to count as text. " * 3
TABLE = "Measured values\n" + "\n".join(
    f"sample{n}      {n}.25        kilograms" for n in range(6)
)
COLUMNS = "\n".join(
    "Left column words keep going here     Right column words keep going here" for _ in range(8)
)

SHIMS = {
    "pdftotext": """
pages = spec["pages"]
sys.stdout.write("\\f".join(pages) + "\\f")
""",
    "pdfimages": """
print("page   num  type   width height color comp bpc  enc interp  object ID")
print("-" * 70)
for page, count in spec.get("images", {}).items():
    for n in range(count):
        print(f"{page:>4} {n:>5} image    100   100  gray    1   8  jpeg   no  10  0")
    print(f"{page:>4} 99 smask    100   100  gray    1   8  jpeg   no  11  0")
""",
    "pdftoppm": """
page = args[args.index("-f") + 1]
Path(args[-1] + ".png").write_bytes(f"PNG page {page}".encode())
""",
    "docling": """
out = Path(args[args.index("--output") + 1])
rng = args[args.index("--page-range") + 1] if "--page-range" in args else "all"
noise = os.urandom(4).hex() if spec.get("docling_random") else ""
offline = os.environ.get("HF_HUB_OFFLINE")
(out / (Path(args[0]).stem + ".md")).write_text(f"DOCLING {rng}{noise} offline={offline}")
""",
}


def write_shims(bin_dir: Path, names) -> None:
    bin_dir.mkdir(exist_ok=True)
    for name in names:
        script = bin_dir / name
        script.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "spec = json.loads(Path(os.environ['FAKE_PDF_SPEC']).read_text())\n"
            "with open(os.environ['FAKE_PDF_LOG'], 'a') as log:\n"
            f"    log.write(json.dumps([{name!r}, *args]) + '\\n')\n"
            f"marker = spec.get('fail', {{}}).get({name!r})\n"
            "if marker is not None and any(marker in arg for arg in args):\n"
            "    sys.stderr.write('error: ' + ' '.join(args) + '\\n')\n"
            "    sys.exit(1)\n" + SHIMS[name]
        )
        script.chmod(0o755)


class Fake:
    """A PDF path plus a PATH holding only the requested tool shims."""

    def __init__(self, test: unittest.TestCase, pages, *, images=None, tools=(), models=True, **extra):
        tmp = Path(test.enterContext(tempfile.TemporaryDirectory()))
        self.pdf = tmp / "doc.pdf"
        self.pdf.write_bytes(b"%PDF-1.4\nfake\n")
        spec = tmp / "spec.json"
        spec.write_text(json.dumps({"pages": pages, "images": images or {}, **extra}))
        self.log = tmp / "calls.jsonl"
        self.log.touch()
        self.bin = tmp / "bin"
        write_shims(self.bin, tools)
        self.models = tmp / "home/.cache/docling/models"
        if models:
            self.models.mkdir(parents=True)
        self.env = {"PATH": str(self.bin), "FAKE_PDF_SPEC": str(spec), "FAKE_PDF_LOG": str(self.log),
                    "HOME": str(tmp / "home")}
        test.enterContext(unittest.mock.patch.dict(os.environ, self.env))
        test.enterContext(unittest.mock.patch.dict(sys.modules, {"pypdf": None}))
        for name in (pdf_extract.VISION_MODEL_ENV, pdf_extract.ALLOW_DOWNLOAD_ENV, "DOCLING_ARTIFACTS_PATH"):
            os.environ.pop(name, None)

    def calls(self, tool):
        lines = self.log.read_text().splitlines()
        return [call[1:] for call in map(json.loads, lines) if call[0] == tool]


POPPLER = ("pdftotext", "pdfimages", "pdftoppm")


class ClassificationTests(unittest.TestCase):
    def test_page_classes(self):
        self.assertEqual(classify(probe_page(1, PROSE, 0)), "simple")
        self.assertEqual(classify(probe_page(1, PROSE + "\n" + TABLE, 0)), "complex")
        self.assertEqual(classify(probe_page(1, COLUMNS, 0)), "complex")
        self.assertEqual(classify(probe_page(1, PROSE, 2)), "complex")
        self.assertEqual(classify(probe_page(1, "p. 3", 1)), "scanned")
        self.assertEqual(classify(probe_page(1, "", 0)), "simple", "blank page is not scanned")
        self.assertEqual(classify(probe_page(1, "", None)), "simple", "blank without image info is not scanned")
        self.assertEqual(classify(probe_page(1, "p. 3", None)), "scanned", "a stray text layer still fails toward OCR")

    def test_probe_counts_and_layout_flags(self):
        probe = probe_page(4, TABLE, 0)
        self.assertEqual((probe.page, probe.images, probe.tabular), (4, 0, True))
        self.assertFalse(probe_page(1, PROSE, 0).tabular)
        self.assertTrue(probe_page(1, COLUMNS, 0).columns)
        self.assertFalse(probe_page(1, PROSE, 0).columns)


def probes(kinds):
    shapes = {
        "simple": dict(chars=500, images=0, tabular=False, columns=False),
        "table": dict(chars=500, images=0, tabular=True, columns=False),
        "figure": dict(chars=500, images=1, tabular=False, columns=False),
        "scanned": dict(chars=0, images=1, tabular=False, columns=False),
    }
    return [PageProbe(page=i, **shapes[kind]) for i, kind in enumerate(kinds, start=1)]


class RoutingTests(unittest.TestCase):
    def test_docling_runs_absorb_short_simple_gaps_only(self):
        pages = probes(["simple", "table", "simple", "simple", "scanned", "simple", "simple", "simple", "figure"])
        assignment = route(pages, text_tool="pdftotext", docling=True, vision=True)
        docling = [p for p, tool in assignment.items() if tool == "docling"]
        self.assertEqual(runs(docling), [(2, 5), (9, 9)])
        self.assertEqual({assignment[p] for p in (1, 6, 7, 8)}, {"pdftotext"})

    def test_without_docling_vision_takes_scanned_and_figure_pages(self):
        pages = probes(["simple", "table", "figure", "scanned"])
        with_vision = route(pages, text_tool="pdftotext", docling=False, vision=True)
        self.assertEqual(with_vision, {1: "pdftotext", 2: "pdftotext", 3: "ollama", 4: "ollama"})
        without = route(pages, text_tool="pdftotext", docling=False, vision=False)
        self.assertEqual(without, {1: "pdftotext", 2: "pdftotext", 3: "pdftotext", 4: "host-read"})


class ExtractionTests(unittest.TestCase):
    PAGES = [PROSE, TABLE, PROSE, PROSE, "", PROSE, PROSE, PROSE, PROSE]
    IMAGES = {5: 1, 9: 2}

    def test_auto_routes_to_docling_page_range_runs_in_page_order(self):
        fake = Fake(self, self.PAGES, images=self.IMAGES, tools=(*POPPLER, "docling"))
        result = extract_pdf(fake.pdf)
        ranges = [call[call.index("--page-range") + 1] for call in fake.calls("docling")]
        self.assertEqual(ranges, ["2-5", "9-9"])
        for call in fake.calls("docling"):
            self.assertIn("placeholder", call)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["page_classes"]["5"], "scanned")
        self.assertEqual(
            result["page_tools"],
            {"1": "pdftotext", **{str(p): "docling" for p in (2, 3, 4, 5)},
             **{str(p): "pdftotext" for p in (6, 7, 8)}, "9": "docling"},
        )
        md = result["markdown"]
        order = [md.index(h) for h in ("## Page 1\n", "## Pages 2-5\n", "## Page 6\n", "## Page 9\n")]
        self.assertEqual(order, sorted(order))
        self.assertIn("DOCLING 2-5", md)
        self.assertEqual(result["pending_steps"], [])

    def test_docling_missing_falls_back_to_text_flag_hint_and_consent(self):
        fake = Fake(self, self.PAGES, images=self.IMAGES, tools=POPPLER)
        result = extract_pdf(fake.pdf)
        self.assertEqual(result["page_tools"]["2"], "pdftotext")
        self.assertEqual(result["page_tools"]["5"], "ocr-needed")
        self.assertIn("figures-tables-may-be-missing: pages 2, 9", result["flags"])
        self.assertIn(pdf_extract.HINTS["docling"], result["install_hints"])
        self.assertIn(pdf_extract.HINTS["ollama"], result["install_hints"])
        self.assertEqual(
            result["pending_steps"],
            [{"step": "host-model-read", "pages": [5], "requires_explicit_consent": True,
              "execute": False, "egress": "page content is sent to the host's model provider"}],
        )
        self.assertEqual(result["status"], "partial")
        self.assertIn("## Page 5\n\n> [!warning] ocr-needed", result["markdown"])

    def test_local_vision_reads_scanned_and_figure_pages_without_docling(self):
        fake = Fake(self, self.PAGES, images=self.IMAGES, tools=POPPLER)
        seen = []
        result = extract_pdf(fake.pdf, vision=lambda png: seen.append(png) or f"VISION {png.decode()}")
        self.assertEqual(seen, [b"PNG page 5", b"PNG page 9"])
        self.assertEqual((result["page_tools"]["5"], result["page_tools"]["9"]), ("ollama", "ollama"))
        self.assertIn("VISION PNG page 9", result["markdown"])
        self.assertEqual((result["status"], result["pending_steps"]), ("complete", []))

    def test_vision_failure_becomes_consent_step(self):
        fake = Fake(self, self.PAGES, images=self.IMAGES, tools=POPPLER)

        def broken(_png):
            raise ToolFailure("server down")

        result = extract_pdf(fake.pdf, vision=broken)
        self.assertEqual(result["pending_steps"][0]["pages"], [5, 9])
        self.assertEqual(result["page_tools"]["9"], "ocr-needed")
        self.assertIn("ollama-failed: pages 5, 9", result["flags"])

    def test_docling_failure_reroutes_its_pages(self):
        fake = Fake(self, self.PAGES, images=self.IMAGES, tools=(*POPPLER, "docling"), fail={"docling": ""})
        result = extract_pdf(fake.pdf, vision=lambda png: "V")
        self.assertEqual(result["page_tools"]["2"], "pdftotext")
        self.assertEqual(result["page_tools"]["5"], "ollama")
        self.assertIn("docling-failed: pages 2-5", result["flags"])

    def test_pdftotext_missing_uses_pypdf(self):
        fake = Fake(self, [], tools=())
        module = types.ModuleType("pypdf")
        page = types.SimpleNamespace(extract_text=lambda: PROSE)
        module.PdfReader = lambda path: types.SimpleNamespace(pages=[page, page])
        with unittest.mock.patch.dict(sys.modules, {"pypdf": module}):
            result = extract_pdf(fake.pdf)
        self.assertEqual(result["page_tools"], {"1": "pypdf", "2": "pypdf"})
        self.assertIn("pypdf-text-only", result["flags"])
        self.assertIn(pdf_extract.HINTS["poppler"], result["install_hints"])

    def test_failing_text_layer_falls_back_to_pypdf_then_stub(self):
        fake = Fake(self, [PROSE], tools=POPPLER, fail={"pdftotext": ""})
        stub = extract_pdf(fake.pdf)
        self.assertEqual((stub["status"], stub["page_tools"]), ("ocr-needed", {"all": "ocr-needed"}))
        self.assertIn("pdftotext-failed", stub["flags"])
        module = types.ModuleType("pypdf")
        module.PdfReader = lambda path: types.SimpleNamespace(
            pages=[types.SimpleNamespace(extract_text=lambda: PROSE)])
        with unittest.mock.patch.dict(sys.modules, {"pypdf": module}):
            self.assertEqual(extract_pdf(fake.pdf)["page_tools"], {"1": "pypdf"})

        def unreadable(path):
            raise ValueError("encrypted")

        module.PdfReader = unreadable
        with unittest.mock.patch.dict(sys.modules, {"pypdf": module}):
            result = extract_pdf(fake.pdf)
        self.assertEqual(result["status"], "ocr-needed")
        self.assertEqual(result["flags"][:2], ["pdftotext-failed", "pypdf-failed"])

    def test_failing_image_probe_degrades_to_unknown_images(self):
        fake = Fake(self, [PROSE], tools=POPPLER, fail={"pdfimages": ""})
        result = extract_pdf(fake.pdf)
        self.assertEqual(result["page_tools"], {"1": "pdftotext"})
        self.assertIn("image-info-unavailable", result["flags"])

    def test_blank_pages_without_image_info_need_no_consent(self):
        fake = Fake(self, [PROSE, ""], tools=("pdftotext", "pdftoppm"))
        result = extract_pdf(fake.pdf)
        self.assertEqual(result["page_tools"], {"1": "pdftotext", "2": "pdftotext"})
        self.assertEqual((result["status"], result["pending_steps"]), ("complete", []))
        self.assertIn("image-info-unavailable", result["flags"])

    def test_text_layer_output_is_bounded(self):
        fake = Fake(self, [PROSE, PROSE], tools=POPPLER)
        module = types.ModuleType("pypdf")
        module.PdfReader = lambda path: types.SimpleNamespace(
            pages=[types.SimpleNamespace(extract_text=lambda: PROSE)] * 2)
        with unittest.mock.patch.dict(sys.modules, {"pypdf": module}):
            result = extract_pdf(fake.pdf, max_bytes=len(PROSE))
        self.assertEqual(result["status"], "ocr-needed")
        self.assertEqual(result["flags"][:2], ["pdftotext-failed", "pypdf-failed"])

    def test_forced_engine_failure_is_a_typed_error(self):
        fake = Fake(self, [PROSE], tools=POPPLER, fail={"pdftotext": ""})
        with self.assertRaises(PdfExtractError) as caught:
            extract_pdf(fake.pdf, engine="pdftotext")
        self.assertEqual(caught.exception.code, "PDF_TOOL_FAILED")

    def test_no_text_tool_writes_stub(self):
        fake = Fake(self, [], tools=())
        result = extract_pdf(fake.pdf)
        self.assertEqual(result["status"], "ocr-needed")
        self.assertEqual(result["page_tools"], {"all": "ocr-needed"})
        self.assertEqual(result["pending_steps"][0]["pages"], ["all"])
        self.assertIn("> [!warning] ocr-needed", result["markdown"])
        for key in ("poppler", "pypdf", "docling"):
            self.assertIn(pdf_extract.HINTS[key], result["install_hints"])

    def test_docling_needs_cached_models_unless_download_is_allowed(self):
        fake = Fake(self, self.PAGES, images=self.IMAGES, tools=(*POPPLER, "docling"), models=False)
        result = extract_pdf(fake.pdf)
        self.assertEqual(fake.calls("docling"), [])
        self.assertEqual(result["page_tools"]["2"], "pdftotext")
        self.assertIn(pdf_extract.HINTS["docling-models"], result["install_hints"])
        self.assertNotIn(pdf_extract.HINTS["docling"], result["install_hints"])
        with self.assertRaises(PdfExtractError) as caught:
            extract_pdf(fake.pdf, engine="docling")
        self.assertEqual(caught.exception.code, "PDF_TOOL_MISSING")
        allowed = extract_pdf(fake.pdf, allow_model_download=True)
        self.assertIn("DOCLING 2-5 offline=None", allowed["markdown"])
        os.environ[pdf_extract.ALLOW_DOWNLOAD_ENV] = "1"
        self.assertEqual(extract_pdf(fake.pdf)["page_tools"]["2"], "docling")

    def test_cached_docling_models_run_offline_from_the_artifacts_path(self):
        fake = Fake(self, [PROSE, TABLE], tools=(*POPPLER, "docling"))
        result = extract_pdf(fake.pdf)
        call = fake.calls("docling")[0]
        self.assertEqual(call[call.index("--artifacts-path") + 1], str(fake.models))
        self.assertIn("DOCLING 2-2 offline=1", result["markdown"])

    def test_engine_overrides(self):
        fake = Fake(self, self.PAGES, images=self.IMAGES, tools=(*POPPLER, "docling"))
        forced = extract_pdf(fake.pdf, engine="docling")
        self.assertEqual(fake.calls("docling")[-1].count("--page-range"), 0)
        self.assertEqual(set(forced["page_tools"].values()), {"docling"})
        text = extract_pdf(fake.pdf, engine="pdftotext")
        self.assertEqual(text["page_tools"]["2"], "pdftotext")
        self.assertEqual(text["page_tools"]["5"], "ocr-needed", "empty scanned page stays honest")
        ai = extract_pdf(fake.pdf, engine="ai")
        self.assertEqual(ai["status"], "ocr-needed")
        self.assertEqual(ai["pending_steps"][0]["pages"], list(range(1, 10)))
        self.assertTrue(ai["pending_steps"][0]["requires_explicit_consent"])
        with self.assertRaises(PdfExtractError) as caught:
            extract_pdf(fake.pdf, engine="ollama")
        self.assertEqual(caught.exception.code, "PDF_TOOL_MISSING")

    def test_forced_engine_without_tool_returns_install_hint(self):
        fake = Fake(self, [PROSE], tools=POPPLER)
        with self.assertRaises(PdfExtractError) as caught:
            extract_pdf(fake.pdf, engine="docling")
        self.assertEqual(caught.exception.code, "PDF_TOOL_MISSING")
        self.assertIn(pdf_extract.HINTS["docling"], str(caught.exception))

    def test_render_capture_records_page_tool_map(self):
        fake = Fake(self, self.PAGES, images=self.IMAGES, tools=(*POPPLER, "docling"))
        text = render_capture(extract_pdf(fake.pdf), source_sha256="a" * 64,
                              source_path=".raw/captured/x.pdf", title='Doc "1"')
        frontmatter = text.split("---\n")[1]
        self.assertIn('title: "Doc \\"1\\""\n', frontmatter)
        self.assertIn("page_count: 9\n", frontmatter)
        self.assertIn('page_tools:\n  - "1, 6-8: pdftotext"\n  - "2-5, 9: docling"\n', frontmatter)
        self.assertIn("extraction_status: complete\n", frontmatter)


class OllamaClientTests(unittest.TestCase):
    def test_vision_call_proves_local_model_then_sends_one_image(self):
        digest = "b" * 64
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                self.reply({"/api/status": {"cloud": {"disabled": True}},
                            "/api/tags": {"models": [{"name": "vis:1", "digest": digest}]}}[self.path])

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, body))
                if self.path == "/api/show":
                    self.reply({"model_info": {"arch": "x"}})
                else:
                    self.reply({"model": "vis:1", "response": "TRANSCRIBED"})

            def reply(self, payload):
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        with unittest.mock.patch.object(pdf_extract, "OLLAMA_URL", url):
            call = pdf_extract.ollama_vision("vis:1")
            self.assertEqual(call(b"png"), "TRANSCRIBED")
            self.assertEqual(call(b"png2"), "TRANSCRIBED")
        generate = [body for path, body in requests if path == "/api/generate"]
        self.assertEqual(len(generate), 2)
        self.assertEqual(generate[0]["images"], ["cG5n"])
        self.assertIs(generate[0]["stream"], False)
        self.assertEqual(sum(path == "/api/show" for path, _ in requests), 1, "proof runs once")

    def test_default_endpoint_is_loopback(self):
        self.assertEqual(pdf_extract.OLLAMA_URL, "http://127.0.0.1:11434")


def tiny_pdf(text: str) -> bytes:
    """Build a deterministic one-page PDF with a text layer."""

    stream = f"BT /F1 24 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


@unittest.skipIf(shutil.which("pdftotext") is None, "real pdftotext is not installed")
class RealPdfTests(unittest.TestCase):
    def test_real_pdftotext_reads_generated_fixture(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pdf = tmp / "tiny.pdf"
        pdf.write_bytes(tiny_pdf("Router fixture sentence with plenty of plain characters here"))
        self.enterContext(unittest.mock.patch.dict(os.environ, {pdf_extract.VISION_MODEL_ENV: ""}))
        real_which = shutil.which
        with unittest.mock.patch.object(pdf_extract.shutil, "which",
                                        lambda name: None if name == "docling" else real_which(name)):
            result = extract_pdf(pdf)
        self.assertEqual(result["page_tools"], {"1": "pdftotext"})
        self.assertIn("Router fixture sentence", result["markdown"])


class CaptureIntegrationTests(unittest.TestCase):
    def vault(self, fake, *names):
        vault = Path(self.enterContext(tempfile.TemporaryDirectory())) / "vault"
        for folder in (".obsidian", "wiki", ".raw", "inbox"):
            (vault / folder).mkdir(parents=True)
        for name in names:
            (vault / "inbox" / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(fake.pdf, vault / "inbox" / name)
        return vault.resolve()

    def core(self, vault, *args):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run([sys.executable, str(ROOT / "scripts/claude-obsidian.py"), *args,
                               "--vault", str(vault)], capture_output=True, text=True, env=env, check=False)

    def capture(self, vault, sources, *extra):
        return self.core(vault, "capture", "apply", "--operation-id", "capture-pdf-test",
                         "--generated-at", "2026-07-11T12:00:00Z", "--pdf-engine", "auto", *sources, *extra)

    def plan(self, vault, sources):
        planned = self.capture(vault, sources)
        self.assertEqual(planned.returncode, 0, planned.stderr)
        return json.loads(planned.stdout)

    def apply(self, vault, sources, plan):
        return self.capture(vault, sources, "--approved-plan-sha256", plan["approved_plan_sha256"], "--apply")

    def test_capture_apply_stores_extraction_as_reviewed_raw_capture(self):
        fake = Fake(self, [PROSE, ""], images={2: 1}, tools=POPPLER)
        vault = self.vault(fake, "doc.pdf")
        plan = self.plan(vault, ["inbox/doc.pdf"])
        self.assertFalse((vault / ".raw/captured").exists(), "dry run writes nothing")
        extraction = plan["items"][0]["extraction"]
        self.assertEqual(extraction["page_tools"], {"1": "pdftotext", "2": "ocr-needed"})
        self.assertEqual(extraction["pending_steps"][0]["pages"], [2])
        applied = self.apply(vault, ["inbox/doc.pdf"], plan)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        changed = json.loads(applied.stdout)["transaction"]["changed_paths"]
        text_path = extraction["stored_path"]
        self.assertEqual(sorted(changed), sorted([plan["items"][0]["stored_path"], text_path]))
        stored = (vault / text_path).read_text()
        self.assertIn('  - "1: pdftotext"\n  - "2: ocr-needed"\n', stored)
        self.assertIn(f'source: "{plan["items"][0]["stored_path"]}"', stored)
        again = self.capture(vault, ["inbox/doc.pdf"])
        self.assertEqual(json.loads(again.stdout)["status"], "noop", "identical extraction is not recaptured")

    def test_one_unreadable_pdf_does_not_abort_the_batch(self):
        fake = Fake(self, [PROSE], tools=POPPLER, fail={"pdftotext": "bad.pdf"})
        vault = self.vault(fake, "good.pdf")
        (vault / "inbox/bad.pdf").write_bytes(b"%PDF-1.4\ncorrupt\n")
        sources = ["inbox/good.pdf", "inbox/bad.pdf"]
        plan = self.plan(vault, sources)
        good, bad = (item["extraction"] for item in plan["items"])
        self.assertEqual((good["status"], bad["status"]), ("complete", "ocr-needed"))
        self.assertIn("pdftotext-failed", bad["flags"])
        applied = self.apply(vault, sources, plan)
        self.assertEqual(applied.returncode, 0, applied.stderr)

    def test_extraction_respects_the_capture_file_budget(self):
        fake = Fake(self, [PROSE, PROSE], tools=POPPLER)
        vault = self.vault(fake, "doc.pdf")
        planned = self.capture(vault, ["inbox/doc.pdf"], "--max-file-bytes", str(len(PROSE)))
        self.assertEqual(planned.returncode, 0, planned.stderr)
        self.assertIn("pdftotext-failed", json.loads(planned.stdout)["items"][0]["extraction"]["flags"])

    def test_duplicate_pdfs_in_one_batch_extract_once(self):
        fake = Fake(self, [PROSE], tools=POPPLER)
        sources = ["inbox/a/doc.pdf", "inbox/b/doc.pdf"]
        vault = self.vault(fake, "a/doc.pdf", "b/doc.pdf")
        plan = self.plan(vault, sources)
        paths = [write["path"] for write in plan["operation"]["writes"]]
        self.assertEqual(len(paths), 2, paths)
        first, second = (item["extraction"] for item in plan["items"])
        self.assertEqual(first["stored_path"], second["stored_path"])
        self.assertEqual((first["would_change"], second["would_change"]), (True, False))
        self.assertEqual(len(fake.calls("pdftotext")), 1, "the duplicate is not re-extracted")
        applied = self.apply(vault, sources, plan)
        self.assertEqual(applied.returncode, 0, applied.stderr)

    def test_model_download_is_an_explicit_capture_flag(self):
        fake = Fake(self, [PROSE, TABLE], tools=(*POPPLER, "docling"), models=False)
        vault = self.vault(fake, "doc.pdf")
        self.assertEqual(self.plan(vault, ["inbox/doc.pdf"])["items"][0]["extraction"]["page_tools"]["2"],
                         "pdftotext")
        allowed = self.capture(vault, ["inbox/doc.pdf"], "--allow-model-download")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertEqual(json.loads(allowed.stdout)["items"][0]["extraction"]["page_tools"]["2"], "docling")

    def test_failing_tool_stderr_never_reaches_the_raw_file(self):
        fake = Fake(self, [PROSE, TABLE], tools=(*POPPLER, "docling"), fail={"docling": ""})
        vault = self.vault(fake, "doc.pdf")
        plan = self.plan(vault, ["inbox/doc.pdf"])
        self.assertEqual(plan["items"][0]["extraction"]["flags"],
                         ["docling-failed: pages 2", "figures-tables-may-be-missing: pages 2"])
        applied = self.apply(vault, ["inbox/doc.pdf"], plan)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        stored = (vault / plan["items"][0]["extraction"]["stored_path"]).read_text()
        self.assertNotIn("co-docling", stored)
        self.assertNotIn(tempfile.gettempdir(), stored)

    def test_reviewed_operation_applies_verbatim_when_engine_output_varies(self):
        fake = Fake(self, [PROSE, TABLE], tools=(*POPPLER, "docling"), docling_random=True)
        vault = self.vault(fake, "doc.pdf")
        plan = self.plan(vault, ["inbox/doc.pdf"])
        rerun = self.apply(vault, ["inbox/doc.pdf"], plan)
        self.assertNotEqual(rerun.returncode, 0)
        self.assertIn("PLAN_CHANGED", rerun.stderr)
        bundle = vault.parent / "reviewed.json"
        bundle.write_text(json.dumps(plan["operation"]))
        applied = self.core(vault, "transaction", "apply", str(bundle),
                            "--approved-plan-sha256", plan["approved_plan_sha256"])
        self.assertEqual(applied.returncode, 0, applied.stderr)
        write = next(w for w in plan["operation"]["writes"] if "content" in w)
        self.assertEqual((vault / write["path"]).read_text(), write["content"])


if __name__ == "__main__":
    unittest.main()
