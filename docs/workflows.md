# Workflows

These diagrams trace the five main flows through `llm-wiki`. Every file path, lock, and state transition matches the implementation; see [protocol.md](protocol.md) for the formal tables and [architecture.md](architecture.md) for the data model.

## 1. Ingest, validate, verify, and atomic commit

A wiki session drafts pages inside `.work/ops/<id>/staging/`. Deterministic code checks run first, then independent verifier sessions inspect the drafts against the source. Live files under `wiki/` change only during the `tx.json` swap, alongside `.custody/ops.jsonl`.

```mermaid
sequenceDiagram
    participant Author as Wiki Claude Session
    participant CLI as llm-wiki CLI
    participant Keeper as keeper.py (locks)
    participant Check as validate.py
    participant Judge as Verifier Sessions
    participant Tx as tx.py (atomic write)

    Author->>CLI: op begin ingest raw/source.pdf
    CLI->>Keeper: acquire write lock, write op-lock.json
    CLI-->>Author: op id, source text, staging path

    Author->>Author: write draft pages in staging/
    Author->>CLI: op validate --op id
    CLI->>Check: check schema, frontmatter, wikilinks, one-way flow
    Check-->>CLI: pass (records staging digest)
    CLI-->>Author: drafts pass checks

    Author->>CLI: op verify --op id
    CLI->>Judge: spawn fresh verifier sessions (no write lock held)
    Judge-->>CLI: structured verdicts (severity, evidence, model)
    alt critical finding
        CLI->>Tx: record failed round in op.json + ops.jsonl
        CLI-->>Author: blocked (repair draft and re-run, max 3 rounds)
    else all verifiers clean
        CLI-->>Author: passed (digest recorded)
    end

    Author->>CLI: op commit --op id
    CLI->>Keeper: acquire write lock
    CLI->>Tx: write before-N, after-N, tx.json
    Tx->>Tx: move after-N into wiki/, update index.md, log.md, ledgers, .custody/ops.jsonl, history.json
    Tx->>Tx: unlink tx.json (commit point), release op-lock.json
    Tx-->>CLI: committed
    CLI-->>Author: created and updated page slugs
```

## 2. Project consult, doubt gate, receipt, and filing queue

Project sessions never write to `wiki/` directly. `/wiki-consult` starts a detached worker that drafts, validates, verifies, computes the Poisson doubt score ([doubt.md](doubt.md)), and writes a signed receipt into the waiting queue.

```mermaid
sequenceDiagram
    participant Proj as Project Claude Session
    participant CLI as llm-wiki ask
    participant Worker as ask/worker.py
    participant Author as Author Session
    participant Verifier as Verifier Session
    participant Queue as wiki/.state/queue/

    Proj->>CLI: ask start (question on stdin)
    CLI-->>Proj: ask id, state begun
    CLI->>Worker: spawn detached worker (holds question lock)

    Worker->>Author: draft answer from live wiki pages
    Author-->>Worker: structured Draft JSON
    Worker->>Worker: check form, links, staleness, cited page hashes
    Worker->>Verifier: inspect draft against cited pages
    Verifier-->>Worker: findings (critical or minor)

    alt critical finding or doubt >= 1.0 with tries left
        Worker->>Author: send draft back with findings (max 3 tries)
    else cited page changed while drafting
        Worker->>Author: void attempt and restart (max 3 voids, else busy)
    else accepted
        Worker->>Worker: hash question + draft + remarks + cited pages into receipt
        Worker->>Queue: store verified answer JSON + receipt
        Worker-->>CLI: state answered
    end

    Proj->>CLI: ask wait id
    CLI->>Queue: verify receipt hashes before reading
    CLI-->>Proj: answer, citations, minor remarks, doubt score
```

Later, in a wiki session, `/wiki-file-reviewed` runs `llm-wiki op begin file --queue <id>`, verifies the receipt again, re-checks the staged page, and commits it to `wiki/derived/` without anyone retyping the answer.

## 3. Multi-question audit and static HTML report

`/wiki-audit` handles wide questions by splitting them into up to 5 independent verified questions (running up to `limits.ask_parallel` at a time, default 3). The project session writes the report draft, and deterministic code injects caveats, unanswered questions, and source lists before rendering a static HTML page.

