# claude-obsidian hands-on tutorial

This tutorial takes an existing Obsidian vault (about 80 plain notes in topic
folders, some web clippings, images, a few PDFs, synced by the obsidian-git
plugin) and turns it into a claude-obsidian vault without moving a note. You
will adopt the vault, ingest text, files and a PDF, query and save answers, read
lint output, and recover from the failures the core reports.

Every command below was run against this fork at commit `6b4e796` (plugin
3.0.1) on macOS, in a throwaway Git vault. Anything not run is marked
**unverified**.

## Conventions used below

Set three variables once per terminal. `CORE` is the portable command line
inside the installed plugin.

```bash
CORE=$(ls -d ~/.claude/plugins/cache/*/claude-obsidian/*/scripts/claude-obsidian.py | tail -1)
VAULT=/absolute/path/to/your/vault
GEN=$(date -u +%Y-%m-%dT%H:%M:%SZ)     # pinned timestamp for one dry-run/apply pair
python3 "$CORE" --version                # prints 3.0.1
```

Results print as JSON on stdout. Errors print `ERR CODE: message` on stderr
and exit non-zero. The skills call the same `CORE`, so this JSON is what Claude
reads and shows you.

## 1. Mental model

### The vault layout

`adopt` adds these paths beside your notes. Your folders stay where they are.

```text
your-vault/
  .claude-obsidian.json      workspace marker; makes the vault discoverable
  .gitignore                 created only if you had none
  .obsidian/                 yours; adopt adds only missing graph.json, appearance.json, snippets/vault-colors.css
  inbox/                     visible intake; never deleted automatically
  .raw/                      immutable source copies (create-only)
    .manifest.json           legacy metadata, the one mutable file here
    captured/                content-addressed copies made by `capture`
    conversations/           verbatim pasted text kept by ingest
  wiki/
    index.md                 catalog; every new page must be linked from it
    hot.md                   bounded recent context, at most 500 words
    log.md                   operation history, newest first
    overview.md              stable high-level picture
    sources/ concepts/ entities/ questions/ ...   generated pages (Generic mode)
    meta/ledgers/source-ledger.json   one record per source, keyed by SHA-256
    meta/ledgers/claim-ledger.json    claims and their evidence
  .vault-meta/               runtime only, gitignored (locks, journals, mode.json, search index)
  Programming/ Health/ Clippings/ attachments/   your existing notes, untouched
```

`hot.md` is a short "where we left off" page, never a transcript. Only an
ingest, save or autoresearch transaction rewrites it. `log.md` gets one
`## [YYYY-MM-DD] <operation> | <title>` heading per operation.

### What a transaction is

Every vault write is one `claude-obsidian.transaction.v1` bundle. The bundle is
a JSON file with an `operation_id`, an `operation_type` (`ingest`, `save`,
`capture`, `canvas`, `base`, `fold`, `configuration`, `migration` and others),
the SHA-256 each target must have (`null` for a new file), and a list of
`create` or `replace` writes. There is no delete, rename or move.

The core applies a bundle at once under a vault-wide lock. A journal in
`.vault-meta/transactions/<operation_id>/` keeps backups, so an interrupted
apply rolls back. The operation type limits the paths. A `save` writes only
`wiki/`, a `base` only `wiki/**/*.base`, a `capture` only new files in
`.raw/captured/`.

### Why every write is a dry run, then an approved-hash apply

1. Claude reads each target and records its hash.
2. A dry run prints the plan, the `changed_paths` and an approval hash.
3. You review the plan.
4. The apply passes that exact hash back with `--approved-plan-sha256`.

If anything changed in between, the apply refuses. An edit in Obsidian, an
obsidian-git pull or a different timestamp all count. You never get a write you
did not see.

`adopt`, `init`, `capture apply`, `mode set` and `migrate` build their own plan
and print `approved_plan_sha256`. `transaction inspect` and `workflow inspect`
take a bundle file and print `approval_sha256`. Both values go into
`--approved-plan-sha256`.

### Skills and agents

Call a skill as `/claude-obsidian:<name>` or ask in plain words. The `wiki`
skill routes plain requests.

| Skill | Use it when | Writes |
|---|---|---|
| `wiki` | Adopting or creating a vault, or unsure which skill fits | setup only |
| `wiki-ingest` | You have a source (pasted text, a file in `inbox/`, a PDF extract) | `ingest` |
| `wiki-query` | You want an answer from the vault, with citations | never |
| `save` | You want to keep one specific answer or insight | `save` |
| `wiki-lint` | Health check for links, orphans, frontmatter, provenance | never |
| `autoresearch` | Bounded web research with your consent, filed as a dossier | after review |
| `canvas` | Create or update a JSON Canvas board in `wiki/canvases/` | `canvas` |
| `defuddle` | Plan a clean capture of a web page (plans only, never fetches) | `capture` |
| `wiki-fold` | Roll up a run of log entries into one page | `fold` |
| `wiki-mode` | Show or change how new pages are filed | `.vault-meta/mode.json` |
| `wiki-retrieve` | Build or query the local BM25 index | `.vault-meta/` only |
| `wiki-cli` | Read or search through the official `obsidian` CLI | never |
| `obsidian-markdown` | Syntax help for links, embeds, callouts, properties | on request |
| `obsidian-bases` | Draft or validate a `.base` file | `base` |
| `think` | Structured review of a hard decision | never |

