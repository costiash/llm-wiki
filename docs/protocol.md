# Who does what, who watches whom, and what happens when something breaks

A wiki is worked on by several programs at once: a Claude session that writes drafts, the `llm-wiki` command that checks and commits them, Claude sessions that judge them, and the driver of a batch. Any of them can die, hang or answer late. This page is the agreement between them. The states below are the ones in `src/llm_wiki/protocol.py`; a test compares the two.

## The rules

1. **Write first, then act.** A state is on the disk before the step it stands for is made. After a crash the next command finds either the state before the step, or the step under way.
2. **One place decides.** Whether a source is done is decided by one thing only: its page is live, and the ledger names it. Chat texts, exit codes and state files are hints.
3. **Every wait has an end.** Whoever starts a program watches it, and stops it when it is lost or its time is over.
4. **Whoever comes next cleans up.** Nothing has to be repaired by hand after a crash. No program of its own does the cleaning.
5. **No change without a record.** A write says what it does and why, or it is not made. See the chain of custody below.
6. **Silence is not failure.** A session that was lost gets another try. It never counts as a verdict about a draft or as the fault of a source, unless it happens again and again with the same source.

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

## When is a session lost?

A fixed time limit is wrong in one of two ways: too short for a slow day, or too long for a dead process. So the tool uses a *phi accrual failure detector* (Hayashibara and others, 2004). It learns how far apart the signs of life of a session usually are, and turns the present silence into a number:

    phi = -log10( the chance that a living session is quiet for so long )

- **phi 1**: suspicious. `status` and `batch status` show the session as `silent`. Nothing else happens.
- **phi 8**: lost. The chance to be wrong is one in 100 million, if silences are spread as usual. The session is stopped.

Measured with real sessions (Claude Code 2.1.358): while one writes, a sign comes every 0.1 seconds, and the longest silence was 5 seconds. While it waits for a command, one comes every 30 seconds. On top of what was learned come fixed allowances, because Claude Code itself notices an answer that stalls after three to five minutes and asks again, and it should get the time for that:

| State | Always fine | Smallest spread | Silent after about | Lost after about |
|---|---|---|---|---|
| starting, working | 200 s | 30 s | 4 minutes | 6 minutes |
| in a tool | 300 s | 60 s | 6 to 7 minutes | 11 minutes |

If a session says that it waits before it asks Claude again, that time is added. Time in which the watcher itself was held up, or the computer slept, counts for 5 seconds at most.

There are also hard limits, which hold for a session that is alive but does not finish: `verify_minutes`, `ingest_minutes` and `ask_minutes` in `llm-wiki.yaml`. The last one covers all attempts of one question.

A session that gave its result and does not end is stopped after 30 seconds, and its result counts.

## How a session is found again

Every session gets an id before it starts. The batch writes the id down first (for a question from outside it is the id of the question), and every program below the session has it in its environment (`LLM_WIKI_SESSIONS`), also when the session itself is gone. So three questions have an answer after any crash:

- **What still runs?** Every program with this id in that variable. It is asked to end, and killed if it does not. A chat in which somebody looks at an old session does not have it, and stays.
- **Whose operation is this?** An operation keeps the id of the session that began it. The clean-up abandons only operations of its own sessions, and never one that a person began, not even for the same source.
- **Was the write done?** An interrupted write is undone first, then the batch looks whether the page is there.

## The keeper of locks

Some things only one program may do at a time. `src/llm_wiki/keeper.py` keeps every lock of a wiki, and no other code takes one. `llm-wiki locks` says who holds what, since when, and how that ends.

| Lock | What it is for | Who holds it | After a crash | How it ends |
|---|---|---|---|---|
| batch | one batch at a time chooses sources and starts sessions | the driver of the batch | the system drops it with the program | `llm-wiki batch stop` ends it in good order, `llm-wiki batch status` shows how far it is |
| question | one worker writes the state of this question | its worker, or whoever cleans up after it | the system drops it with the program | it ends by itself when the question has an answer or its time is over |
| write | one program at a time changes files of the wiki, or undoes what was cut off | any command that writes, for a moment | the system drops it with the program | it ends by itself; who has to wait gives up after a minute |
| operation | one ingest, answer or lint pass at a time has open drafts | nobody: it is a file that names the operation, taken and given back under the lock of a write | it stays, with the drafts | it goes with `llm-wiki op commit`, or `llm-wiki lint finish`. Or a person ends it: `llm-wiki op abandon --op <id> --reason <text>` |

