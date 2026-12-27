# Changelog

What changed for people who use llm-wiki. The newest version comes first. A version is a tag such as `v0.1.0`, and `install.sh` takes the latest one.

## v0.1.0 (2026-12-27)

The first version (MIT-licensed; automatic tests pass on Linux and macOS, worked with on Linux). It can:

- set up a wiki in a project (`install.sh`, `llm-wiki init`), check it (`llm-wiki doctor`), bring it to a newer version (`llm-wiki upgrade`) and take it out again (`llm-wiki uninstall`)
- copy text, web pages and PDF files into the wiki as sources (`llm-wiki add`), turn them into pages (`/wiki-ingest`, `/wiki-batch-ingest`), and record human sign-offs (`llm-wiki baseline declare`, `llm-wiki checkpoint`)
- answer questions from the project (`/wiki-consult`, `/wiki-audit`), with a second session that checks each answer and whose small remarks come with it (`docs/doubt.md`), manage queued answers (`/wiki-queue`), and ask inside the wiki (`/wiki-query`), where an answer is checked when it is filed
- file checked answers (`/wiki-file-reviewed`), and find and repair what went wrong over time (`/wiki-lint`)
- show what is open (`llm-wiki status`), recover an interrupted write (`llm-wiki recover`), tell how a page came to be step by step (`llm-wiki history`), and show who works on the wiki right now (`llm-wiki locks`)
- browse the knowledge graph, backlinks, and per-page custody in a read-only local web viewer driven by `.obsidian/` configs (`llm-wiki view`)
- keep Claude sessions from changing the wiki past the tool, and tell you after a shell command if something did
- take over the pages of an older wiki (`llm-wiki adopt`)
