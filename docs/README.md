# Documentation

This directory explains how `llm-wiki` works, why its constraints exist, and what guarantees it can and cannot keep. Start with the path that matches what you need right now.

## Reading paths

- **Start here (new to the project):** read [why-llm-wiki.md](why-llm-wiki.md) for the problem and design tradeoffs, then return to [README.md](../README.md) to install and ingest your first source.
- **System and data model:** read [architecture.md](architecture.md) for the two-session security boundary, the vault entity-relationship diagram, the one-way information flow, and the `src/llm_wiki/` package map.
- **Workflows:** read [workflows.md](workflows.md) for step-by-step sequence diagrams and flowcharts of ingest, consult, audit, the command guard and post-command watch, lock order, and crash recovery.
- **Deep dives (reliability and verification):** read [protocol.md](protocol.md) for the formal state machines, lock hierarchy, crash recovery contract, phi accrual liveness detector, and custody chain; read [doubt.md](doubt.md) for the Poisson doubt score behind answer verification and the December 2026 measurements behind its threshold.

## All guides

| Guide | Audience | Summary |
|---|---|---|
| [why-llm-wiki.md](why-llm-wiki.md) | New users and evaluators | Why chat threads and unverified RAG break on long-lived research, comparison matrix, and core design principles |
| [architecture.md](architecture.md) | Contributors and power users | Two-session boundary, persistent vault ERD, one-way flow from `raw/` to `wiki/derived/`, and codebase package map |
| [workflows.md](workflows.md) | Contributors and operators | Visual walkthroughs of ingest, project consult, multi-question audit, pre/post hooks, locking, and crash recovery |
| [protocol.md](protocol.md) | Operators and contributors | Contract between Claude sessions, CLI commands, batch driver, and workers; exact lock and state tables synced with `src/llm_wiki/protocol.py` |
| [doubt.md](doubt.md) | Users reading verifier remarks | How minor remarks are scored with the Poisson doubt gate, December 2026 measurements, and known limits of verification |