```mermaid
flowchart TD
    q["Project /wiki-audit question"] --> init["llm-wiki audit init (creates .work/audits/id/)"]
    init --> split["Split into up to 5 narrow questions"]
    split --> parallel["Run ask start in parallel (up to ask_parallel, default 3)"]
    parallel --> evidence["llm-wiki audit evidence id (re-verifies receipts)"]
    evidence -->|"no valid answers"| empty["Render page.html listing unanswered questions"]
    evidence -->|"1+ verified answers"| draft["Project session writes report.md + answer.md"]
    draft --> val["llm-wiki audit validate id + check-answer id"]
    val -->|"missing page links or invalid format"| draft
    val -->|"passes"| render["llm-wiki audit render id"]
    render --> out1["whole-report.md (code appends caveats, left-out, sources)"]
    render --> out2["whole-answer.md"]
    render --> out3["page.html (static browser report, expires after 30 days)"]
```

## 4. Pre-command guard and post-command watch

Every shell command in a wiki or project session passes through two hooks configured in `.claude/settings.json`. The pre-command guard inspects the command statically via `src/llm_wiki/guard/`; the post-command watch checks actual disk state afterward via `src/llm_wiki/watch.py`.

```mermaid
sequenceDiagram
    participant CC as Claude Code Hook
    participant Hook as hook.py
    participant Guard as guard/ (PreToolUse)
    participant Shell as Shell Command
    participant Watch as watch.py (PostToolUse)
    participant Chain as .custody/ops.jsonl

    CC->>Hook: PreToolUse event (tool input JSON)
    alt project session touching path outside vault
        Hook-->>CC: allow immediately (fast path)
    else command or vault path
        Hook->>Guard: decide(vault, call, project)
        alt forbidden write or project reading raw/, .work/, .custody/
            Guard-->>Hook: deny
            Hook-->>CC: exit 2 with refusal message
        else allowed
            Guard-->>Hook: allow
            Hook-->>CC: empty JSON (proceed)
        end
    end

    CC->>Shell: execute command
    Shell-->>CC: stdout / stderr (or failure)

    CC->>Hook: PostToolUse or PostToolUseFailure event
    Hook->>Watch: after(vault, session_id)
    Watch->>Watch: compare size and timestamps against wiki/.state/seen/
    alt stats differ from last look
        Watch->>Chain: read expected hashes from ops.jsonl
        Watch-->>Hook: list out-of-band changes (never reverts)
    else stats unchanged
        Watch->>Chain: verify chain integrity only
        Watch-->>Hook: quiet
    end
    Hook-->>CC: systemMessage + additionalContext (if anything changed)
```

Note: tool-started sessions (such as batch authors) carry `LLM_WIKI_SESSIONS` and skip the post-command watch because no human is reading hook notices.

## 5. Lock acquisition order and crash recovery

Locks follow one strict order so two processes can never deadlock. Three locks are OS-level locks dropped automatically when their holder exits; only `operation` persists on disk.

```mermaid
flowchart TD
    subgraph order["Strict lock order (left to right only)"]
        direction LR
        l1["1. batch"] --> l2["2. question"] --> l3["3. write (60s wait)"] --> l4["4. operation (file)"]
    end

    crash["Crash or SIGKILL"] --> osdrop["OS drops batch, question, and write locks"]
    osdrop --> checktx{"wiki/.state/tx/*/tx.json exists?"}
    checktx -->|"yes (moving state)"| rollback["Next writing command or llm-wiki recover restores before-N files"]
    checktx -->|"no (preparing only)"| cleanup["Delete orphaned staging copies"]
    rollback --> oplock{"op-lock.json still present?"}
    cleanup --> oplock
    oplock -->|"batch session owned it"| autoabandon["Next batch run stops leftovers via LLM_WIKI_SESSIONS and abandons op"]
    oplock -->|"interactive chat owned it"| manual["status shows open op; human ends with op abandon"]
```

For full recovery guarantees, timeout thresholds, and state transitions, see [protocol.md](protocol.md).