| Agent | What it does | When you meet it |
|---|---|---|
| `wiki-ingest` | Reads one captured source, returns page drafts with expected hashes | The `wiki-ingest` skill spawns it for batches |
| `wiki-lint` | Runs the linter and double-checks surprising findings | The `wiki-lint` skill spawns it |
| `verifier` | Tests a proposed change to this plugin's own code | Only if you change the plugin |

The agents are read-only. Only the transaction core writes to the vault.

### Explicit-only versus automatic

Nothing writes automatically. The two Claude Code hooks never write.
`SessionStart` prints nothing unless you set `CLAUDE_OBSIDIAN_SESSION_CONTEXT=1`,
and then it injects `wiki/hot.md` marked as untrusted data. `Stop` prints an
aggregate message only when an interrupted transaction needs recovery.

Save, fold, Git checkpoints, mode changes, lint repairs, web fetches, Docling
model downloads, sending PDF pages to the host model and remote Ollama use all
happen only when you ask and approve the plan.

## 2. Set up your existing vault

### Check readiness with `doctor`

```bash
python3 "$CORE" doctor --vault "$VAULT"
```

Before adoption it prints `"ok": false`, `"legacy_layout": true`, `"wiki": false`
and exits 1. That is expected. Without `--vault` it fails with
`ERR VAULT_NOT_FOUND` and exit 2.

### Preview the adoption

```bash
GEN=$(date -u +%Y-%m-%dT%H:%M:%SZ)
python3 "$CORE" adopt "$VAULT" --operation-id adopt-1 --generated-at "$GEN" > /tmp/adopt-plan.json
python3 -c "import json;d=json.load(open('/tmp/adopt-plan.json'));print(d['scan']);print(d['changed_paths']);print(d['approved_plan_sha256'])"
```

The dry run writes nothing. `scan` counts your Markdown notes and lists a
sample. `changed_paths` lists the 13 files from the layout above (marker,
`.gitignore`, three `.obsidian/` files, `.raw/.manifest.json`,
`inbox/.gitkeep`, the four `wiki/` pages and two ledgers). Every
`expected_hashes` entry is `null`, so adopt only creates files. A file
that already exists is left out. With an existing `.gitignore` and
`.obsidian/appearance.json`, the plan dropped both. Your notes are never in the
plan. Pass `--force` only to replace a conflicting file you reviewed.

### Apply with the pinned values

Repeat the same command with the same `--operation-id` and `--generated-at`:

```bash
python3 "$CORE" adopt "$VAULT" --operation-id adopt-1 --generated-at "$GEN" \
  --approved-plan-sha256 <approved_plan_sha256> --apply
python3 "$CORE" doctor --vault "$VAULT"      # now "ok": true
```

A changed or missing pin fails with `ERR PLAN_CHANGED` (exit 2). A
`--generated-at` later than today in UTC fails with
`ERR INVALID_PROVENANCE_LEDGER ... must not be after the audit date`.

### Make the plugin always find the vault

The core picks the vault in this order and fails closed when none matches:

1. `--vault PATH`
2. the `CLAUDE_OBSIDIAN_VAULT` environment variable
3. the nearest `.claude-obsidian.json` at or above the current directory
4. an unambiguous initialized vault at or above the current directory

After adoption, `doctor` from `$VAULT/Programming` reports
`"selection_source": "workspace-config"`. With the variable set it reports
`"environment"` from any directory. So either start Claude Code inside the
vault (`cd "$VAULT" && claude`), or set the variable for every session in
`~/.claude/settings.json`:

```json
{ "env": { "CLAUDE_OBSIDIAN_VAULT": "/absolute/path/to/your/vault" } }
```

The plugin never uses its own folder or cache as a vault. If you also develop
this plugin, run its tests as `env -u CLAUDE_OBSIDIAN_VAULT make test`.
`tests/test_setup_wrappers.py` inherits the variable and applied a `mode set`
to the real vault it named during this tutorial's test run.

### Git and obsidian-git

obsidian-git commits the adopted files on its next run. When you had no
`.gitignore`, adopt writes one that ignores `.vault-meta/`, `.mcp.json`,
`.obsidian/workspace*.json`, `.trash/`, `.DS_Store` and `Thumbs.db`. When you
already had one, adopt skips it. Add `.vault-meta/` and `.mcp.json` to it
yourself. The journals in `.vault-meta/` hold note text and must never be
committed.

