# Unified wiki skill set: nvk/llm-wiki port plan

Status: Phase 1 done, Phase 2 next. Branch `nvk-port`.

Goal: one wiki skill set. Features from [nvk/llm-wiki](https://github.com/nvk/llm-wiki) (MIT, (c) 2026 nvk) are folded into the existing claude-obsidian skills and rebuilt on its write engine. No second plugin, no second vault layout.

## Invariants every port must keep

- Every vault write is one `claude-obsidian.transaction.v1` bundle, applied with `--approved-plan-sha256`. Host Write/Edit never touches vault files.
- `.raw/` is create-only. No delete, rename or move.
- Web egress and any content sent to a cloud model needs explicit consent.
- Skill frontmatter is exactly `name` and `description`.
- `type:` stays the page vocabulary in `claude_obsidian/page_schema.py`. nvk's `type:`/`category:` usage is not adopted.
- Lint stays read-only. Fixes are proposed bundles.
- Session capture is never automatic.

## Decisions

| Topic | Decision |
|---|---|
| PDF extraction | Per-page router. Simple pages: pdftotext. Complex or scanned pages: Docling in `page_range` runs. Then local vision model (Ollama, e.g. `qwen3.6:35b-mlx`), then host Claude after consent, then an `ocr-needed` stub. Fallback if a tool is missing: pdftotext, then pypdf, then the stub. All tools optional, detected at runtime, never auto-installed. Core stays stdlib-only. |
| Session memory | Skip nvk's capture. Keep `hot.md` and the opt-in SessionStart hook. A user-requested raw or digest note goes through `save` (raw mode) or `wiki-ingest` of pasted text. |
| `retract` | Skipped. No delete in the write engine. |
| Hub, topics, archive, `project`, per-folder `_index.md`, dual links, `output/` folder | Skipped. |
| Name clash `checkpoint` | nvk's checkpoint becomes `handoff`. |

## Phases

### Phase 1, easy

- [x] PDF router in `wiki-ingest` (`claude_obsidian/pdf_extract.py`)
- [x] `wiki-lint` rules, report-only: C4 backlinks and ambiguous wikilinks, C4b/C18 provenance, C5 tag near-duplicates, C6 coverage, C13 alias table, C14/C15 freshness, `--fail-on`
- [x] `wiki-query` additions: `--list`, `--resume`, tag filter, prompt-injection guard, bounded search budget
- [x] `save` raw mode (replaces nvk `ll`)
- [x] `wiki` router: priority intent table and low-confidence numbered menu
- [x] Tests: defect fixture per lint rule
- [ ] Static byte budgets for skill text (not started; skill sizes are 7 to 11 KB)
- [x] Docs: README, install and compound guides, CHANGELOG, ATTRIBUTION (AGENTS.md needed no change, skill count is still 15)

### Phase 2, medium

- [ ] `refresh`: new create-only raw revision with `supersedes:`, `verified` set by a human only
- [ ] Librarian scoring (staleness, quality) as deterministic code
- [ ] `autoresearch`: credibility rubric, progress score and termination rules, thesis mode, resumable event log in `.vault-meta/`
- [ ] Privacy scanner and retention floor as a reusable egress gate

### Phase 3, optional

- [ ] Inventory and datasets as flat notes plus Obsidian Bases
- [ ] `output` as a `wiki-query` save mode
- [ ] `handoff` export to a repo's `docs/knowledge/`, with its own consent gate
- [ ] Deferred: ideas, bulk collection adapters (git, CSV first)
- [ ] Not planned: plan, assess

## Per-change checklist

Adding a skill or CLI command touches `config/capabilities.json`, the hardcoded skill counts in `tests/test_contracts.py` and `tests/test_setup_multi_agent.py`, the counts and tables in `README.md` and `AGENTS.md`, the routing table in `skills/wiki/SKILL.md`, and the CHANGELOG. Phase 1 adds no skills, so the counts stay at 15. Run `make test` before each commit.

## Attribution

Ported algorithms and text carry the nvk MIT notice in `ATTRIBUTION.md`. The `--retardmax` flag name is not adopted.

## Not yet implemented

Everything below is planned or deliberately left out. Check this list before assuming a feature exists.

### Planned, in order

| Phase | Item | Notes |
|---|---|---|
| 2 | `refresh` | Create-only raw revision with `supersedes:`. Web re-fetch needs consent. `verified` is set by a human only. |
| 2 | Librarian scoring | Deterministic staleness and quality scores, reported to `.vault-meta/` or `wiki/meta/`. Lint freshness then uses `verified`. |
| 2 | `autoresearch` upgrades | Credibility rubric, progress score and stop rules, gap scoring, thesis mode, resumable event log in `.vault-meta/`. Open decision: a `thesis` page type, or `question` pages tagged `thesis`. |
| 2 | Privacy scanner | Secrets, tokens, private keys, home paths, personal emails and transcript markers. Reports category, path and line only. Reusable before any egress. |
| 3 | Inventory and datasets | Flat notes plus Obsidian Bases views. |
| 3 | `output` | A `wiki-query` save mode. Home for outputs is undecided (`wiki/outputs/` or a comparison page). |
| 3 | `handoff` export | Renamed from nvk `checkpoint`. Writes a distilled document into a repo's `docs/knowledge/` with its own consent gate, the privacy scanner, a 20% retention floor and a dry-run default. |
| later | Static byte budgets | A test that caps skill text size. Skills are 7 to 11 KB today. |
| later | `verified` in freshness | Lint uses `updated` until `refresh` lands. |

### Deferred

- Ideas pipeline (capture, shape, promote). Needs inventory first. nvk's `project` step moves files, so it needs a redesign.
- Bulk collection adapters. Git repos and CSV first (no egress). MediaWiki and Wayback need the network.
- Local vision model as a measured default for PDFs. The Ollama path is untested against a real server, and no model is hardcoded.

### Not planned

- `retract`. The write engine has no delete.
- nvk's session capture, feedback candidates, hub and topic registry, `archive`, `project`, per-folder `_index.md`, dual links, and the `output/` folder layout. They conflict with the fork's single-vault, transaction-first design.
- `plan` and `assess`. Any LLM can draft plans, and `assess` overlaps `autoresearch`.
- Pi and DS4 launchers, live benchmark harness, promptfoo router evals.

### Known gaps and unverified

- Docling's `--page-range` flag and whether its OCR backend can download models when given `--artifacts-path` are unverified. Docling is not installed on the dev machine.
- The Ollama vision call has never run against a real server.
- EPUB text extraction does not exist. PDF text extraction is opt-in per capture.
- Claude Desktop chat and Cowork are unverified. The skills need the local CLI and a vault folder.
- `examples/sample-vault` has 3 `missing_sources` lint suggestions.
- Forced `--pdf-engine` (not `auto`) that fails on one PDF aborts the batch.
