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
from claude_obsidian.ledgers import stable_source_id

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


# Each defect fixture is a tiny vault that triggers exactly one category.
DEFECT_FIXTURES = {
    "undefined-footnote": "undefined_footnotes",
    "unused-footnote": "unused_footnotes",
    "missing-backlink": "missing_backlinks",
    "slug-ambiguous-link": "slug_ambiguous_links",
    "unresolved-source": "unresolved_sources",
    "unresolved-claim": "unresolved_claims",
    "missing-sources": "missing_sources",
    "coverage-gap": "coverage_gaps",
    "tag-near-duplicate": "tag_near_duplicates",
    "legacy-alias": "legacy_aliases",
    "stale-page": "stale_pages",
    "invalid-volatility": "invalid_volatility",
}

DEAD_LINK = {"wiki/index.md": (FIXTURES / "clean/wiki/index.md").read_text(encoding="utf-8") + "- [[Gone]]\n"}
ORPHAN = {"wiki/Loose.md": (
    "---\ntype: session\ntitle: Loose\nstatus: developing\ncreated: 2026-10-01\n"
    "updated: 2026-10-01\ntags:\n  - note\n---\n\n# Loose\n\nNothing links here.\n"
)}


def _note(title: str, page_type: str = "session", tags: tuple[str, ...] = ("note",),
          body: str = "Session notes.") -> str:
    tag_lines = "".join(f"  - {tag}\n" for tag in tags)
    return (
        f"---\ntype: {page_type}\ntitle: {title}\nstatus: developing\ncreated: 2026-10-01\n"
        f"updated: 2026-10-01\ntags:\n{tag_lines}---\n\n# {title}\n\n{body}\n"
    )


def _indexed(*names: str) -> dict[str, str]:
    index = (FIXTURES / "clean/wiki/index.md").read_text(encoding="utf-8")
    return {"wiki/index.md": index + "".join(f"- [[{name}]]\n" for name in names)}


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

    def test_suggestions_fail_only_the_suggestion_gate(self) -> None:
        vault = FIXTURES / "unused-footnote"
        self.assertEqual(0, _lint(vault)["summary"]["issues_found"])
        self.assertEqual(0, _exit_code(vault, "--fail-on", "warning"))
        self.assertEqual(1, _exit_code(vault, "--fail-on", "suggestion"))