- **There is no server.** The first three locks belong to a program, and the system itself drops them when that program ends, also when it is killed. So none of the three outlives a crash, and nobody has to watch the keeper. Only the lock of an operation stays, because drafts hang on it.
- **One order.** A program that holds a lock never takes one that stands above it in the table. So two programs cannot wait for each other in a circle.
- **Every wait has an end.** Who does not get a lock in time says who is in the way, and changes nothing.
- **A holder shows itself.** It writes its process, its command and the time into the lock, and wipes that when it lets go. That is for people only: whether a lock is held, only the system decides.

## The chain of custody

Every step that changes the wiki adds one line to `.custody/ops.jsonl`: a new source, an ingest, a filed answer, each repair of a lint pass, a sign-off, an upgrade. The line is written in the same transaction as the change, by the only code that can write. So there is no change without a line, and no line without its change. (`adopt` copies the old sources first, and the line names them. If it is killed before that, no page and no list knows of them, and the next `adopt` goes on.) A write that says nothing about itself is refused; the one exception is an answer that begins to wait in the queue, which is no part of the wiki yet.

| In the line | What it is for |
|---|---|
| what was done, when, and the source or the question | where a page comes from |
| each verdict, the model that gave it, and every finding | what was known when the page went live |
| what sent earlier drafts back | how it got there |
| `accepted` or `decided` | that a person said yes |
| `files`: every changed file with its hash before and after | that nobody else changed a page between two steps. If the hash before is not the one that the last step left, somebody did |
| `prev`: the hash of the line before | that no line is missing or was changed. `wiki/.state/history.json` holds the hash of the last one, which no other line follows. If they do not fit, the next step shows it for good |

`llm-wiki history` reads it, for one page, one source, one step or the last ones. `llm-wiki doctor` names every gap. A gap is nothing to repair, as nobody can bring back what is missing, but a person should know. Where git brought the work of two people together, the chain goes on from an earlier line; that is named too, and is no damage.

The folder is closed for sessions of the project, like `raw/`: it holds what sessions found in drafts, and quotes from the sources. Git keeps it, so the tool takes out where on a computer the wiki is.

The model of a verifier is the one that its session named. In a chat the tool cannot know which model wrote the drafts, and in a batch it knows the name in the settings. All this finds mistakes. Somebody who writes all lines anew can make a chain that holds.

### The look after each command

The guard reads a command before it runs, and can be wrong about it. So after each one, also one that failed, a second hook looks what is there. For each session, and each agent in it, it keeps the size and times of the files that only the tool writes, in `wiki/.state/seen/`, which is about this computer only and not in git. Where they are the same as after the last command of this session, only the chain itself is read. Where they differ, one rule holds: the chain, as it is now, says which files there have to be and with which hash. Files from before there was a chain go by the lists of pages, sources and managed files. The index, the log and those lists are in no list, so in a wiki that is older than its chain only their size and time count until the tool writes them again.

So nobody hears about what the tool did. If git moved files and chain together to another step, that is said in one sentence, and the files that this step wants to be different are compared with it. While git is in the middle of a merge or a rebase that touches the wiki, that is said once, and nothing is compared until it is solved and committed. In `.custody/ops.jsonl` all lines of both sides have to stay, one side after the other, and in `wiki/.state/history.json` the end of one of them. What is in a file that both sides changed, such as the index, the log and the lists, may be in neither chain. Such files are named in one sentence, without an alarm, and what is in them then counts as right. If a command deleted the notes of its session, as `git clean` does, that is said, and everything is compared.

