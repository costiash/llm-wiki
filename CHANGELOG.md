# Changelog

What changed for people who use llm-wiki. The newest version comes first. A version is a tag such as `v0.1.0`, and `install.sh` takes the latest one.

## Not released yet

The first version. It can:

- set up a wiki in a project (`install.sh`, `llm-wiki init`), check it (`doctor`), bring it to a newer version (`upgrade`) and take it out again (`uninstall`)
- copy text, web pages and PDF files into the wiki as sources (`add`), and turn them into pages (`/wiki-ingest`, `/wiki-batch-ingest`)
- answer questions from the project (`/wiki-consult`, `/wiki-audit`), with a second session that checks each answer and whose small remarks come with it, and inside the wiki (`/wiki-query`), where an answer is checked when it is filed
- file checked answers (`/wiki-file-reviewed`), and find and repair what went wrong over time (`/wiki-lint`)
- tell how a page came to be, step by step (`history`), and who works on the wiki right now (`locks`)
- keep Claude sessions from changing the wiki past the tool, and tell you after a shell command if something did
- take over the pages of an older wiki (`adopt`)
