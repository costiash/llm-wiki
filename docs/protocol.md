# How llm-wiki coordinates processes and recovers from crashes

A wiki is touched by several programs at once: a Claude session writing drafts, the `llm-wiki` CLI checking and committing them, independent Claude verifier sessions judging them, and the batch driver. Any of them can crash, hang, or answer late. This document is the agreement between them. The lock and state tables below match `src/llm_wiki/protocol.py` verbatim, and automated tests check that they stay identical.

## TL;DR

- **Six rules govern every operation:** write state before acting, keep one source of truth, bound every wait, clean up on the next command, record every write in the custody chain, and treat silence as retryable rather than a content failure.
- **No lock server:** three locks (`batch`, `question`, `write`) are OS file locks dropped automatically when their process dies. Only `operation` persists on disk because staged drafts belong to it.
- **Strict lock order:** a holder of one lock never acquires a lock listed above it, preventing deadlocks.
- **Adaptive liveness detection:** a phi accrual failure detector (Hayashibara et al., 2004) separates slow Claude sessions from dead ones using measured output intervals plus safety allowances.
- **Atomic commits with hash-chained custody:** every lasting change writes `tx.json` first and appends a linked line to `.custody/ops.jsonl` in the same transaction.

## The six rules

1. **Write first, then act.** State hits disk before the step it represents runs. After a crash, the next command sees either the state before the step or the step in progress.
2. **One place decides.** Whether a source is done depends on one fact: its page is live and the ledger names it. Chat transcripts, exit codes, and helper files are hints.
3. **Every wait has an end.** Whoever spawns a process watches it and stops it when it goes silent for too long or hits its time limit.
4. **Whoever comes next cleans up.** Nothing waits for manual repair after a crash, and no background daemon exists to clean up.
5. **No change without a record.** Every write declares what it does and why, or it is refused. See [The chain of custody](#the-chain-of-custody).
6. **Silence is not failure.** A lost session gets another try. It never counts as a content verdict or as the fault of a source unless it keeps repeating on that same source.

## Who watches whom

| Who | Is watched by | Sign of life | If it is lost |
|---|---|---|---|
| A verifier | `op verify`, `lint apply`, `doctor` | its output grows | stopped, and asked once more if there is time; then "no verdict", which is no failed round |
| The author in a batch | the driver of the batch | its output grows, also every 30 seconds while it waits for a command | stopped, its operation abandoned, tried again after 1 and after 10 minutes, then the source counts as failed |
| The author or the verifier of an `ask` | the worker of that question | its output grows | stopped and asked again at once; if that one is lost too, again after 10 seconds and after 1 minute, two sessions each time. Then the question ends with `infra`, or with `timeout` if its time is over before that. That is never an attempt, and never a verdict |
| The worker of an `ask` | `ask wait` and `ask show`, through the lock that the system drops when it ends, and the time it began | the lock | whoever looks stops what it left running, and says `infra`. A worker that still holds its lock five minutes after its time was over hangs: it is stopped, and the question ends with `timeout` |
| An audit in the project | the person in the chat | - | nothing to clean up. It has no state of its own: each step reads the checked answers again and repeats the checks before it. Each question carries the id of its audit where no session can change it, and the tool itself puts in the caveats, the questions without an answer and the sources. The answers it got wait in the queue, and its folder goes after 30 days |
| The driver of a batch | the system, which drops its lock when it ends | the lock | the next `batch run` stops what it left running, writes its log entry, and goes on |
| An operation in a chat | the person; `status` shows it | - | it stays open with its drafts until a person uses `op abandon` |
| A write | the next command that writes | - | undone, or finished if it was already committed |
| A shell command in a session of the wiki or of the project | `llm-wiki guard` before it, `llm-wiki guard --after` after it | - | what was changed past the tool is said to the person and to Claude, and nothing is put back. More below, under the chain of custody |
| An install, an upgrade or an uninstall | the next command that writes | - | it is one write, also for the files in the project's `.claude/`, so it is undone like any other. `init` puts the whole wiki in its place first; if it is cut off before the project's side, `doctor` says so and `llm-wiki upgrade` adds it |
| Taking over an older wiki | `status`, `doctor` or the same `adopt` again | - | the files of the sources come first, each one whole, then the pages and all records in one write. Cut off in between, the same `adopt` goes on: it takes the files that are there already and are the right ones |

## Liveness: telling a slow session from a lost one

A fixed timeout fails in both directions: too short on a slow day, too long for a dead process. The tool uses a *phi accrual failure detector* (Hayashibara and others, 2004). It learns how far apart a session's signs of life usually arrive and turns the current silence into a suspicion score:

```text
phi = -log10( the chance that a living session is quiet for so long )
```

- **phi 1 (suspicious):** `status` and `batch status` display the session as `silent`. Nothing is killed.
- **phi 8 (lost):** assuming normal spacing, the chance of a false alarm is 1 in 100 million. The session is stopped.

Measured with real sessions (Claude Code 2.1.358): while writing, output arrives every 0.1 seconds, with a longest silence of 5 seconds. While waiting on a command, output arrives every 30 seconds. Fixed allowances sit on top of what is learned so Claude Code has room for its own three-to-five-minute stall retry:

| State | Always fine | Smallest spread | Silent after about | Lost after about |
|---|---|---|---|---|
| starting, working | 200 s | 30 s | 4 minutes | 6 minutes |
| in a tool | 300 s | 60 s | 6 to 7 minutes | 11 minutes |

When a session reports that it is waiting before retrying Claude, that wait is added. Time spent suspended or while the watcher itself was stalled counts for at most 5 seconds.

Hard limits also apply to sessions that stay alive without finishing: `verify_minutes`, `ingest_minutes`, and `ask_minutes` in `llm-wiki.yaml` (`ask_minutes` covers all attempts for one question). A session that has returned its result but fails to exit is stopped after 30 seconds, and its result still counts.

## Finding orphaned sessions

Every session receives a unique ID before it starts. The batch records that ID first (for an external question, it is the question ID), and every child process inherits it in the `LLM_WIKI_SESSIONS` environment variable. That answers three questions after any crash:

- **What still runs?** Every process carrying that ID in `LLM_WIKI_SESSIONS`. It is asked to terminate and killed if it refuses. A human chat resuming an old session does not carry the variable and is left alone.
- **Whose operation is this?** Operations store the ID of the session that opened them. Cleanup only abandons operations started by its own sessions, never one started by a person (even for the same source).
- **Was the write done?** Interrupted writes are undone first; only then does the batch check whether the page exists.

## Locks and acquisition order

All locks live in `src/llm_wiki/keeper.py`; no other module calls `fcntl`. Run `llm-wiki locks` to see current holders, start times, and how each lock ends.

```mermaid
flowchart LR
    b["1. batch (.work/batch/lock)"] --> q["2. question (.work/asks/id/lock)"]
    q --> w["3. write (wiki/.state/ledger.lock)"]
    w --> o["4. operation (wiki/.state/op-lock.json)"]
```

A process holding a lock may acquire a lock further to the right, never one to the left.

| Lock | What it is for | Who holds it | After a crash | How it ends |
|---|---|---|---|---|
| batch | one batch at a time chooses sources and starts sessions | the driver of the batch | the system drops it with the program | `llm-wiki batch stop` ends it in good order, `llm-wiki batch status` shows how far it is |
| question | one worker writes the state of this question | its worker, or whoever cleans up after it | the system drops it with the program | it ends by itself when the question has an answer or its time is over |
| write | one program at a time changes files of the wiki, or undoes what was cut off | any command that writes, for a moment | the system drops it with the program | it ends by itself; who has to wait gives up after a minute |
| operation | one ingest, answer or lint pass at a time has open drafts | nobody: it is a file that names the operation, taken and given back under the lock of a write | it stays, with the drafts | it goes with `llm-wiki op commit`, or `llm-wiki lint finish`. Or a person ends it: `llm-wiki op abandon --op <id> --reason <text>` |

- **No lock server.** The first three locks are held by OS processes and dropped automatically on exit or kill. Only the `operation` lock persists as a file because staged drafts depend on it.
- **One order.** A program holding a lock never acquires one listed above it in the table, preventing deadlocks.
- **Bounded waits.** Any caller that cannot acquire a lock in time reports who holds it and changes nothing.
- **Readable holder cards.** Lock holders write their PID, command, and start time into the lock file and clear it on release. This metadata is for humans only; the OS decides whether the lock is actually held.

## The chain of custody

Every lasting wiki change appends one JSON line to `.custody/ops.jsonl`: a new source, an ingest, a filed answer, a lint repair, a sign-off, or an upgrade. The line is written inside the same transaction by the only module allowed to write. No change happens without a line, and no line happens without a change. (`adopt` copies source files first and names them in the line; if interrupted earlier, no page or ledger references them and re-running `adopt` resumes.) Any write without a step description is refused, except writing a newly verified answer into the waiting queue (which is not part of the live wiki yet).

| Field | Purpose |
|---|---|
| what was done, when, and the source or question | provenance of each page |
| each verdict, the model that gave it, and every finding | what was known when the page went live |
| what sent earlier drafts back | history of failed rounds |
| `accepted` or `decided` | record of human sign-off or partial acceptance |
| `files`: each changed file with hashes before and after | detects out-of-band edits between two steps |
| `prev`: hash of the preceding line | detects missing or altered lines; `wiki/.state/history.json` pins the final hash |

`llm-wiki history` reads the chain for a page, source, operation ID, or recent steps. `llm-wiki doctor` reports every gap. Gaps cannot be fabricated back, though merged git histories where the chain branches from an earlier line are flagged distinctly as normal merges rather than damage.

`.custody/` is blocked for project sessions (like `raw/`) because it stores verifier findings and source quotes. Git tracks it, so local machine paths are stripped before writing. Verifier model names come from what the session reports; in interactive chats the tool cannot verify the author model, while batches record the configured model. The chain catches accidents and drift, not an attacker rewriting the entire ledger from scratch.

### Post-command watch (`llm-wiki guard --after`)

Because the pre-command guard reads shell commands statically, it can miss side effects. After every command (including failed ones), a second hook checks managed files against per-session stat caches in `wiki/.state/seen/` (local only, gitignored). When sizes and timestamps match the previous command in that session, only the custody chain itself is checked. When they differ, the chain defines the expected hashes (falling back to page, source, and managed-file ledgers for pre-chain files). For wikis older than their chain, `index.md`, `log.md`, and those ledgers rely on size and timestamp until rewritten by the tool.

- **Tool writes stay quiet.** Moving files and chain together via git (checkout, pull, reset) is reported once in one sentence, and expected files are compared against the target step. During a git merge or rebase touching the wiki, checking pauses until conflicts are resolved and committed; `.custody/ops.jsonl` must keep lines from both sides sequentially, and `wiki/.state/history.json` must hold the tip of one side. Files edited on both sides (such as index, log, and ledgers) are noted calmly and accepted. Deleted session notes (for example after `git clean`) trigger a full comparison against the chain.
- **No blame assignment.** The watch cannot distinguish whether a change came from the command, a human editor, or another process, and says so.
- **Bounded latency.** If a write is active or reading exceeds 3 seconds, remaining files defer to the next command. Commands canceled with Esc are caught by the next command. Interrupted writes pause comparisons until recovered.
- **Skipped in tool-started sessions.** Batch authors can only run `llm-wiki` and have no human watching them; concurrent human edits show up in `llm-wiki status`.
- **Fresh start conditions.** Watching resets for a new session, after 2 days idle, or if session notes are deleted. Prior changes surface in `llm-wiki status` and `llm-wiki doctor`.
- **Background commands** are checked when launched; later side effects show up after the next command.
- **Slow disks:** if scanning `raw/` takes over 2 seconds, `raw/` is skipped for that session (announced once).
- **Branch-only hand edits** are reported once when switching onto that branch (and can reappear after a reset or stash on the same branch). A manual edit on one side of a merge can appear as a hand edit; changes to conflicted files during an active merge pass as part of that merge.
- **Unwritable `wiki/.state/seen/`** (such as a full disk) disables watching for new sessions. `llm-wiki doctor` warns if the directory is a symlink or owned by another user.
- **Pre-chain checkouts** look like a deleted chain and are reported as such.
- **Not watched:** drafts and `.work/`, `wiki/.state/queue/`, the operation lock, user-editable files (`CHARTER.md`, `guidance/`, `llm-wiki.yaml`), user files in `raw/` and the wiki's `.claude/`, non-Markdown files in `wiki/`, and the project's `.claude/` (checked by `llm-wiki doctor`).

## Handling Claude outages and failures

Failure classification happens in one place (including for verifiers) using only what Claude Code itself reports, never source text.

| What happened | What the batch does |
|---|---|
| A usage limit is reached | stops, and says when it is lifted. Not the fault of the source |
| No access: not signed in, no credit | stops. Not the fault of the source |
| Connection or server trouble | tries again after 1 and after 10 minutes, then stops. Not the fault of the source. The next batches take this source last, in case it is what breaks the way there. Of several such sources, the one that was tried last waits longest |
| A session breaks or falls silent without a reason | tries again after 1 and after 10 minutes, then the source counts as failed. If the same happens to the next source, the batch stops |
| A person works in the wiki | stops, and leaves the work of that person alone. Not the fault of the source |
| The source is too long for Claude, three failed rounds, time over, no page | the source counts as failed, the batch goes on. After two failures a person has to ask for another try |
| Three failed rounds, and the last was about neutrality | the source counts as failed, and the batch pauses |

## How an external answer gets out

Questions from outside the wiki run inside a dedicated worker. An author draft stays hidden until all three conditions hold:

1. The page it would become passes every form, link, and schema check required of filed pages, and names any cited pages that are stale.
2. A fresh verifier session exits cleanly with a valid verdict containing zero critical findings (across coverage, staleness, citations, and contradictions) and an acceptable count of minor remarks (see [doubt.md](doubt.md)).
3. No cited page changed after the author started. If one did, the attempt is void and not counted; after three voids, the question returns `busy`.

The verifier inspects everything kept: body text, index summary, topic, and tags. A finding is critical if someone reading only the answer would believe or do something unsupported by the pages; one critical finding sends the draft back. Minor findings ship with the answer as `remarks` (unchecked and not filed). Unusually many minor findings also trigger a retry while attempts remain, though minor remarks alone never leave the caller without an answer: if a later author attempt breaks or times out, the earlier draft goes out with its remarks (unless a verifier found a critical issue in a newer draft answering the question, since the same flaw could live in the older draft).

A verdict reporting "not clean" without a reason counts as critical even if the rest is unreadable; another verifier is summoned only when one yields no verdict at all. Saying "the wiki has nothing about it" is also a claim and goes through the same verifier, where even a minor finding sends it back.

Nothing written by a session escapes on refusal: callers receive fixed strings only, while rejected drafts, findings, and logs stay available to humans via `ask show <id> --attempts` and the question's `worker.log`.

Accepted answers receive a receipt hashing the question, the answer with its remarks, and every cited page. `ask wait`, `ask show`, `queue show`, and `op begin file` verify the receipt before reading and refuse mismatches. Filing copies the verified text straight from the queue.

| Reason | What it means |
|---|---|
| `no_baseline` | nobody has signed off the sources of this wiki yet |
| `no_content` | the wiki has nothing about it, as far as two sessions could see, or it has no source yet |
| `not_verified` | three drafts did not pass |
| `timeout` | the time for one question was over |
| `busy` | somebody works on the wiki right now, or changed the cited pages again and again |
| `infra` | Claude could not be reached, or the worker died; this says nothing about the wiki |

## State machines

Every state table below matches `src/llm_wiki/protocol.py` verbatim.

### A write

```mermaid
stateDiagram-v2
    [*] --> preparing
    preparing --> moving
    preparing --> undone
    moving --> done
    moving --> undone
    done --> [*]
    undone --> [*]
```

| State | What it means | What can follow | After a crash |
|---|---|---|---|
| preparing | copies of the files before and after are being written; no page has changed | moving, undone | the copies are deleted |
| moving | tx.json is there; the files are replaced one by one | done, undone | every file that was replaced is put back |
| done | tx.json is deleted; that one step is the commit | (end) | nothing: it had ended |
| undone | everything is as it was | (end) | nothing: it had ended |

### An operation

```mermaid
stateDiagram-v2
    [*] --> open
    open --> checked
    checked --> open
    checked --> passed
    passed --> open
    open --> committed
    passed --> committed
    open --> abandoned
    checked --> abandoned
    passed --> abandoned
    committed --> [*]
    abandoned --> [*]
```

| State | What it means | What can follow | After a crash |
|---|---|---|---|
| open | the lock names it; drafts are being written | checked, committed, abandoned | it stays open with its drafts; a person ends it with `op abandon`, a batch does so itself |
| checked | the code checks passed exactly these drafts | open, passed, abandoned | the same |
| passed | the verifiers passed exactly these drafts as well | open, committed, abandoned | the same |
| committed | the pages are live | (end) | nothing: it had ended |
| abandoned | no page changed; the drafts stay until the next operation begins | (end) | nothing: it had ended |

### A Claude session

```mermaid
stateDiagram-v2
    [*] --> starting
    starting --> working
    starting --> in_a_tool: "in a tool"
    starting --> silent
    working --> in_a_tool: "in a tool"
    in_a_tool --> working
    working --> silent
    in_a_tool --> silent
    silent --> starting
    silent --> working
    silent --> in_a_tool: "in a tool"
    starting --> ended
    working --> ended
    in_a_tool --> ended
    silent --> ended
    state "Terminal states: answered, troubled, lost, too late, stopped" as ended
    ended --> [*]
```

| State | What it means | What can follow | After a crash |
|---|---|---|---|
| starting | the process runs and has said nothing yet | working, in a tool, silent, answered, troubled, lost, too late, stopped | a verifier ends with the command that started it; the author in a batch is found by the id of its session, and stopped |
| working | it reads, thinks or writes, and its output grows | in a tool, silent, answered, troubled, lost, too late, stopped | the same |
| in a tool | it waits for a command or a helper it started | working, silent, answered, troubled, lost, too late, stopped | the same |
| silent | it has been quiet for longer than usual; only shown | starting, working, in a tool, answered, troubled, lost, too late, stopped | the same |
| answered | it ended in good order | (end) | nothing: it had ended |
| troubled | it ended with an error: a limit, the sign-in, or trouble on the way to Claude | (end) | nothing: it had ended |
| lost | it was quiet for so long that it counts as gone, and was stopped | (end) | nothing: it had ended |
| too late | its time was over, and it was stopped | (end) | nothing: it had ended |
| stopped | somebody asked the tool to end | (end) | nothing: it had ended |

### A source in a batch

```mermaid
stateDiagram-v2
    [*] --> waiting
    waiting --> running
    waiting --> written
    waiting --> given_back: "given back"
    running --> written
    running --> failed
    running --> retrying
    running --> given_back: "given back"
    retrying --> running
    retrying --> written
    retrying --> given_back: "given back"
    written --> [*]
    failed --> [*]
    given_back --> [*]
```

| State | What it means | What can follow | After a crash |
|---|---|---|---|
| waiting | its turn has not come | running, written, given back | the next batch takes it |
| running | a session was started for it, or is about to be; the id of the session is written down first | written, failed, retrying, given back | that session is stopped and its operation abandoned; if the page is there it counts as written, if not the next batch takes the source |
| retrying | the session was lost, broke or could not reach Claude; after a pause it gets another one | running, written, given back | the next batch takes it, unless its page is there by now |
| written | its page is live | (end) | nothing: it had ended |
| failed | its session ended without a page; after the second time a person has to ask for another try | (end) | nothing: it had ended |
| given back | it could not be tried, or the batch ended first; that is no failure, and the next one takes it | (end) | nothing: it had ended |

### A batch

```mermaid
stateDiagram-v2
    [*] --> running
    running --> finished
    running --> paused
    running --> stopped
    running --> cut_off: "cut off"
    finished --> [*]
    paused --> [*]
    stopped --> [*]
    cut_off --> [*]
```

| State | What it means | What can follow | After a crash |
|---|---|---|---|
| running | its driver holds the lock of the batch, and the system drops that lock when the driver ends | finished, paused, stopped, cut off | the next `batch run` cleans up, writes the log entry of this one, and goes on with what is left |
| finished | every source had its turn | (end) | nothing: it had ended |
| paused | a page kept drifting from its source; what taught it that has to be repaired first | (end) | nothing: it had ended |
| stopped | a limit was reached, Claude could not be reached, or somebody ended it | (end) | nothing: it had ended |
| cut off | its driver died; the next one wrote this down | (end) | nothing: it had ended |

### A question

```mermaid
stateDiagram-v2
    [*] --> begun
    begun --> writing
    begun --> refused
    writing --> checking
    writing --> refused
    checking --> judging
    checking --> writing
    checking --> refused
    judging --> writing
    judging --> answered
    judging --> refused
    answered --> [*]
    refused --> [*]
```

| State | What it means | What can follow | After a crash |
|---|---|---|---|
| begun | it is written down, and its worker starts | writing, refused | whoever waits for the answer finds the worker gone, stops what it left running, and says `infra` |
| writing | a session reads the wiki and drafts the answer | checking, refused | the same |
| checking | code checks the draft: its form, its links, and whether a page it cites is out of date | judging, writing, refused | the same |
| judging | a second session compares the draft with the pages | writing, answered, refused | the same. If the answer is in the queue already, it was verified and stays there |
| answered | the verifier found nothing serious; the answer has a receipt and waits in the queue to be filed | (end) | nothing: it had ended |
| refused | there is no verified answer, and the reason is written down | (end) | nothing: it had ended |
