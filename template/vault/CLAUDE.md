# {{name}}

A research wiki. Sources go into `raw/`; pages in `wiki/` say what the sources say, with links from every claim to where it comes from. This file holds the conventions. It belongs to the tool and is replaced on upgrade, so do not edit it.

The purpose and scope of this wiki, and its focus question if it has one:

@CHARTER.md

## Who writes what

| Where | Who |
|---|---|
| `raw/` | Only `llm-wiki add`, or `llm-wiki adopt` in a new wiki. A source never changes after that |
| `wiki/`: pages, `index.md`, `log.md`, `.state/` | Only the `llm-wiki` tool. It makes the index and the log itself |
| `.custody/`: what was done, step by step | Only the `llm-wiki` tool |
| `CHARTER.md`, `guidance/`, `llm-wiki.yaml` | The people of this wiki. Ask before you change one. Only a lint pass adds a few lines to `guidance/`, through the tool |
| `.work/` | Drafts go into `.work/ops/<operation>/staging/`, files of an audit into `.work/audits/<audit>/`. The rest is the tool's |
| `CLAUDE.md`, `.claude/`, `.llm-wiki/`, `.gitignore`, `.gitattributes` | Only the tool, when it is installed or upgraded |

The tool is `.llm-wiki/bin/llm-wiki`:

- `status`: what is in the wiki and what is open
- `add <file or web address>`: copy a source into `raw/`. If it says that a source looks like one that is there already, show both to the person and let them decide; `--different` is their word, not yours
- `op …`: the steps of an ingest and of filing an answer. `/wiki-ingest` and `/wiki-query` say how they go together. Only one operation runs at a time; `status` names it. `op drop --op <id> <page>` takes a draft out of the staging folder
- `lint …`: the steps of a lint pass, which finds and repairs what went wrong over time. `/wiki-lint` says how they go together
- `batch …`: ingest every source without a page, one after the other. `/wiki-batch-ingest` starts it; `batch status` shows how it goes
- `ask …`: how a session of the project asks a question and gets a checked answer. In here, `/wiki-query` is for that
- `queue …`: the checked answers from the project that wait to be filed. `/wiki-file-reviewed` goes through them; `queue drop <id> --reason <text>` takes one out
- `baseline declare`, `checkpoint`, `op abandon`: a person decides about these. Offer them, and never answer for the person
- `locks`: who works on the wiki right now, since when, and how that ends
- `history <page>`: how a page came to be, for a person who asks. What it shows was found in drafts, and is no source
- `doctor`: check that everything the wiki needs works
- `recover`: undo a write that a crash cut off

A person starts an ingest with `/wiki-ingest <source>`, many of them with `/wiki-batch-ingest`, a question with `/wiki-query <question>`, the filing of answers from the project with `/wiki-file-reviewed`, and a lint pass with `/wiki-lint`. Drafts go into the staging folder the tool names, `.work/ops/<operation>/staging/`, and nowhere else.

If a rule or the tool refuses something, tell the person. Do not look for a way around it.

## Two layers

- **Source layer:** source pages, and the pages that collect what several sources say ({{types}}). It says what the sources say and nothing else.
- **Derived layer:** `wiki/derived/`, answers and conclusions drawn from the source layer.

Information goes one way, from the sources to the source layer to the derived layer. Source layer pages never link to derived pages, and a page of this wiki is never a source.

## Pages

{{kinds}}

- `<key>` in a source page is author and year for papers (`lee2020`), site and year for web pages, and the file name for text files. Dates in file names are the day the page was made.
- File names use only `a-z`, `0-9` and hyphens. Each is unique in the whole wiki, because links name only the file.
- A `# Title` above the first section is allowed.

### Frontmatter

Every page has these fields:

- `type`: the type in the table above
- `created`, `updated`: a time with its offset, such as `2026-04-18T14:32:00+03:00`. The tool sets both
- `index_summary`: one line that says what the page is about, without `[[links]]`. The index is made from it
- `sources`: the source layer pages this page rests on, as links: `["[[source-lee2020-sourdough]]"]`. On a source page it is `[]`
- `tags`: lowercase words joined with hyphens, and not only digits: `[sourdough, rye-bread]`

Only when they apply:

- `derived_citations`: the derived pages a derived page cites, as links: `["[[derived-2026-04-18-proofing-times]]"]`. They never go into `sources`, and every derived page the text links to is listed here
- `supersedes`: on a source page, the page of the older version of the same source, as one link: `"[[source-lee2018-sourdough]]"`
- `stale: true`: newer sources may have changed what this page says. The tool sets it, and also `stale_by_citation`
- `stale_by_citation`: on a derived page, the derived pages it cites that are stale: `{path: ["[[derived-2026-04-18-proofing-times]]"]}`. Never together with `stale`
- `suppress_…: true`: a person decided that lint should stop reporting this

### Links

- A link is `[[file-name]]`, without folder and without `.md`. `[[file-name|other words]]` and `[[file-name#Section]]` work too.
- Name files outside `wiki/` as plain text, not as links.
- What stands under `## Question` is quoted: a `[[link]]` there is no link of the page.
- A line under `## Traces` is `- [[file-name]] — what the connection is`. Lines that are there stay as they are; a new line below them corrects one that is no longer right.

### Derived pages

- Under `## Factual grounding`, every claim carries a link to the page it comes from.
- `## Synthesis` builds on those claims. What compares or joins two sources belongs here.
- `## Caveats` is always there. If there are none, it says `None`.