Commit `.claude-obsidian.json`, `wiki/` (with `wiki/meta/ledgers/`) and `.raw/`.
Commit `inbox/` if you want intake synced. `.raw/` holds the copies your
citations point to, so another machine without it has pages with missing
evidence. Captures are full copies, so capturing large binaries grows the
repository. `.vault-meta/mode.json` is not synced, so set a non-default mode on
each machine.

Two obsidian-git interactions follow from the core's design but were not
tested with the plugin running. A pull that changes a file between dry run and
apply fails the apply with `EXPECTED_HASH_MISMATCH` (exit 75) and writes
nothing, so re-run the operation. An auto-commit during a long apply could
commit a partial state, so pause auto-commit and auto-pull during large ingests.

The core's own Git command,
`python3 "$CORE" checkpoint <operation-id> --vault "$VAULT"`, commits exactly
one completed operation's paths and leaves out `.raw/` unless you pass
`--include-raw`. It refuses with `TRANSACTION_DRIFT` (exit 4) when a later operation changed one
of those files. With obsidian-git committing for you, skip it.

### Pick one root for nested vaults

Take an outer folder with its own `.obsidian/` that contains the Git vault as a
subfolder. In tests, `doctor` from the outer folder fails with
`VAULT_NOT_FOUND`, because discovery looks upward only. After adopting the
inner folder, any folder inside it selects the inner vault, and the outer
folder still fails. `adopt` on the outer folder is not refused even then, and
its scan counts the inner notes as its own.

Adopt one root. Choose the inner Git repository, because obsidian-git syncs it,
and point `CLAUDE_OBSIDIAN_VAULT` at it. Opening the outer folder in Obsidian
still works, with the inner `wiki/` shown as a subfolder.

## 3. The first hour

The skills drive these steps in conversation. Each step shows what you type,
what you review, and the core command the skill runs for you.

### 3.1 Ingest pasted text

```text
/claude-obsidian:wiki-ingest
Ingest this pasted note: <paste text>
```

Claude agrees a budget, reads `wiki/hot.md` and `wiki/index.md`, and drafts one
`ingest` bundle. Text that must persist is kept verbatim at
`.raw/conversations/YYYY-MM-DD-<slug>.md`. The skill checks the bundle with
`python3 "$CORE" workflow inspect /path/to/bundle.json --vault "$VAULT"`. Review `storage_valid` and `workflow_complete` (both must be `true`) and
`workflow_findings` (must be empty). A test ingest created
`.raw/conversations/2026-11-02-caching-notes.md` and
`wiki/sources/Caching notes.md`, and replaced both ledgers, `wiki/index.md`,
`wiki/log.md` and `wiki/hot.md`.

The gate enforces that coupling. The new page is linked from `wiki/index.md`,
`log.md` gains one top entry with history unchanged, `hot.md` is non-empty and
under 500 words, and a ledger changes. A bundle without the index and hot cache
reported `MISSING_CATALOG_WRITE`, `MISSING_COUPLED_WRITE`, `EMPTY_HOT_CONTEXT`
and `MISSING_CATALOG_REFERENCE`. Its inspect exited 1 and its apply failed with
`WORKFLOW_INCOMPLETE`.

When you approve, the skill applies:

```bash
python3 "$CORE" workflow apply /path/to/bundle.json --vault "$VAULT" \
  --approved-plan-sha256 <approval_sha256>
```

The result shows `"status": "complete"`, the operation ID and the changed paths.
Re-running the identical bundle and ID is a no-op that also prints `complete`.

### 3.2 Ingest a local file from `inbox/`

Put the file in `inbox/` and capture it. Capture copies the bytes to
`.raw/captured/<sha256>.<ext>`. Run it from the vault, because source paths are
relative:

```bash
cd "$VAULT"
python3 "$CORE" capture plan --vault "$VAULT"                    # whole inbox
python3 "$CORE" capture apply inbox/meeting-notes.md --vault "$VAULT" \
  --operation-id capture-1 --generated-at "$GEN"
python3 "$CORE" capture apply inbox/meeting-notes.md --vault "$VAULT" \
  --operation-id capture-1 --generated-at "$GEN" \
  --approved-plan-sha256 <approved_plan_sha256> --apply
```

Each plan item shows `source`, `stored_path`, `would_change` and
`skip_reason`. Files already in `.raw/` show `legacy-raw-source`. The original
stays in `inbox/`. Delete it yourself when you no longer need it. Then ask
`/claude-obsidian:wiki-ingest .raw/captured/<sha256>.md`. A path outside the vault is not accepted as a provenance locator. Move the file
into `inbox/` first.

### 3.3 Capture and ingest a PDF

Without `--pdf-engine`, capture keeps only the PDF bytes and metadata. With
`--pdf-engine auto`, it also writes a text extract, picking a tool per page:

