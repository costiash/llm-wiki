# Architecture

`llm-wiki` separates untrusted reasoning (Claude writing drafts) from trusted state transitions (deterministic Python code checking, verifying, locking, and committing files). Every piece of persistent state lives inside your project's vault folder as plain Markdown, JSON, or JSONL, with zero external runtime dependencies beyond the Python standard library and vendored PyYAML.

## System overview

A project using `llm-wiki` holds two boundaries:

- **Project workspace (`.claude/`):** gives project coding sessions read access to live `wiki/` pages, skills to consult or audit the wiki (`/wiki-consult`, `/wiki-audit`, `/wiki-queue`), and a pre/post hook guard. It can never modify wiki pages or read `raw/`, `.work/`, or `.custody/`.
- **Wiki vault (`llm-wiki/`):** owns immutable sources (`raw/`), live Markdown pages (`wiki/`), filed answers (`wiki/derived/`), hash-chained history (`.custody/ops.jsonl`), active staging and worker state (`.work/`), and its own copy of the bundled CLI (`.llm-wiki/llm-wiki.pyz`).

## Two-session security boundary

```mermaid
flowchart LR
    subgraph proj["Project session (.claude/ hooks, --project)"]
        pc["Claude in project folder"]
        pskills["Skills: /wiki-consult, /wiki-audit, /wiki-queue"]
        pc --> pskills
    end

    subgraph guard["Hook boundary (hook.py + guard/ + watch.py)"]
        pg["PreToolUse: block edits and block reads of raw/, .work/, .custody/"]
        pw["PostToolUse: detect out-of-band file changes via ops.jsonl"]
    end

    subgraph vault["Wiki vault (llm-wiki/)"]
        live["wiki/ and wiki/derived/ (read-only from project)"]
        raw["raw/ (immutable sources)"]
        work[".work/ (staging, asks, audits, batch)"]
        custody[".custody/ops.jsonl (hash chain)"]
    end

    subgraph wsession["Wiki session (llm-wiki/.claude/ hooks)"]
        wc["Claude in wiki folder"]
        wskills["Skills: /wiki-ingest, /wiki-batch-ingest, /wiki-query, /wiki-file-reviewed, /wiki-lint"]
        wc --> wskills
    end

    proj --> pg
    pg -->|"allow reads"| live
    pg -->|"allow via CLI"| askcmd["llm-wiki ask / audit / add"]
    pg -->|"deny direct access"| raw
    pg -->|"deny direct access"| work
    pg -->|"deny direct access"| custody
    askcmd --> work
    wsession --> guard
    wsession -->|"writes drafts only"| work
    wsession -->|"commits via tx.py"| live
    wsession -->|"appends step"| custody
    pw --> custody
```

Interactive project sessions talk to the wiki through `llm-wiki ask`, `llm-wiki audit`, `llm-wiki queue`, and `llm-wiki add`. Interactive wiki sessions draft inside `.work/ops/<id>/staging/` and change live pages only through `llm-wiki op commit` or `llm-wiki lint apply`.

## One-way information flow

Information flows strictly forward so that synthesized answers never disguise themselves as primary source claims.

```mermaid
flowchart LR
    ext["PDF, web page, text note"] -->|"llm-wiki add"| raw["raw/ (immutable copies + sources.json)"]
    raw -->|"ingest + verifiers"| spages["wiki/ (source, entity, methodology, concept pages)"]
    spages -->|"consult / query + verifier"| queue["wiki/.state/queue/ (verified drafts + receipts)"]
    queue -->|"op begin file + op commit"| derived["wiki/derived/ (derived-* pages)"]
    spages -.->|"forbidden link direction"| derived
```

- **Allowed:** `wiki/derived/` pages link to `wiki/` pages and other derived pages. Source-layer pages (`source-*`, `entity-*`, `methodology-*`, `concept-*`) link within the source layer.
- **Blocked by `validate.py`:** any source-layer page linking to a `derived-*` page fails deterministic validation before verifiers run and before commit.

## Persistent vault data model (ERD)

All persistent entities live on disk inside the vault. `sources.json`, `pages.json`, `baseline.json`, `guidance.json`, and `history.json` sit in `wiki/.state/`; active work sits in `.work/`; the custody chain sits in `.custody/ops.jsonl`.

