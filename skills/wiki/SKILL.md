---
name: wiki
description: "Initialize, adopt, and route work for a separate Obsidian knowledge vault through the portable claude-obsidian core. Use for vault setup, scaffolding, workspace selection, cross-project configuration, or choosing the correct wiki sub-skill. Triggers: /wiki, set up wiki, scaffold vault, create knowledge base, adopt this vault, Obsidian vault, second brain setup, persistent wiki."
---

# Wiki orchestration

Treat the installed product as code and the selected user vault as data. Never use
the plugin/product root as a vault, even when the current directory happens to be
the product checkout.

Resolve the portable core from this skill's installation and invoke it by absolute
path:

```bash
CORE=/absolute/product/root/scripts/claude-obsidian.py
python3 "$CORE" --help
```

Resolve a vault in this order: explicit `--vault`,
`CLAUDE_OBSIDIAN_VAULT`, the nearest `.claude-obsidian.json`, then an
unambiguous initialized vault at or above the current directory. Fail closed when
selection is missing or ambiguous.

Baseline setup requires no network egress. Do not fetch templates, plugins, or
remote content unless the user separately approves the destinations and budget.

## Set up a vault

Use the deterministic setup commands. Both are dry-run by default.

For a new, separate vault:

```bash
python3 "$CORE" init /absolute/path/to/vault \
  --generated-at <ISO-UTC> --operation-id init-reviewed
python3 "$CORE" init /absolute/path/to/vault \
  --generated-at <ISO-UTC> --operation-id init-reviewed \
  --approved-plan-sha256 <reviewed-sha256> --apply
```

For an existing Obsidian vault:

```bash
python3 "$CORE" adopt /absolute/path/to/vault \
  --generated-at <ISO-UTC> --operation-id adopt-reviewed
python3 "$CORE" adopt /absolute/path/to/vault \
  --generated-at <ISO-UTC> --operation-id adopt-reviewed \
  --approved-plan-sha256 <reviewed-sha256> --apply
```

Before `--apply`, show the selected path and changed-path preview, then pass
the emitted `approved_plan_sha256` unchanged. Do not use
`--force` unless the user has reviewed the conflicts and explicitly approved
replacement. Setup is non-destructive by default and creates no upstream Git
remote.

If the user asks for a domain-specific scaffold, establish the baseline first,
then read [modes.md](references/modes.md). Draft the additional pages and
configuration as one operation-level transaction. Never mutate vault files with
host Write/Edit tools or an Obsidian transport.

## Route operations

Route the user's intent without silently broadening it. Check rows top-down;
the first row whose signals match wins.

| # | Intent | Signals | Skill |
|---|---|---|---|
| 1 | Set up or adopt a vault | set up, scaffold, init, adopt | this skill |
| 2 | Ingest supplied sources | pasted source, inbox or `.raw/` path, approved URL, "ingest" | `wiki-ingest` |
| 3 | Keep conversation text verbatim | "save this verbatim", "raw note of this chat" | `save`, raw mode |
| 4 | Save a specific conversation result | "save this", "file this answer", "keep this insight" | `save` |
| 5 | Resume recent work | "where was I", "catch me up", "resume" | `wiki-query --resume` |
| 6 | List matching pages | "list pages about", "what notes cover" | `wiki-query --list` |
| 7 | Answer from existing vault knowledge | question naming the wiki as evidence | `wiki-query` |
| 8 | Research the public web under a budget | research, deep dive, investigate | `autoresearch` |
| 9 | Check vault health | lint, health check, dead links, orphans | `wiki-lint` |
| 10 | Draft a cited glossary or consolidate overlapping notes | glossary, merge, consolidate | `wiki-ingest`, with an explicitly reviewed scope |
| 11 | Roll up log entries | fold, roll up the log | `wiki-fold` |
| 12 | Work with a canvas | canvas, board | `canvas` |

When one row clearly matches, name the chosen skill and proceed. When the
request fits two or more rows about equally, or only weakly fits one, do not
guess. Show a numbered menu of the two or three closest rows, each with its
skill and whether it reads or writes the vault, and wait for the user's
choice. "Add this to the wiki" (save or ingest) and "look into X" (query or
research) are typical cases. An ordinary question that does not name the vault
routes nowhere; answer it normally.

Query is read-only. Persistence from a query must be an explicit, separately
scoped Save operation. Never capture a transcript or update the hot cache merely
because a session ended.

## Mutation contract

Read [operation-transactions.md](references/operation-transactions.md) before
any custom scaffold or mutation. One logical operation must produce one inspected
and recoverable `claude-obsidian.transaction.v1` bundle. Parallel agents may
return drafts and evidence only; the orchestrator merges them and applies once.
Every canonical page create or removal includes an active index or MOC update
in that bundle; update the overview only when the stable high-level picture
changed. Raw source payloads are create-only. There are no automatic commits.

Use [provenance.md](references/provenance.md) when initializing or changing
source and claim ledgers. Unsupported evidence stays unsupported; never invent a
source, quote, date, locator, or confidence.

After a successful apply, report the operation ID and exact changed paths. If the
user explicitly wants a Git checkpoint, run it separately:

```bash
python3 "$CORE" checkpoint OPERATION_ID --vault /absolute/path/to/vault
```

On a conflict, re-read and rebuild. On interruption, use `transaction recover`.
Reuse an operation ID only with the identical bundle.

## Installation context

Read [install-modes.md](references/install-modes.md) when installation or host
behavior matters. Hooks are optional adapters; portable behavior lives in the
core and skills.

## Conditional references

Read only the reference needed for the current request:

- [frontmatter.md](references/frontmatter.md) when defining or adopting a
  property schema;
- [css-snippets.md](references/css-snippets.md) for requested Obsidian visual
  customization;
- [git-setup.md](references/git-setup.md) for explicit local Git or checkpoint
  setup;
- [plugins.md](references/plugins.md) when evaluating optional Obsidian
  integrations;
- [mcp-setup.md](references/mcp-setup.md) when the user asks to evaluate an
  external read transport;
- [rest-api.md](references/rest-api.md) only when the user explicitly has or
  requests the Local REST API adapter;
- [dataview.md](references/dataview.md) for an existing optional Dataview setup;
- [knowledge-recipes.md](references/knowledge-recipes.md) for cited glossary or
  consolidation work;
- [coordination.md](references/coordination.md) for external editors or multiple
  machines;
- [native-conformance.md](../../docs/native-conformance.md) for versioned native
  acceptance evidence;
- [capacity-and-recovery.md](../../docs/capacity-and-recovery.md) for size limits
  or recoverable legacy compaction;
- [upstream-references.md](../../docs/upstream-references.md) when reconciling
  pinned external syntax or design references.
- [model-guidance.md](references/model-guidance.md) when evaluating a model,
  changing a generation adapter, or validating host-specific prompting.

## Think, verify, grow

Before applying, pause once: observe existing state, verify the vault selection
and evidence, then choose the smallest reversible operation that satisfies the
request. Afterward, report uncertainty and the next useful improvement without
performing it automatically.