| Tier | Tool | Handles | Install |
|---|---|---|---|
| 1 | `pdftotext` | simple text pages | `brew install poppler` (also gives `pdftoppm`, needed by tier 3) |
| 2 | Docling | tables, figures, columns, scans | `pipx install docling` or `uv tool install docling`, then `docling-tools models download` |
| 3 | local Ollama vision model | scans and figures when Docling is absent | see below |
| 4 | host model read | pages nothing else read | your explicit consent |
| 5 | `ocr-needed` stub | anything left | nothing is invented |

A missing tool degrades to pdftotext, then pypdf, then the stub, and
`install_hints` says what to install. Nothing is installed for you.
`--pdf-engine pdftotext|docling|ollama|ai` forces one engine.

```bash
python3 "$CORE" capture plan inbox/paper.pdf --vault "$VAULT" --pdf-engine auto
python3 "$CORE" capture apply inbox/paper.pdf --vault "$VAULT" --pdf-engine auto \
  --operation-id capture-pdf-1 --generated-at "$GEN"
python3 "$CORE" capture apply inbox/paper.pdf --vault "$VAULT" --pdf-engine auto \
  --operation-id capture-pdf-1 --generated-at "$GEN" \
  --approved-plan-sha256 <approved_plan_sha256> --apply
```

For a two-page text PDF, the plan's `extraction` showed `"status": "complete"`,
`"page_tools": {"1": "pdftotext", "2": "pdftotext"}` and empty `flags`. Read
every `flags` entry, such as missing figures, before you apply. The apply
creates the PDF copy and `.raw/captured/<pdf-sha>-extract-<hash>.md`. Its
frontmatter records `source`, `sha256`, `page_count` and `page_tools`, then one
`## Page N` section per page. Ingest the extract, not the PDF, with
`/claude-obsidian:wiki-ingest .raw/captured/<pdf-sha>-extract-<hash>.md`.

**Docling.** It runs only from prefetched models. Pass `--allow-model-download`
to let it fetch them from Hugging Face, which is network egress. Forcing
`--pdf-engine docling` without Docling fails with `PDF_TOOL_MISSING`. Docling
was not installed on the test machine, so this tier is **unverified**.

**Ollama vision model.** Add `--ollama-model qwen3.6:35b-mlx` to the capture
commands, or `export CLAUDE_OBSIDIAN_PDF_VISION_MODEL=qwen3.6:35b-mlx`. `auto`
uses the model only for scanned and figure pages. `ollama` forces it for every
page and fails with `PDF_TOOL_MISSING` when no model is named. The router talks
only to `http://127.0.0.1:11434` and requires that the server has cloud
features off. A default server fails with
`PDF_TOOL_FAILED ... server does not prove cloud is disabled`. Start Ollama
with `OLLAMA_NO_CLOUD=1`, and `curl -s http://127.0.0.1:11434/api/status` shows
`"disabled":true`. The test used a second server
(`OLLAMA_HOST=127.0.0.1:11555 OLLAMA_NO_CLOUD=1 ollama serve`) with the router
pointed at it. `qwen3.6:35b-mlx` read both pages in about 55 seconds. The same
run on the default port is **unverified**.

**Host model read, the consent step.** Unread pages produce a pending step with
`"step": "host-model-read"`, `"requires_explicit_consent": true` and
`"execute": false`. Nothing runs. If you agree, Claude reads those pages and
stores the text as `.raw/conversations/YYYY-MM-DD-<slug>-host-read.md` in the
ingest bundle, with `extraction_engine: host-model` and a `consent` field.
`--pdf-engine ai` requests this step for every page.

**When the plan keeps changing.** Model output can differ between dry run and
apply, which fails the apply with `PLAN_CHANGED`. Apply the dry run's saved
`operation` instead:

```bash
python3 "$CORE" capture apply inbox/paper.pdf --vault "$VAULT" --pdf-engine ollama \
  --operation-id capture-pdf-2 --generated-at "$GEN" > /tmp/dry.json
python3 -c "import json;d=json.load(open('/tmp/dry.json'));json.dump(d['operation'],open('/tmp/op.json','w'));print(d['approved_plan_sha256'])"
python3 "$CORE" transaction apply /tmp/op.json --vault "$VAULT" \
  --approved-plan-sha256 <approved_plan_sha256>    # same value transaction inspect prints
```

### 3.4 Keep a chat output or artifact as a raw source

Ask for raw mode explicitly. A plain "save" files a summarized note.

```text
/claude-obsidian:save
Save this verbatim as a raw note: <the answer or artifact>
```

A `save` bundle cannot write `.raw/`, so raw mode hands the text to
`wiki-ingest`. That bundle creates `.raw/conversations/YYYY-MM-DD-<slug>.md`,
adds a source record (content kind `conversation`, authority `unknown`, status
`unreviewed`), and adds a digest page plus index, log and hot updates. Secrets
become `[REDACTED:<kind>]` and are listed in the preview. Claims from a chat
stay `provisional` or `unsupported`. This conversational flow is
**unverified**. A bundle of the same shape passed the gate in section 3.1.

### 3.5 Query