- **It cannot tell who did it**: the command, a person with an editor, or another program at the same time. It says so.
- **It can be late.** While a write is under way, or if there is too much to read in 3 seconds, what is left waits for the look after the next command. A command that is stopped with Esc has no look; the next one finds it. If a write was cut off, that is said once, and nothing is compared until it is undone.
- **Not in sessions that the tool starts**, such as the author in a batch: nobody would hear it, and those can only run `llm-wiki` anyway. What a person changes meanwhile is in `llm-wiki status`.
- **It begins anew** with a new session, after two days without a command, and if somebody deletes the notes between two commands. What was changed before that is in `llm-wiki status` and `llm-wiki doctor`.
- **A command in the background** has its look when it starts. What it does later is found after the next command.
- **A slow disk**: if the names in `raw/` take more than 2 seconds, `raw/` is not watched in that session. That is said once.
- **What a person changed on one branch only** is said once in a session when git switches to that branch. After a reset or a stash on the same branch it can be said again. If a person had changed a page by hand on one side of a merge, the merge can look like such a change. And if both sides had changed a file, all that happens to it from the start of the merge to its end passes as a part of it.
- **If nothing can be written in `wiki/.state/seen/`**, as on a full disk, a new session has no look and nobody hears it. `llm-wiki doctor` says it if the folder is a link or belongs to somebody else.
- **An older checkout**, from before the wiki had a chain, looks as if the chain was deleted, and is said to be.
- **Not looked at**: drafts and everything else in `.work/`, the queue in `wiki/.state/queue/`, the lock of an operation, `CHARTER.md`, `guidance/` and `llm-wiki.yaml`, which people change by hand, files of people in `raw/` and in the wiki's `.claude/`, files in `wiki/` that are no Markdown, and the project's own `.claude/`, which `llm-wiki doctor` checks.

## When Claude cannot be reached

What kind of trouble it was is decided in one place, also when a verifier had it, and only from what Claude Code itself says. The text of a source never decides it.

| What happened | What the batch does |
|---|---|
| A usage limit is reached | stops, and says when it is lifted. Not the fault of the source |
| No access: not signed in, no credit | stops. Not the fault of the source |
| Connection or server trouble | tries again after 1 and after 10 minutes, then stops. Not the fault of the source. The next batches take this source last, in case it is what breaks the way there. Of several such sources, the one that was tried last waits longest |
| A session breaks or falls silent without a reason | tries again after 1 and after 10 minutes, then the source counts as failed. If the same happens to the next source, the batch stops |
| A person works in the wiki | stops, and leaves the work of that person alone. Not the fault of the source |
| The source is too long for Claude, three failed rounds, time over, no page | the source counts as failed, the batch goes on. After two failures a person has to ask for another try |
| Three failed rounds, and the last was about neutrality | the source counts as failed, and the batch pauses |

## How an answer gets out

A question from outside the wiki is answered by a worker of its own. What its author session says is a draft, and stays one until all of this holds:

1. The page it would become passes every check that a filed page passes, and names the cited pages that are out of date.
2. A second session, started for this draft alone, ended in good order and gave a verdict in the right form, with no critical finding under any of coverage, staleness, citations and contradictions, and not unusually many minor ones ([how many that is](doubt.md)).
3. No cited page has changed since before the author began. If one has, the attempt is void and does not count; after three of those the answer is `busy`.

The verifier gets everything that is kept: the text, and the summary, the topic and the tags that the wiki's lists show. A finding is critical if somebody who only has the answer would believe or do something that the pages do not support; one is enough to send the draft back. Minor findings go out with the answer, as `remarks`: nobody has checked them, and they are not filed. If there are unusually many, the author gets the draft back too, but only as long as there is a try left. Small things alone never leave anybody without an answer: if the author breaks or the time runs out, the draft from before goes out with its remarks. If a verifier finds something critical in a later draft that answers the question it does not, because the same sentence can stand in the old one.

A verdict that says "not clean" without saying why counts as critical, even if the rest of it cannot be read; another verifier is asked only when one gave no verdict at all.

"The wiki has nothing about it" is a claim too, so the second session checks it like an answer. Here every finding sends it back, also a minor one.

