#!/usr/bin/env python3
"""Rules ported from nvk/llm-wiki lint, plus the severity exit gate."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from claude_obsidian import lint_engine

FIXTURES = ROOT / "tests" / "fixtures" / "lint-nvk"
AS_OF = "2026-11-01"


def _lint(vault: Path) -> dict:
    return lint_engine.lint_vault(vault, as_of=AS_OF)


def _nonzero(report: dict) -> set[str]:
    return {name for name, count in report["summary"]["category_counts"].items() if count}


def _exit_code(vault: Path, *flags: str) -> int:
    with contextlib.redirect_stdout(io.StringIO()):
        return lint_engine.main([str(vault), "--as-of", AS_OF, *flags])


class _TempVault:
    """Copy a fixture so a test can add one defect without touching the source tree."""

    def __init__(self, fixture: str, files: dict[str, str]) -> None:
        self.fixture = fixture
        self.files = files

    def __enter__(self) -> Path:
        self._directory = tempfile.TemporaryDirectory()
        vault = Path(self._directory.name) / "vault"
        shutil.copytree(FIXTURES / self.fixture, vault)
        for relative, text in self.files.items():
            path = vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return vault

    def __exit__(self, *exc: object) -> None:
        self._directory.cleanup()


DEAD_LINK = {"wiki/index.md": (FIXTURES / "clean/wiki/index.md").read_text(encoding="utf-8") + "- [[Gone]]\n"}
ORPHAN = {"wiki/Loose.md": (
    "---\ntype: session\ntitle: Loose\nstatus: developing\ncreated: 2026-10-01\n"
    "updated: 2026-10-01\ntags:\n  - note\n---\n\n# Loose\n\nNothing links here.\n"
)}


class SeverityGateTests(unittest.TestCase):
    def test_clean_fixture_triggers_no_rule(self) -> None:
        report = _lint(FIXTURES / "clean")
        self.assertEqual(set(), _nonzero(report))
        self.assertEqual(0, report["summary"]["issues_found"])
        self.assertEqual(
            {"critical": 0, "warning": 0, "suggestion": 0},
            report["summary"]["severity_counts"],
        )

    def test_fail_on_exit_codes_follow_severity(self) -> None:
        clean = FIXTURES / "clean"
        for level in lint_engine.SEVERITIES:
            self.assertEqual(0, _exit_code(clean, "--fail-on", level), level)
        with _TempVault("clean", DEAD_LINK) as vault:
            self.assertEqual(1, _exit_code(vault, "--fail-on", "critical"))
            self.assertEqual(0, _exit_code(vault))
        with _TempVault("clean", ORPHAN) as vault:
            self.assertEqual({"orphans"}, _nonzero(_lint(vault)))
            self.assertEqual(0, _exit_code(vault, "--fail-on", "critical"))
            self.assertEqual(1, _exit_code(vault, "--fail-on", "warning"))
            self.assertEqual(1, _exit_code(vault, "--fail-on", "suggestion"))

    def test_cli_fail_on_gate(self) -> None:
        with _TempVault("clean", ORPHAN) as vault:
            (vault / ".claude-obsidian.json").write_text(
                json.dumps({"schema": "claude-obsidian.workspace.v1", "vault": "."}),
                encoding="utf-8",
            )
            codes = {}
            for level in lint_engine.SEVERITIES:
                completed = subprocess.run(
                    [sys.executable, str(ROOT / "scripts/claude-obsidian.py"), "lint",
                     "--vault", str(vault), "--as-of", AS_OF, "--fail-on", level],
                    capture_output=True, timeout=30, check=False,
                )
                codes[level] = completed.returncode
        self.assertEqual({"critical": 0, "warning": 1, "suggestion": 1}, codes)


if __name__ == "__main__":
    unittest.main(verbosity=2)
