# Contributing to llm-wiki

Contributions are welcome, from bug reports and documentation fixes to code changes and reader improvements.

## Ground rules

- **Zero runtime dependencies.** Code under `src/llm_wiki/` uses only the Python 3.10+ standard library (with PyYAML vendored under `src/llm_wiki/_vendor/`). Do not add third-party runtime dependencies.
- **No session grades its own homework.** Changes to verification, staging, guards, or custody must keep drafting and verification separated across sessions.
- **Keep docs in sync.** `tests/test_docs.py` checks that commands, installer options, skills, version, and local links in `README.md` and `CHANGELOG.md` match the codebase.

## Local setup

You need Python 3.10+, `git` 2.29+, and [uv](https://docs.astral.sh/uv/). Optional PDF and web reader tests also check `liteparse`, `trafilatura`, and `pdftotext`.

Run the full pre-commit gate before opening a pull request:

```bash
LEAK_OPTIONS=--without-words scripts/gate.sh
```

The gate runs `ruff`, `mypy --strict`, `shellcheck`, `scripts/leak_check.py`, and the full `pytest` suite across Python 3.10 and 3.13.

To run live Claude Code tests (consumes plan usage):

```bash
uv run --python 3.13 pytest -m live
```

## Opening a pull request

1. Fork the repository and create a focused branch from `main`.
2. Add or update tests for any behavioral change.
3. Run `LEAK_OPTIONS=--without-words scripts/gate.sh` and confirm it passes.
4. Keep the PR description concrete: what changed, why, and how you tested it.

## Questions and ideas

For general questions, workflow ideas, or sharing how you use your vault, open a thread in [GitHub Discussions](https://github.com/costiash/llm-wiki/discussions). For bugs and concrete enhancements, open an [issue](https://github.com/costiash/llm-wiki/issues).