```mermaid
erDiagram
    VAULT {
        string root PK
        string name
        string timezone
        string baseline
        string author_model
        string verifier_model
    }

    SOURCE {
        string id PK
        string path
        string kind
        string title
        string origin
        string sha256
        string text_sha256
        int size
        int page_count
        string replaces FK
        string page FK
    }

    PAGE {
        string slug PK
        string type
        string created
        string updated
        string index_summary
        string sha256
        bool stale_by_citation
        string supersedes FK
    }

    DERIVED_PAGE {
        string slug PK
        string question
        string created
        string updated
        string index_summary
        string sha256
        string sources
        string derived_citations
    }

    OPERATION {
        string id PK
        string kind
        string subject
        string started
        int failed_rounds
        string session
        string source FK
        string queued FK
        string answer FK
    }

    TRANSACTION {
        string id PK
        string state
        string journal_file
        string before_copies
        string after_copies
        string removed_copies
    }

    CUSTODY_ENTRY {
        string id PK
        string kind
        string subject
        string started
        string ended
        string result
        string prev
        string tool
    }

    ASK_QUESTION {
        string id PK
        string question
        string started
        string state
        string reason
        string audit FK
        float tick
    }

    QUEUED_ANSWER {
        string ask PK
        string question
        string answer_hash
        float doubt
        string answered
        string receipt_pages
        string remarks
    }

    AUDIT {
        string id PK
        string started
        string question
        string folder
        int max_questions
    }

    BATCH_RUN {
        string id PK
        string started
        int lines
        string state
        bool over_balance
        string why
    }

    BASELINE_SIGNOFF {
        string declared_at PK
        int source_count
        bool rules_written_first
        bool rules_followed
        bool reads_neutral
    }

    VAULT ||--o{ SOURCE : "tracks in sources.json"
    VAULT ||--o{ PAGE : "tracks in pages.json"
    VAULT ||--o{ DERIVED_PAGE : "stores in wiki/derived/"
    VAULT ||--o{ CUSTODY_ENTRY : "chains in .custody/ops.jsonl"
    VAULT ||--o| BASELINE_SIGNOFF : "records in baseline.json"
    VAULT ||--o{ BATCH_RUN : "runs in .work/batch/"
    VAULT ||--o{ AUDIT : "runs in .work/audits/"
    VAULT ||--o| OPERATION : "locks via op-lock.json"

    SOURCE ||--o| PAGE : "summarized by"
    SOURCE ||--o| SOURCE : "replaces earlier copy"
    PAGE ||--o| PAGE : "supersedes older page"
    PAGE ||--o{ DERIVED_PAGE : "cited by"

    BATCH_RUN ||--o{ OPERATION : "starts per source"
    SOURCE ||--o{ OPERATION : "ingested by"
    OPERATION ||--o| TRANSACTION : "commits via tx.json"
    TRANSACTION ||--|| CUSTODY_ENTRY : "appends atomically"

    AUDIT ||--o{ ASK_QUESTION : "splits into up to 5"
    ASK_QUESTION ||--o| QUEUED_ANSWER : "produces receipted draft"
    QUEUED_ANSWER ||--o| OPERATION : "filed by op begin file"
    OPERATION ||--o| DERIVED_PAGE : "publishes"
```

### Where each entity lives