class DefectFixtureTests(unittest.TestCase):
    def test_each_defect_fixture_triggers_only_its_rule(self) -> None:
        for fixture, category in DEFECT_FIXTURES.items():
            with self.subTest(fixture=fixture):
                report = _lint(FIXTURES / fixture)
                self.assertEqual({category}, _nonzero(report))
                lint_engine.render_markdown(report)

    def test_footnotes_ignore_code_and_name_the_key(self) -> None:
        undefined = _lint(FIXTURES / "undefined-footnote")["undefined_footnotes"]
        self.assertEqual([{"path": "wiki/Note.md", "line": 13, "key": "missing"}], undefined)
        unused = _lint(FIXTURES / "unused-footnote")["unused_footnotes"]
        self.assertEqual([{"path": "wiki/Note.md", "line": 15, "key": "spare"}], unused)

    def test_footnote_definitions_inside_blockquotes_count(self) -> None:
        body = "> Quoted.[^q]\n>\n> [^q]: Inside a quote.\n\n> > Nested.[^n]\n> >\n> > [^n]: Two deep.\n"
        with _TempVault("clean", {"wiki/Quote.md": _note("Quote", body=body)} | _indexed("Quote")) as vault:
            self.assertEqual(set(), _nonzero(_lint(vault)))

    def test_missing_backlink_proposes_the_reverse_related_entry(self) -> None:
        self.assertEqual(
            [{
                "source": "wiki/Alpha.md", "line": 9, "target": "wiki/Beta.md",
                "proposal": 'add "[[Alpha]]" to related in wiki/Beta.md',
            }],
            _lint(FIXTURES / "missing-backlink")["missing_backlinks"],
        )

    def test_slug_ambiguity_is_reported_once_per_page_and_slug(self) -> None:
        entries = _lint(FIXTURES / "slug-ambiguous-link")["slug_ambiguous_links"]
        self.assertEqual(1, len(entries))
        self.assertEqual("wiki/index.md", entries[0]["source"])
        self.assertEqual(
            ["wiki/Machine Learning.md", "wiki/machine_learning.md"], entries[0]["candidates"]
        )

    def test_slugs_keep_non_latin_letters_and_skip_digit_only_names(self) -> None:
        names = ("Москва 2020", "Киев 2020", "2020", "(2020)")
        files = {f"wiki/{name}.md": _note(name) for name in names} | _indexed(*names)
        with _TempVault("clean", files) as vault:
            self.assertEqual(set(), _nonzero(_lint(vault)))
        files = {"wiki/Москва 2020.md": _note("Москва 2020"),
                 "wiki/москва_2020.md": _note("москва_2020")}
        with _TempVault("clean", files | _indexed("Москва 2020", "москва_2020")) as vault:
            entries = _lint(vault)["slug_ambiguous_links"]
        self.assertEqual(
            [["wiki/Москва 2020.md", "wiki/москва_2020.md"]],
            [entry["candidates"] for entry in entries],
        )

    def test_non_latin_source_text_does_not_slug_match_by_digits(self) -> None:
        topic = (FIXTURES / "clean/wiki/concepts/Topic.md").read_text(encoding="utf-8")
        files = {
            "wiki/concepts/Topic.md": topic.replace(
                '  - "[[Paper]]"\n', '  - "[[Paper]]"\n  - "[[Доклад 2024]]"\n  - Отчет 2024\n'
            ),
            "wiki/sources/Доклад 2024.md": _note("Доклад 2024", "source"),
        } | _indexed("Доклад 2024")
        with _TempVault("clean", files) as vault:
            report = _lint(vault)
        self.assertEqual(
            [("Отчет 2024", "not-found", [])],
            [(item["target"], item["reason"], item["candidates"])
             for item in report["unresolved_sources"]],
        )

    def test_source_reference_falls_back_to_one_normalized_slug(self) -> None:
        entries = _lint(FIXTURES / "unresolved-source")["unresolved_sources"]
        self.assertEqual(1, len(entries))
        self.assertEqual("slug-match", entries[0]["reason"])
        self.assertEqual(["wiki/sources/Attention Paper.md"], entries[0]["candidates"])
        self.assertEqual('replace with "[[Attention Paper]]"', entries[0]["proposal"])

    def test_source_reference_without_any_match_is_not_found(self) -> None:
        page = (FIXTURES / "clean/wiki/concepts/Topic.md").read_text(encoding="utf-8")
        page = page.replace('  - "[[Paper]]"\n', '  - "[[Paper]]"\n  - notes/unknown.md\n  - https://example.org/a\n')
        with _TempVault("clean", {"wiki/concepts/Topic.md": page}) as vault:
            report = _lint(vault)
        self.assertEqual({"unresolved_sources"}, _nonzero(report))
        self.assertEqual(
            [("notes/unknown.md", "not-found")],
            [(item["target"], item["reason"]) for item in report["unresolved_sources"]],
        )

    def test_source_text_naming_an_existing_raw_file_resolves(self) -> None:
        page = (FIXTURES / "clean/wiki/concepts/Topic.md").read_text(encoding="utf-8")
        page = page.replace(
            '  - "[[Paper]]"\n',
            '  - "[[Paper]]"\n  - .raw/captured/x.md\n  - .raw/captured/missing.md\n',
        )
        files = {"wiki/concepts/Topic.md": page, ".raw/captured/x.md": "raw payload\n"}
        with _TempVault("clean", files) as vault:
            report = _lint(vault)
        self.assertEqual(
            [(".raw/captured/missing.md", "not-found")],
            [(item["target"], item["reason"]) for item in report["unresolved_sources"]],
        )

    def test_claim_ids_resolve_against_the_claim_ledger(self) -> None:
        self.assertEqual(
            "claim-ledger-missing",
            _lint(FIXTURES / "unresolved-claim")["unresolved_claims"][0]["reason"],
        )
        ledgers = {
            "wiki/meta/ledgers/source-ledger.json": json.dumps({
                "schema": "claude-obsidian.source-ledger.v1",
                "generated_at": "2026-10-01T00:00:00Z", "sources": {},
            }),
            "wiki/meta/ledgers/claim-ledger.json": json.dumps({
                "schema": "claude-obsidian.claim-ledger.v1",
                "generated_at": "2026-10-01T00:00:00Z", "claims": {},
            }),
        }
        with _TempVault("unresolved-claim", ledgers) as vault:
            report = _lint(vault)
        self.assertEqual({"unresolved_claims"}, _nonzero(report))
        self.assertEqual("claim-not-found", report["unresolved_claims"][0]["reason"])

    def test_a_session_link_covers_a_source_page(self) -> None:
        note = (
            "---\ntype: session\ntitle: Reading\nstatus: developing\ncreated: 2026-10-01\n"
            "updated: 2026-10-01\ntags:\n  - note\n---\n\n# Reading\n\nRead [[Paper]].\n"
        )
        index = (FIXTURES / "coverage-gap/wiki/index.md").read_text(encoding="utf-8") + "- [[Reading]]\n"
        with _TempVault("coverage-gap", {"wiki/Reading.md": note, "wiki/index.md": index}) as vault:
            self.assertEqual(set(), _nonzero(_lint(vault)))


    def test_tag_near_duplicates_fold_case_separators_and_plural(self) -> None:
        self.assertEqual(
            [
                {"tags": ["llm", "LLMs"], "canonical": "llm", "paths": ["wiki/Three.md"]},
                {
                    "tags": ["machine-learning", "Machine_Learning"],
                    "canonical": "machine-learning",
                    "paths": ["wiki/Two.md"],
                },
            ],
            _lint(FIXTURES / "tag-near-duplicate")["tag_near_duplicates"],
        )

    def test_plural_folding_is_conservative(self) -> None:
        # Fold a lowercase plural `s` after a stem of 4+ characters that does
        # not end in s, u or i, or after an all-caps acronym. Short stems and
        # -ss/-us/-is words are usually distinct words, not plurals.
        folded = [("paper", "papers"), ("agent", "agents"), ("api", "APIs"), ("llm", "LLMs")]
        distinct = [("new", "news"), ("bu", "bus"), ("clas", "class"),
                    ("corpu", "corpus"), ("thesi", "thesis")]
        tags = tuple(tag for pair in folded + distinct for tag in pair)
        files = {"wiki/Tagged.md": _note("Tagged", tags=tags)} | _indexed("Tagged")
        with _TempVault("clean", files) as vault:
            groups = [entry["tags"] for entry in _lint(vault)["tag_near_duplicates"]]
        self.assertEqual(sorted(sorted(pair) for pair in folded), sorted(map(sorted, groups)))

    def test_legacy_type_alias_proposes_the_canonical_value(self) -> None:
        self.assertEqual(
            [{"path": "wiki/Old.md", "line": 2, "field": "type",
              "value": "research", "canonical": "concept"}],
            _lint(FIXTURES / "legacy-alias")["legacy_aliases"],
        )


    def test_volatility_window_ages_from_updated(self) -> None:
        vault = FIXTURES / "stale-page"
        self.assertEqual(
            [{"path": "wiki/Note.md", "line": 6, "reason": "updated-age", "volatility": "hot",
              "age_days": 304, "threshold_days": 30}],
            _lint(vault)["stale_pages"],
        )
        self.assertEqual([], lint_engine.lint_vault(vault, as_of="2026-01-31")["stale_pages"])

    def test_volatility_windows_are_documented(self) -> None:
        for relative in ("skills/wiki/references/frontmatter.md", "skills/wiki-lint/SKILL.md"):
            text = " ".join((ROOT / relative).read_text(encoding="utf-8").split())
            for level, days in lint_engine._VOLATILITY_DAYS.items():
                self.assertIn(f"`{level}` {days} days", text, relative)

    def test_claim_ages_by_its_supporting_source_refresh_date(self) -> None:
        locator = "https://example.org/paper"
        source_id = stable_source_id("url", locator, None)
        ledgers = {
            "wiki/meta/ledgers/source-ledger.json": json.dumps({
                "schema": "claude-obsidian.source-ledger.v1",
                "generated_at": "2026-01-02T00:00:00Z",
                "sources": {source_id: {
                    "origin": {"kind": "url", "locator": locator},
                    "content_kind": "webpage", "authority": "primary",
                    "review_status": "active", "title": "Paper", "content_sha256": None,
                    "retrieved_at": "2026-01-01", "refresh_due": "2026-06-01",
                    "pages": ["wiki/sources/Paper.md"],
                }},
            }),
            "wiki/meta/ledgers/claim-ledger.json": json.dumps({
                "schema": "claude-obsidian.claim-ledger.v1",
                "generated_at": "2026-01-02T00:00:00Z",
                "claims": {"clm-idea": {
                    "text": "Idea builds on Paper.", "risk": "normal",
                    "assessment": "provisional", "confidence": "medium",
                    "location": {"path": "wiki/concepts/Idea.md", "anchor": None},
                    "evidence": [{"source_id": source_id, "relation": "supports", "locator": None}],
                }},
            }),
        }
        idea = (FIXTURES / "clean/wiki/concepts/Idea.md").read_text(encoding="utf-8")
        ledgers["wiki/concepts/Idea.md"] = idea.replace("volatility: warm\n", "claim_ids:\n  - clm-idea\n")
        with _TempVault("clean", ledgers) as vault:
            report = _lint(vault)
            before_due = lint_engine.lint_vault(vault, as_of="2026-05-01")
        self.assertEqual({"stale_pages"}, _nonzero(report))
        self.assertEqual(
            [{"path": "wiki/concepts/Idea.md", "line": 9, "reason": "source-refresh-due",
              "claim_id": "clm-idea", "source_id": source_id, "refresh_due": "2026-06-01"}],
            report["stale_pages"],
        )
        self.assertEqual(set(), _nonzero(before_due))


if __name__ == "__main__":
    unittest.main(verbosity=2)