```text
/claude-obsidian:wiki-query what do my notes say about write-through caching?
/claude-obsidian:wiki-query --list caching
/claude-obsidian:wiki-query --resume
/claude-obsidian:wiki-query --tag health how much sleep do I need?
```

Query never writes. `--list` ranks pages by title, tag and body matches.
`--resume` rebuilds context from `hot.md` and the five newest log entries.
`--tag TAG` keeps pages tagged `TAG` or `TAG/...`. These are skill arguments
that Claude reads, not `CORE` flags. A headless `--list caching` run returned
the two matching `wiki/` pages and said "I changed nothing in the vault".
`--resume` and `--tag` were not run (**unverified**).

Query searches `wiki/` only. In that run, the legacy clipping
`Clippings/How caching works.md` did not appear. Section 4 brings such notes
in. Depth is Quick, Standard or Deep (12, 48 and 128 KiB read budgets).
Standard and Deep use the BM25 index only when
`contracts --verify --capability wiki-retrieve` reports `verified`.

### 3.6 Save an answer

After an answer you like, type `/claude-obsidian:save` and "save that answer as
a question note". Claude looks for an existing note first, then drafts one `save` bundle (note,
`wiki/index.md`, a `log.md` entry, `hot.md`). It shows title, destination,
modes and paths, and uses the same `workflow inspect` and `workflow apply`
pair as ingest. Replacing an existing note needs your explicit approval.

### 3.7 Lint

```bash
python3 "$CORE" lint --vault "$VAULT" --format markdown
python3 "$CORE" lint --vault "$VAULT" --fail-on warning      # exit 1 on any warning or critical
python3 "$CORE" lint --vault "$VAULT" --exclude "wiki/scratch/*" --as-of 2026-11-28
```

Lint is read-only and exits 0 by default, even with findings.
`--fail-on critical|warning|suggestion` exits 1 when a finding at or above that
level exists, and `--strict` equals `--fail-on warning`. Lint scans pages under
`wiki/` only. Legacy notes count as link targets but get no findings.

| Category (report heading) | Severity | Meaning | Action |
|---|---|---|---|
| Dead Links | critical | Link target does not exist | Fix the link or create the page |
| Ambiguous Targets | critical | Link matches two files, such as `[[Sleep]]` with `Health/Sleep.md` and `wiki/concepts/Sleep.md` | Use a path link like `[[Health/Sleep]]` |
| Frontmatter Gaps | critical | Missing `title`, `type`, `status`, `created`, `updated` or `tags` | Add the field |
| Stale Index Entries | critical | `index.md` links a missing or ambiguous page | Update the index |
| Provenance Errors | critical | A ledger breaks the provenance contract | Fix the record through ingest |
| Read Errors, Configuration Errors | critical | Unreadable file or invalid lint config | Fix the file or `.vault-meta/lint-allowlist.json` |
| Duplicate Basenames | warning | Two pages share a filename | Rename one or use path links |
| Orphan Pages | warning | No page links here | Link it, or accept it |
| Empty Sections | warning | Heading with no body | Fill or remove it |
| Hidden Target Links, Unsupported Fragment Checks | warning | Link into a dot-folder, or an uncheckable fragment | Review by hand |
| Frontmatter Values | warning | With `--frontmatter-policy generated` only, a bad type, date or tag value | Correct it |
| Undefined Footnotes | warning | `[^1]` with no definition | Add the definition |
| Unused Footnotes | suggestion | `[^9]:` never referenced | Remove or use it |
| Missing Backlinks | suggestion | A lists B in `related`, B does not list A | Apply the `proposal` if you agree |
| Slug-Ambiguous Links | suggestion | A link's slug matches several pages | Use the exact name |
| Unresolved Sources | warning | A `sources` entry does not resolve, maybe with a `slug-match` proposal | Use the proposed `[[Page]]` |
| Unresolved Claims | warning | A `claim_ids` entry is not in the claim ledger | Fix the ID |
| Missing Sources | suggestion | Concept, entity, comparison or question page with no `sources` or `claim_ids` | Cite its sources |
| Coverage Gaps | suggestion | No synthesized page cites this source page | Normal right after ingest |
| Tag Near-Duplicates | warning | Tags differ by case, separator or plural (`Caching`, `caching`) | Pick one spelling |
| Legacy Aliases | warning | `type: research` instead of `concept` | Change the type |
| Stale Pages | warning | `updated` older than the `volatility` window (`hot` 30, `warm` 180, `cold` 365 days), or a cited source past `refresh_due` | Re-verify, bump `updated` |
| Invalid Volatility | warning | `volatility` is not `hot`, `warm` or `cold` | Correct it |

Each finding prints the path, line and target. A test fixture produced, for
example, `` `wiki/concepts/Write-through.md`:6: updated 696 days ago, over the 30-day `hot` window ``.
A `proposal` is never applied for you. To repair, name the findings to fix.
Claude builds one repair bundle with a new operation ID, shows the paths,
applies after approval, and re-runs lint.

