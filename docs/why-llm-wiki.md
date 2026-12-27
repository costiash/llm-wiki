# Why llm-wiki exists

Most research tools optimize for asking a quick question once. Long-lived projects have a different problem: you read dozens or hundreds of sources over months, synthesize across them, and revisit those findings while writing code or making decisions.

`llm-wiki` is built for that longer horizon. It keeps knowledge in plain Markdown files that compound over time, and it refuses to let a single model session both write a claim and declare it true.

## Where common approaches break

### Ephemeral chat threads

Chat sessions work well for one paper or one question, then fall apart as a knowledge base:

- Findings stay trapped inside old transcripts that cannot be diffed, linked, or browsed.
- Every new thread re-reads the same context or drops nuances you already established.
- Nothing checks whether today's answer contradicts what you read three months ago.

### Unverified vector RAG

Retrieval-augmented generation fetches chunks on demand and generates a fresh summary per prompt:

- Errors happen at query time and vanish instead of getting fixed once.
- Chunks lose surrounding qualifications, sample limits, and document structure.
- Retrieval misses contradictions across papers because synthesis is never persisted, reviewed, or audited.

### Manual note-taking

Hand-maintained wikis and Obsidian vaults stay honest when you have the time, then rot under pressure:

- Reading, summarizing, cross-linking, updating indices, and flagging superseded papers take hours per batch.
- When notes lag behind new papers, you stop trusting the vault and revert to searching raw PDFs.

## Comparison

| Dimension | Ad-hoc chat | Vector RAG | Manual notes | llm-wiki |
|---|---|---|---|---|
| Persistence across months | Lost in thread history | Re-generated every prompt | Persists in files | Persists in git-tracked Markdown |
| Source grounding | Prompt-dependent | Chunk citations (often brittle) | Depends on discipline | Every claim carries a wikilink to a live page |
| Independent verification | None (self-checked at best) | Usually none | Manual review | Separate verifier session checks each draft |
| Atomicity on crash | N/A | Index can drift | Manual saves | Write-first `tx.json` transactions: all files or none |
| Separation of facts and opinions | Mixed in conversation | Mixed in generated answers | Up to the author | One-way `raw/` -> `wiki/` -> `wiki/derived/` |
| Auditability | Scroll transcripts | Opaque embeddings | Git log (if disciplined) | Hash-chained `.custody/ops.jsonl` + `llm-wiki history` |
| Lock-in and runtime | Cloud thread history | Vector DB + embeddings stack | Local Markdown | Plain Markdown (Obsidian + `llm-wiki view`), Python stdlib only |
| Cost profile | Low per prompt, repeats work | Infra + embedding + LLM calls | Human hours | Higher ingest cost upfront, compounding reuse later |

## Design philosophy

Six choices explain most of the machinery inside `llm-wiki`:

1. **Compound once, verify once.** Turning a source into structured pages takes more work upfront than tossing a PDF into a chat. In return, every future question builds on reviewed pages instead of starting from scratch.
2. **Separate writing from checking.** The session that writes a draft never approves it. Verifier sessions start fresh with no shared conversation history and compare drafts against the source or live pages.
3. **Deterministic gates before live writes.** Code checks frontmatter, slug rules, wikilinks, unclosed code blocks, and one-way flow rules before any verifier reads a draft, and again before commit. Claude writes in staging; the tool puts files live.
4. **Separate source summaries from derived answers.** Filed answers live under `wiki/derived/`. Source pages never link to derived pages, so an inference from an old question never disguises itself as a primary source claim.
5. **Assume crashes, silence, and human edits.** Long LLM runs fail, hang, or get interrupted. State is written to disk before acting, locks belong to OS processes where possible, and every write is atomic and reversible.
6. **Stay readable without the tool.** Your vault is ordinary Markdown with YAML frontmatter and `[[wikilinks]]`. Open it in Obsidian, explore it with `llm-wiki view`, read it in git diffs, or stop using `llm-wiki` altogether while keeping every page and source intact.

## Compounding without silent drift

```mermaid
flowchart TD
    src["New source added to raw/ (immutable)"] --> ingest["Author session writes draft in staging/"]
    ingest --> codechk["Deterministic validation (schema, links, frontmatter)"]
    codechk -->|"problems found"| ingest
    codechk -->|"passes"| verifiers["Independent verifier sessions read source + draft"]
    verifiers -->|"critical finding"| ingest
    verifiers -->|"clean"| commit["Atomic commit (tx.json)"]
    commit --> wiki["Live wiki/ pages + index.md + log.md"]
    commit --> chain[".custody/ops.jsonl (hash-chained audit record)"]
    wiki --> consult["Project /wiki-consult and /wiki-audit"]
    consult --> derived["Checked answers queued, optionally filed in wiki/derived/"]
    wiki --> lint["Periodic /wiki-lint sweep"]
    lint -->|"drift or broken link"| commit
    chain --> doctor["llm-wiki doctor verifies integrity"]
```

Every arrow is backed by explicit state on disk and bounded waits. See [architecture.md](architecture.md) for the data model and security boundaries, and [protocol.md](protocol.md) for the exact state machines.