| Entity | Disk location | Git tracked |
|---|---|---|
| `VAULT` | `llm-wiki.yaml`, `CHARTER.md`, `guidance/` | Yes |
| `SOURCE` | `raw/` (bytes) and `wiki/.state/sources.json` (metadata) | Ledger yes; PDFs/images ignored |
| `PAGE` | `wiki/<slug>.md`, `wiki/.state/pages.json`, `wiki/index.md`, `wiki/log.md` | Yes |
| `DERIVED_PAGE` | `wiki/derived/derived-*.md` and `wiki/.state/pages.json` | Yes |
| `OPERATION` | `.work/ops/<id>/op.json`, `.work/ops/<id>/staging/`, `wiki/.state/op-lock.json` | No |
| `TRANSACTION` | `wiki/.state/tx/<id>/tx.json`, `before-N`, `after-N`, `removed-N` | No |
| `CUSTODY_ENTRY` | `.custody/ops.jsonl` and tip hash in `wiki/.state/history.json` | Yes |
| `ASK_QUESTION` | `.work/asks/<id>/ask.json`, `answer.json`, `signs.json`, `worker.log`, `lock` | No |
| `QUEUED_ANSWER` | `wiki/.state/queue/<ask>.json` and `wiki/.state/queue-drops.log` | No |
| `AUDIT` | `.work/audits/<id>/` (`question.md`, `whole-report.md`, `whole-answer.md`, `page.html`) | No (purged after 30 days) |
| `BATCH_RUN` | `.work/batch/` (run record and `lock`) | No |
| `BASELINE_SIGNOFF` | `wiki/.state/baseline.json` | Yes |

## Codebase package map

The source lives in `src/llm_wiki/` with zero third-party runtime dependencies (PyYAML is vendored in `src/llm_wiki/_vendor/yaml/`).

| Package or module | Responsibility |
|---|---|
| `cli.py`, `__main__.py` | Argument parser (`allow_abbrev=False`) and command dispatch |
| `paths.py`, `config.py`, `errors.py`, `clock.py` | Vault path registry, `llm-wiki.yaml` parsing, exit codes, timezone clock |
| `protocol.py`, `keeper.py` | State machines, failure classes, lock order, and OS `fcntl` lock keeper |
| `tx.py`, `state.py`, `custody.py`, `history.py` | Atomic `tx.json` writer, ledgers, hash-chained `ops.jsonl`, history viewer |
| `pages.py`, `schema.py`, `validate.py`, `index.py`, `log.py` | Markdown/frontmatter parser, page rules, link and one-way flow checks, index/log writers |
| `ops.py`, `ingest.py`, `verify.py`, `verdict.py`, `rules.py`, `filing.py`, `queue.py` | Operation lifecycle, staging, verifier orchestration, verdicts, receipted queue filing |
| `sources.py`, `signoff.py`, `status.py`, `code.py`, `markup.py`, `prose.py`, `named.py`, `praise.py` | Source registration, baseline/neutrality sign-offs, status summaries, audit text checks |
| `audit.py`, `audit_page.py`, `audit_style.py` | Multi-question audit orchestration, evidence assembly, static HTML report rendering |
| `child.py`, `session.py`, `liveness.py`, `stopping.py`, `background.py`, `reading.py`, `programs.py`, `shell.py`, `scopes.py`, `yamlio.py` | Subprocess sessions, `LLM_WIKI_SESSIONS` tracking, phi accrual detector, signal handling |
| `hook.py`, `watch.py` | Claude Code `PreToolUse` / `PostToolUse` entry points and post-command stat/hash watcher |
| `guard/` | Pre-command shell and file-access guard subpackage: `__init__.py`, `tables.py`, `model.py`, `helpers.py`, `places.py`, `project.py`, `commands.py`, `effects.py`, `words.py`, `expansions.py` |
| `ask/` | External consult pipeline: `doubt.py`, `draft.py`, `record.py`, `view.py`, `worker.py` |
| `batch/` | Unattended multi-source ingest: `driver.py`, `record.py`, `view.py` |
| `install/` | Setup and lifecycle: `init.py`, `upgrade.py`, `uninstall.py`, `adopt.py`, `align.py`, `bundle.py`, `doctor.py`, `files.py`, `merge.py`, `observe.py`, `project.py` |
| `lint/` | Drift detection and repair: `passes.py`, `detect.py`, `findings.py`, `apply.py`, `guidance.py`, `links.py` |
| `readers/` | Source extraction: `pdf.py` (LiteParse), `web.py` (trafilatura), `text.py` |
| `viewer/` | Read-only localhost web visualizer reading `.obsidian/` configs: `__init__.py`, `data.py`, `server.py`, `html.py`, `styles.py`, `app.py` |
| `_vendor/yaml/` | Vendored PyYAML so the bundled zipapp runs on bare Python 3.10+ |

Templates copied into projects and vaults by `llm-wiki init` and `llm-wiki upgrade` live in `template/project/` and `template/vault/`.