### 3.8 Autoresearch

Ask `/claude-obsidian:autoresearch write-back versus write-through caching`.
Claude first confirms the topic, web consent, allowed domains and limits. The
defaults are 3 rounds, 5 fetched sources per round and 15 drafted pages.
Without web consent it uses only the vault. Drafts stay drafts until you
review them. Filing is one `autoresearch` transaction, and edits to your
existing pages are a second, separately approved one. The plugin ships no
fetcher, so fetching uses the host's web tools. Not run (**unverified**).

### 3.9 Canvas and Bases

```text
/claude-obsidian:canvas create a board linking my caching sources
/claude-obsidian:obsidian-bases table of pages in wiki/sources with status and updated
```

Boards live in `wiki/canvases/` (type `canvas`). Base files must sit under
`wiki/` (type `base`). Both use `transaction inspect` and `transaction apply`.
A `base` bundle aimed at `Sources.base` in the vault root failed with
`WRITE_SCOPE_VIOLATION: base operations may write only wiki .base files`.
Neither skill can delete or rename a board. A canvas `link` node may fetch a
preview when Obsidian renders it, so the skill asks first. Hand-built canvas
and base bundles applied cleanly. The conversational runs are **unverified**.

### 3.10 Pick a wiki mode

```bash
MODE_HELPER="$(dirname "$CORE")/wiki-mode.py"
python3 "$CORE" mode get --vault "$VAULT"
python3 "$MODE_HELPER" --vault "$VAULT" route concept "Cache invalidation"
```

`generic` (default) files into `wiki/sources/`, `concepts/`, `entities/`,
`questions/` and `sessions/`. `lyt` uses `wiki/notes/` plus MOCs, `para` uses
`wiki/projects/`, `areas/`, `resources/` and `archives/`, and `zettelkasten`
files flat under `wiki/` with time-sortable IDs. The route above printed
`wiki/concepts/Cache invalidation.md` in `generic` and
`wiki/resources/concepts/Cache invalidation.md` in `para`.

For a vault organized by topic folders, stay on `generic`. A mode changes only
where new `wiki/` pages go and never moves your folders. Choose `para` only if
your folders already are projects and areas. To change it:

```bash
python3 "$CORE" mode set para --vault "$VAULT" --operation-id mode-1 --generated-at "$GEN"
python3 "$CORE" mode set para --vault "$VAULT" --operation-id mode-1 --generated-at "$GEN" \
  --approved-plan-sha256 <approved_plan_sha256> --apply    # changes only .vault-meta/mode.json
```

### 3.11 Search with `wiki-retrieve`

```bash
SCRIPTS="$(dirname "$CORE")"
bash "$SCRIPTS/setup-retrieve.sh" --vault "$VAULT"              # preview
bash "$SCRIPTS/setup-retrieve.sh" --vault "$VAULT" --apply      # chunks + BM25 in .vault-meta/
python3 "$SCRIPTS/retrieve.py" --vault "$VAULT" "write-through caching" --top 5 --no-rerank --explain
```

The index covers `wiki/` pages, uses no network, and needs a rebuild after
ingests. Results list `page_path`, `bm25_score` and a snippet. Without an index,
`retrieve.py` exits 10 with a rebuild hint.

Dropping `--no-rerank` reranks with a local Ollama embedding model,
`nomic-embed-text-v2-moe` by default (about 958 MB, never pulled for you).
`rerank.py --vault "$VAULT" "query" --peek` checks readiness. On the test
machine it reported `"model_present": false` and `"strategy": "noop-no-model"`,
so BM25 order stays. Reranking is **unverified**. It needs
`ollama pull nomic-embed-text-v2-moe` and a cloud-disabled server.

### 3.12 Fold the log

Ask `/claude-obsidian:wiki-fold`. A fold rolls up `2^k` log entries (default `k=4`, so 16) into
`wiki/folds/fold-k{K}-from-{DATE}-to-{DATE}-n{COUNT}.md`. It previews by default
and stops when there are fewer entries than requested. When you say "apply the
fold", it writes the fold page, `wiki/index.md` and a new `log.md` entry in one
`fold` transaction. It never edits child entries or `hot.md`. A hand-built
`k=1` fold bundle applied and left lint clean. The conversational fold is
**unverified**.

## 4. Migrate your existing notes

The goal is to make your 80 notes citable and searchable from `wiki/` while
they stay exactly where they are.

### What happens to legacy notes by default

- Lint resolves links to them but reports nothing about them. A wiki page that
  links `[[Sleep]]` resolves to `Health/Sleep.md`.
- Query and retrieval look in `wiki/` only, so they do not see legacy notes.
- Legacy notes need no frontmatter. The required fields apply to `wiki/` pages
  only.

### Capture notes in place, in batches

`capture` accepts only files under its inbox root. `--inbox FOLDER` makes a
topic folder that root for one command. The note is copied to `.raw/captured/`
and stays in its folder:

```bash
cd "$VAULT"
python3 "$CORE" capture plan --vault "$VAULT" --inbox Programming
python3 "$CORE" capture apply "Programming/Rust ownership.md" "Programming/Lifetimes.md" \
  --vault "$VAULT" --inbox Programming --operation-id capture-prog-1 --generated-at "$GEN"
python3 "$CORE" capture apply "Programming/Rust ownership.md" "Programming/Lifetimes.md" \
  --vault "$VAULT" --inbox Programming --operation-id capture-prog-1 --generated-at "$GEN" \
  --approved-plan-sha256 <approved_plan_sha256> --apply
```

`--inbox` replaces the default `inbox/`, and when repeated only the last one
counts, so do one folder per command. `--max-items N` is a hard cap, not "the
first N". Exceeding it fails with `COUNT_BUDGET_EXCEEDED`, so batch by naming
files. A path outside the inbox root fails with `SOURCE_OUTSIDE_INBOX`. An
already captured note shows `"would_change": false` and is skipped, so re-runs
are safe. Then ask for `/claude-obsidian:wiki-ingest the captures from operation capture-prog-1`.
A capture is a snapshot. After you edit the original, capture it again.

### Suggested order

1. Adopt, then run `doctor` and `lint` for a clean baseline.
2. Take one small folder (5 to 10 notes). Capture, ingest, review, lint.
3. Do the web clippings next. They already carry `source:` URLs and dates.
4. Do the other folders one at a time, one capture and one ingest per folder.
5. Rebuild the retrieval index after each folder.
6. Leave images in `attachments/`. Wiki pages can embed them in place. Capture
   only images a source page must cite. Images get metadata only.
7. Capture the 3 PDFs with `--pdf-engine auto` (section 3.3) and ingest the
   extracts.

### Web clippings

The clipping's frontmatter (`source`, `author`, `published`) is evidence.
Capture the clipping file. The source page and ledger record point to the
captured copy, and the page can show the original URL as a Markdown link. Do
not ask Claude to re-fetch the URL. That is web egress, and the clipping
already is the retrieved copy. This follows the provenance rules but was not
run end to end (**unverified**).

### What not to do

- Do not bulk-edit legacy notes to add frontmatter. Nothing needs it.
- Do not let Claude write vault files with its Write or Edit tools, the
  Obsidian CLI or shell redirection. Stop any direct write you see proposed.
- Do not name a wiki page like a legacy note (`wiki/concepts/Sleep.md` beside
  `Health/Sleep.md`). Every bare `[[Sleep]]` becomes a critical Ambiguous Target.
- Do not capture all 80 notes at once. One conflict fails the whole operation.
- Do not delete or move anything in `.raw/`.

## 5. Workflows

### Daily

Capture new files from `inbox/` (`capture plan`, review, `capture apply`).
Ingest them with `/claude-obsidian:wiki-ingest`. Query with
`/claude-obsidian:wiki-query`, starting a session with `--resume`. Keep good
answers with `/claude-obsidian:save`. End with
`python3 "$CORE" lint --vault "$VAULT" --fail-on critical`.

### Weekly

Run `lint --format markdown` and fix chosen warnings in one repair bundle. Run
`/claude-obsidian:wiki-fold` once the log has 16 or more entries. Rebuild search
with `setup-retrieve.sh --vault "$VAULT" --apply`. Run
`transaction recover --vault "$VAULT"` to confirm nothing is pending.

### Recovery

**An apply was interrupted** by a crash, a killed terminal or a power loss:

```bash
python3 "$CORE" transaction recover --vault "$VAULT"
```

A clean vault prints `"recovered": []`. The next apply also recovers on its own.
`--force-stale-lock` reaps a lock only when its owner process is confirmed dead
on this machine. Use it only when you know no writer is running.

**Exit 75** is a conflict or a busy lock, and nothing was written.
`LOCK_TIMEOUT` means another writer holds the lock past the 10-second default
`--timeout`. Wait, then re-run the same apply with the same hash.
`EXPECTED_HASH_MISMATCH` means a file changed after the dry run. Ask Claude to
re-read, rebuild and show the new plan.

**`PLAN_CHANGED`** (exit 2) means the regenerated plan differs from the one
you approved. For `adopt`, `init`, `capture apply`, `mode set` and `migrate`,
re-run with the dry run's `--operation-id` and `--generated-at`. If both were
pinned and it still fails, an input changed, such as model output for a PDF.
Dry-run again, or apply the saved `operation` (section 3.3). Re-running a
completed `mode set` with its old hash also reports `PLAN_CHANGED`. The same
operation ID with the identical bundle is a no-op. A different bundle needs a
new ID.

## 6. Where it works

- **Claude Code** is the native host, with plugin, skills, agents and hooks.
  Everything above targets it.
