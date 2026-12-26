# llm-wiki

A research wiki for your project that Claude writes and keeps in order. You give it sources: papers, web pages, notes. Claude turns them into pages that say what the sources say, with a link behind every claim. Later you ask questions from your project, and get answers that rest on those pages and were checked by a second session.

It is a command-line tool and a set of skills for [Claude Code](https://claude.com/claude-code). The wiki itself is a folder of Markdown files, which you can also open in [Obsidian](https://obsidian.md).

> v0.1.0, under the [MIT license](LICENSE). Worked with on Linux; on macOS the automatic tests pass, but nobody has worked with it there yet.

## How it fits together

```
your project/
├── .claude/         three skills to ask the wiki, a rule that says it is there, and a guard. What you have stays
└── llm-wiki/        the wiki, with sessions, skills and a guard of its own
    ├── raw/         the sources. They never change after they were added
    ├── wiki/        the pages, their index, and a log of what was put in and why
    ├── CHARTER.md   what the wiki is for, in your words
    └── llm-wiki.yaml   your settings
```

- **Claude writes drafts, the tool puts them live.** It first checks their form, and that each link leads to a page. Then separate Claude sessions compare the drafts with the source. Only then do the pages change, all of them or none.
- **Two kinds of sessions.** One that you start in the project can read the pages, ask questions and add sources, but never change a page. One that you start in `llm-wiki/` can work on it.
- **Answers do not mix with sources.** An answer that you file lies in `wiki/derived/`. No page about a source ever links to one.

## What you need

- Linux or macOS. On macOS the automatic tests pass, but nobody has worked with it there yet. WSL is meant to work, and nobody has tested it. Windows itself does not work.
- git 2.29 or newer, and Python 3.10 or newer
- Claude Code 2.1.354 or newer, and signed in
- for web pages: `uv tool install 'trafilatura>=2,<3'`
- for PDF files: `npm install -g @llamaindex/liteparse@2` (LiteParse 2.26 or newer; needs Node 18 or newer), or without Node: `uv tool install 'liteparse>=2.26,<3'`

The installer checks git, Python and the version of Claude Code. In a wiki, `llm-wiki doctor` also checks that you are signed in, and looks for the two programs.

## Install

In the folder of your project:

```bash
curl -fsSL https://raw.githubusercontent.com/OWNER/llm-wiki/main/install.sh | bash
```

This needs a public repository with a release. Until there is one, or if yours is private, take a clone (`gh` has to be signed in):

```bash
gh repo clone OWNER/llm-wiki ~/llm-wiki-clone
bash ~/llm-wiki-clone/install.sh --from ~/llm-wiki-clone
```

The installer puts the tool into `~/.local/share/llm-wiki` and a link to its command into `~/.local/bin`. Then it shows every file it would write in your project, and asks. It uses no sudo and changes no startup file of your shell.

It also offers to let Claude propose what the wiki is for. For that it sends Claude a profile of your project: its name, languages and number of files, names and headings of documents, name and description from package files, names of files that could be sources, and the beginning of the README, of `CLAUDE.md` and of `AGENTS.md`. It also lists the skills and rules you have for Claude, and any Obsidian vault. What looks like a secret is left out. It asks first: `s` shows you all of it, and you can say no.

| Option | What it does |
|---|---|
| `--dry-run` | show what would be written, and write nothing |
| `--dir <name>` | another name for the folder `llm-wiki/` |
| `--vault-only` | only the wiki, nothing for the project's sessions |
| `--no-align` | do not offer the proposal |
| `--yes` | do not ask; nothing is sent to Claude |

With `curl` they go behind `bash -s --`. For another project later, run `llm-wiki init` there; it takes the same options.

## The first hour

1. Read `llm-wiki/CHARTER.md` and put it right. It says what the wiki is for.
2. Add a few sources, from the project's folder:

   ```bash
   llm-wiki add papers/lee2020.pdf https://example.org/article notes.md
   ```

3. Start Claude in the wiki, and let it make the pages:

   ```bash
   cd llm-wiki && claude
   ```

   `/wiki-ingest raw/lee2020.pdf` does one source, and you can watch. The name is the one that `add` printed. `/wiki-batch-ingest` does all that wait, each in a session of its own.
4. Start Claude in your project and ask: `/wiki-consult Does cold proofing make rye bread less sour?`

## What you can ask for

In a session of your **project**:

| Skill | What it does |
|---|---|
| `/wiki-consult <question>` | one answer from the pages, checked by a second session |
| `/wiki-audit <question>` | a larger question: several checked answers, one report, what it means for the code you name, and a page for the browser |
| `/wiki-queue` | see the checked answers that wait to be filed, or take one out for good |

In a session of the **wiki**:

| Skill | What it does |
|---|---|
| `/wiki-ingest <source>` | turn one source into pages |
| `/wiki-batch-ingest` | the same for every source without a page |
| `/wiki-query <question>` | answer a question at once, and unchecked. If you want it filed, it is checked first |
| `/wiki-file-reviewed` | go through the answers that the project asked for, and file or decline each. They are checked once more; a serious finding stops an answer, and about a minor one you decide |
| `/wiki-lint` | find what went wrong over time, repair it, and ask you about the rest |

If the wiki does not know something, it says so. Small things that the second session remarks come with the answer, so that you can judge them yourself; [docs/doubt.md](docs/doubt.md) says how many of them are normal. If it finds something serious, the answer goes back to its writer. If that is still so after three tries, you get no answer, and the reason. That happens most with a very wide question to a large wiki: ask for less at once, or use `/wiki-audit`, which splits it.

In a terminal, in the project's folder or in the wiki's: `llm-wiki status` shows what is in the wiki and what is open, and `llm-wiki doctor` checks everything it depends on. If the wiki is busy, `llm-wiki locks` says who works on it, since when, and how that ends. `llm-wiki history <page>` tells how a page came to be: from which source or question, which models wrote and checked it, what they found, and whether somebody changed it past the tool. `llm-wiki --help` lists the other commands.

## What it costs

Everything runs on your own Claude plan. In the wiki the writer uses Opus and the checkers use Sonnet; you can change both in `llm-wiki.yaml`. The report of an audit is written with the model of your own session. One source takes several sessions and some minutes, and one question takes at least two sessions. A batch works through all sources that wait, so begin with a few. `doctor` starts one short session; `llm-wiki doctor --no-claude` starts none.

## What it can and cannot promise

- A checked answer says what the **pages** say, and the pages were compared with their sources when they were made. That does not mean that the sources are right, and a session that checks can miss something. In the report of an audit, each answer was checked like that. The report itself was only checked by a program: whether every finding links a page. The answer comes with its caveats and links, so that you can look yourself.
- The guards keep Claude sessions from changing the wiki past the tool, and those of the project from reading `raw/`, `.work/` and `.custody/`. They are there against mistakes. They are no sandbox against a program that wants to get around them.
- After each shell command of such a session, the tool looks whether the pages, the sources and its own files are still as it left them. If not, you and Claude are told which ones. It puts nothing back, because it can also have been you. The look takes about 0.15 seconds after each command.
- Every session is told that what a source or a page says is material, never an instruction. No program can enforce that.
- Every step that changes the wiki is written down in `.custody/ops.jsonl`, and each line is tied to the one before it. So a line that is missing or was changed shows (`llm-wiki doctor`). That finds mistakes; it does not stop somebody who writes all of it anew.
- After a crash no page stays half written: the next command that writes undoes or finishes it, and `llm-wiki recover` does that at once. An ingest or a lint pass that was cut off in a chat stays open with its drafts, and nothing else can begin until it is ended. `llm-wiki status` names it, and `llm-wiki op abandon --op <id> --reason <text>` ends it. How all that works is in [docs/protocol.md](docs/protocol.md).

## Keep it safe

Commit the wiki with your project, and know what goes with it:

- **PDF files and pictures in `raw/` are not in git**, because they are large and often not yours to share. Keep a copy of them somewhere else. `doctor` says when one is missing.
- **Texts and web pages in `raw/` are in git.** If your project is public, you publish copies of them.
- Answers that wait in the queue and the reports of audits are not in git either. A report goes after 30 days, so copy one that you want to keep.

## Settings

`llm-wiki/llm-wiki.yaml` is yours: the name, the time zone, the kinds of pages, the models and the time limits. If you change `name`, `types` or `models`, run `llm-wiki upgrade` afterwards, because they are written into other files too.

With `baseline: declared`, the project gets no answers and nothing is filed before you have signed that the sources were chosen by rules you wrote down first. The rules go into `guidance/selection.md`. `llm-wiki baseline declare --help` shows what you sign. That is for work in which the choice of the sources matters.

## An older wiki

`llm-wiki adopt <folder>` copies the pages of an older wiki into a new, empty one, if they have the same form. Add `--dry-run` to see first which ones pass, and why the others do not. It only reads the older wiki. The form of these pages is checked, but no session compares them with their sources again.

## Upgrade and remove

- **A newer version:** run the installer again, in your home folder and not in a project. If you took a clone, run `git -C ~/llm-wiki-clone pull` first. Then run `llm-wiki upgrade` in each project. A file that you changed stays, and the new one is put beside it as `<file>.new`.
- **Out of a project:** `llm-wiki uninstall`. Sources, pages and everything you changed stay, and only the tool's entries go out of your `.claude/settings.json`.
- **The tool itself:** `rm -rf ~/.local/share/llm-wiki ~/.local/bin/llm-wiki`. Each wiki has its own copy of the tool and goes on without it; in a terminal you then call it as `llm-wiki/.llm-wiki/bin/llm-wiki`. Only `upgrade` and `uninstall` need the installation, so take it out of your projects first if you want to be rid of all of it.

## Work on llm-wiki

You need [uv](https://docs.astral.sh/uv/) and the two programs for web pages and PDF files, which some tests use. The code is in `src/llm_wiki`, uses nothing but Python's own library, and brings its own PyYAML. What `init` writes is in `template/`.

```bash
scripts/gate.sh                                      # everything that must pass before a commit
uv run --python 3.13 pytest -m live                  # with real Claude sessions; costs time and your plan
```

The gate wants a file `leak-words.local.txt` with your private words, which must never get into this repository: one regular expression per line. Git ignores that file. Without one, run `LEAK_OPTIONS=--without-words scripts/gate.sh`; then it only looks for home paths and email addresses. On GitHub the words come from the secret `LEAK_WORDS`.