Nothing that a session wrote gets out in another way. With "no answer" the one who asked gets fixed sentences only; the drafts, the findings and what a broken session said are for a person (`ask show <id> --attempts`, and `worker.log` of the question).

Then the answer gets a receipt with the hashes of the question, the answer with its remarks, and every cited page. `ask wait`, `ask show`, `queue show` and `op begin file` read an answer only together with its receipt, and refuse one that does not fit. Filing takes the text from the queue; nobody types it again.

The reasons for "no answer" are:

| Reason | What it means |
|---|---|
| `no_baseline` | nobody has signed off the sources of this wiki yet |
| `no_content` | the wiki has nothing about it, as far as two sessions could see, or it has no source yet |
| `not_verified` | three drafts did not pass |
| `timeout` | the time for one question was over |
| `busy` | somebody works on the wiki right now, or changed the cited pages again and again |
| `infra` | Claude could not be reached, or the worker died; this says nothing about the wiki |

## The states

### A write

| State | What it means | What can follow | After a crash |
|---|---|---|---|
| preparing | copies of the files before and after are being written; no page has changed | moving, undone | the copies are deleted |
| moving | tx.json is there; the files are replaced one by one | done, undone | every file that was replaced is put back |
| done | tx.json is deleted; that one step is the commit | (end) | nothing: it had ended |
| undone | everything is as it was | (end) | nothing: it had ended |

### An operation

| State | What it means | What can follow | After a crash |
|---|---|---|---|
| open | the lock names it; drafts are being written | checked, committed, abandoned | it stays open with its drafts; a person ends it with `op abandon`, a batch does so itself |
| checked | the code checks passed exactly these drafts | open, passed, abandoned | the same |
| passed | the verifiers passed exactly these drafts as well | open, committed, abandoned | the same |
| committed | the pages are live | (end) | nothing: it had ended |
| abandoned | no page changed; the drafts stay until the next operation begins | (end) | nothing: it had ended |

### A Claude session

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

| State | What it means | What can follow | After a crash |
|---|---|---|---|
| waiting | its turn has not come | running, written, given back | the next batch takes it |
| running | a session was started for it, or is about to be; the id of the session is written down first | written, failed, retrying, given back | that session is stopped and its operation abandoned; if the page is there it counts as written, if not the next batch takes the source |
| retrying | the session was lost, broke or could not reach Claude; after a pause it gets another one | running, written, given back | the next batch takes it, unless its page is there by now |
| written | its page is live | (end) | nothing: it had ended |
| failed | its session ended without a page; after the second time a person has to ask for another try | (end) | nothing: it had ended |
| given back | it could not be tried, or the batch ended first; that is no failure, and the next one takes it | (end) | nothing: it had ended |

### A batch

| State | What it means | What can follow | After a crash |
|---|---|---|---|
| running | its driver holds the lock of the batch, and the system drops that lock when the driver ends | finished, paused, stopped, cut off | the next `batch run` cleans up, writes the log entry of this one, and goes on with what is left |
| finished | every source had its turn | (end) | nothing: it had ended |
| paused | a page kept drifting from its source; what taught it that has to be repaired first | (end) | nothing: it had ended |
| stopped | a limit was reached, Claude could not be reached, or somebody ended it | (end) | nothing: it had ended |
| cut off | its driver died; the next one wrote this down | (end) | nothing: it had ended |

### A question

| State | What it means | What can follow | After a crash |
|---|---|---|---|
| begun | it is written down, and its worker starts | writing, refused | whoever waits for the answer finds the worker gone, stops what it left running, and says `infra` |
| writing | a session reads the wiki and drafts the answer | checking, refused | the same |
| checking | code checks the draft: its form, its links, and whether a page it cites is out of date | judging, writing, refused | the same |
| judging | a second session compares the draft with the pages | writing, answered, refused | the same. If the answer is in the queue already, it was verified and stays there |
| answered | the verifier found nothing serious; the answer has a receipt and waits in the queue to be filed | (end) | nothing: it had ended |
| refused | there is no verified answer, and the reason is written down | (end) | nothing: it had ended |