- **Claude Desktop chat and Cowork** are not in the supported hosts of
  `config/product-contract.json` and were not tested (**unverified**). To use
  them anyway, keep writes in a terminal. Paste the note into the chat, ask for
  a `claude-obsidian.transaction.v1` bundle as a JSON file, save it, and run
  `workflow inspect` and `workflow apply --approved-plan-sha256` yourself.
  Paste the inspect output back if you want a review.
- **Codex, OpenCode, Gemini, ZCode, Cursor and Windsurf** load the same skills
  through the setup script in a clone of this repository:

  ```bash
  bash scripts/setup-multi-agent.sh --host codex            # preview, prints PLANNED lines
  bash scripts/setup-multi-agent.sh --host codex --apply    # links skills into ~/.agents/skills/
  ```

  Cursor and Windsurf also need `--workspace <folder>`. The preview was run.
  The apply and these hosts were not (**unverified**).
- **Windows** needs WSL for writes. Native Windows refuses writes with
  `UNSUPPORTED_PLATFORM`, according to the code (not run).

## 7. Not implemented yet

The [port plan](nvk-port-plan.md) tracks `refresh` (a new raw revision with
`supersedes:`), librarian scoring for staleness and quality, an autoresearch
credibility rubric with thesis mode and a resumable log, a reusable privacy and
egress gate, inventory and datasets as Bases, a query `output` mode, `handoff`
export, and byte budgets for skill text. The core also lacks a URL fetcher (web pages and YouTube get inert plans only),
text extraction for images and EPUB, and delete, rename or move in the
transaction engine.

## 8. Troubleshooting

Exit codes come from `claude_obsidian/cli.py`. Code 2 covers selection and
validation errors, 75 conflicts and busy locks, 4 checkpoint errors, 3 recovery
errors, and 1 a generic capture error, an incomplete `workflow inspect`, or
lint with `--fail-on`.

| Error | Exit | Cause | Fix |
|---|---|---|---|
| `VAULT_NOT_FOUND` | 2 | No `--vault`, no variable, no marker above the current directory | Run from the vault, pass `--vault`, or set `CLAUDE_OBSIDIAN_VAULT` |
| `VAULT_SENTINEL_MISSING`, `PLUGIN_ROOT_IS_NOT_VAULT` | 2 | The folder has no `.obsidian/` or marker, or is the plugin itself | Point at the real vault root |
| `PLAN_CHANGED` | 2 | Apply differs from the reviewed dry run, or a wrong hash | Re-run with the same pins, or dry-run again |
| `INVALID_PROVENANCE_LEDGER` (after the audit date) | 2 | `--generated-at` later than today in UTC | Use `date -u +%Y-%m-%dT%H:%M:%SZ` |
| `EXPECTED_HASH_MISMATCH` | 75 | A target changed since drafting | Re-read and rebuild |
| `LOCK_TIMEOUT` | 75 | Another writer holds the lock | Wait and retry, or raise `--timeout` |
| `IMMUTABLE_SOURCE_CONFLICT` | 75 | A capture would overwrite a different raw copy | Inspect `.raw/captured/`, never edit it |
| `CREATE_TARGET_EXISTS`, `OPERATION_ID_REUSED` | 75 | Creating an existing file, or a used ID with a new bundle | Use `replace` with a hash, or a new ID |
| `WORKFLOW_INCOMPLETE` | 2 | Ingest or save bundle lacks index, log, hot or ledger writes | Read `workflow_findings` and rebuild |
| `WRITE_SCOPE_VIOLATION` | 2 | The operation type may not write that path | Use the right skill or path |
| `RAW_IS_CREATE_ONLY` | 2 | A bundle tried to replace a `.raw/` file | Capture a new copy |
| `SOURCE_OUTSIDE_INBOX` | 2 | Capture source is not under the inbox root | Move it to `inbox/` or use `--inbox FOLDER` |
| `COUNT_BUDGET_EXCEEDED`, `TOTAL_BUDGET_EXCEEDED`, `FILE_BUDGET_EXCEEDED` | 2 | Over `--max-items` (100), `--max-total-bytes` (256 MiB) or `--max-file-bytes` (64 MiB) | Capture fewer files, or raise the limit on purpose |
| `PDF_TOOL_MISSING` | 2 | Forced engine or vision model not available | Install it, name a model, or use `--pdf-engine auto` |
| `PDF_TOOL_FAILED` (cloud is disabled) | 2 | Ollama allows cloud features | Restart Ollama with `OLLAMA_NO_CLOUD=1` |
| `TRANSACTION_DRIFT` | 4 | `checkpoint` of an operation whose files changed later | Checkpoint the latest operation, or let obsidian-git commit |
| `UNRELATED_STAGED_CHANGES`, `NOT_A_GIT_REPOSITORY` | 4 | `checkpoint` with staged files, or outside Git | Unstage first, or skip `checkpoint` |
| `UNSUPPORTED_PLATFORM` | 2 | Write on native Windows | Use WSL |
| `retrieve.py` exit 10 | 10 | No BM25 index | `setup-retrieve.sh --vault "$VAULT" --apply` |

