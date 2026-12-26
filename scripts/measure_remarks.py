"""Measure what the checker of answers remarks, to find out how many small remarks a sound answer usually gets.

The numbers in src/llm_wiki/ask/doubt.py come from this. Run it again when the models or the rules of the checker
change. It starts real Claude sessions, the same that answer and check a question. Each step writes one file per
session and leaves out what is there already, so it goes on where it was stopped:

    measure_remarks.py setup <older wiki>    make a wiki to measure in, and take over the pages of an older one
    measure_remarks.py draft <questions>     let the author answer each question (JSON: a list of {id, text})
    measure_remarks.py check --times 4       let that many checkers look at each draft, none knows of the others
    measure_remarks.py repair                let the author repair each draft after what the first checker said
    measure_remarks.py plant <drafts>        take in drafts with a planted mistake (JSON: a list of {id, base, draft})

What is measured is in the texts of that wiki, so all of it stays in a folder that git ignores.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from llm_wiki import state
from llm_wiki.ask import record, worker
from llm_wiki.ask.draft import Draft, Remark
from llm_wiki.ask.record import Ask, Attempt
from llm_wiki.install import init
from llm_wiki.state import Wiki

HOME = Path(__file__).resolve().parents[1] / ".mypy_cache" / "remarks"
SECONDS = 1500


def _worker(wiki: Wiki, name: str, question: str) -> worker._Worker:
    """Return a worker as a real question has it. Each has a folder of its own, because many run at the same time."""
    ask = Ask(f"20000101-000000-{hashlib.sha256(name.encode()).hexdigest()[:6]}", question, "")
    record.folder(wiki.vault, ask.id).mkdir(parents=True, exist_ok=True)
    return worker._Worker(wiki, ask, time.monotonic() + SECONDS)  # noqa: SLF001


def _all(jobs: dict[str, Callable[[], object]], folder: Path, at_once: int) -> None:
    """Do every job whose file is not there yet."""
    folder.mkdir(parents=True, exist_ok=True)
    left = {name: job for name, job in jobs.items() if not (folder / f"{name}.json").exists()}
    print(f"{folder.name}: {len(jobs) - len(left)} are there, {len(left)} to do", flush=True)
    with ThreadPoolExecutor(at_once) as pool:
        running = {pool.submit(job): name for name, job in left.items()}
        for done, future in enumerate(as_completed(running), 1):
            name = running[future]
            if error := future.exception():
                print(f"{done}/{len(left)} {name}: {type(error).__name__}: {str(error)[:200]}", flush=True)
                continue
            state.replace_file(folder / f"{name}.json", state.dump_json(future.result()))
            print(f"{done}/{len(left)} {name}", flush=True)


def _load(folder: Path) -> dict[str, Any]:
    return {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted(folder.glob("*.json"))}


def _draft(wiki: Wiki, name: str, question: str, last: Attempt | None = None) -> dict[str, object]:
    """Let the author write, and again if the code finds something, as for a real question."""
    working, code = _worker(wiki, name, question), 0
    while True:
        draft = working._draft(last)  # noqa: SLF001
        problems = worker.check(wiki, question, draft) if draft.says_something else []
        if not problems or code == worker.ATTEMPTS:
            return {"question": question, "draft": asdict(draft), "sent_back_by_code": code, "problems": problems}
        code += 1
        last = Attempt(asdict(draft), record.CODE, problems)


def _check(wiki: Wiki, name: str, there: dict[str, Any]) -> list[dict[str, str]]:
    return [asdict(remark) for remark in _worker(wiki, name, there["question"])._judge(Draft.read(there["draft"]))]  # noqa: SLF001


def _setup(older: Path) -> None:
    project = HOME / "archive"
    project.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)  # so that the ignore rules around it do not count
    (project / "README.md").write_text("An archive.\n", encoding="utf-8")
    init.write(init.plan(project, name="Archive"))
    subprocess.run([state.open_wiki(project).vault.launcher, "adopt", older.resolve()], cwd=project, check=True)


def _checks(drafts: Iterable[str], times: int) -> dict[str, str]:
    return {f"{name}.{number}": name for name in drafts for number in range(1, times + 1)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["setup", "draft", "check", "repair", "plant"])
    parser.add_argument("file", type=Path, nargs="?")
    parser.add_argument("--times", type=int, default=4)
    parser.add_argument("--at-once", type=int, default=10)
    parser.add_argument("--only", default="*", help="a pattern for the names of the drafts, such as *.p")
    options = parser.parse_args()
    if options.step == "setup":
        _setup(options.file)
        return
    wiki = state.open_wiki(HOME / "archive")
    drafts = _load(HOME / "drafts")
    jobs: dict[str, Callable[[], object]] = {}
    if options.step == "draft":
        for each in json.loads(options.file.read_text(encoding="utf-8")):
            jobs[f"{each['id']}.a"] = partial(_draft, wiki, f"{each['id']}.a", each["text"])
        _all(jobs, HOME / "drafts", options.at_once)
    elif options.step == "check":
        good = [name for name, there in drafts.items() if fnmatch.fnmatch(name, options.only) and not there["problems"]
                and there["draft"]["factual_grounding"]]
        for name, draft in _checks(good, options.times).items():
            jobs[name] = partial(_check, wiki, name, drafts[draft])
        _all(jobs, HOME / "checks", options.at_once)
    elif options.step == "repair":
        checks = _load(HOME / "checks")
        for name, there in drafts.items():
            remarks = checks.get(f"{name}.1")
            if name.endswith(".a") and remarks:
                last = Attempt(there["draft"], record.VERIFIER, [str(Remark(**each)) for each in remarks])
                after = f"{name.removesuffix('.a')}.b"
                jobs[after] = partial(_draft, wiki, after, there["question"], last)
        _all(jobs, HOME / "drafts", options.at_once)
    else:
        for each in json.loads(options.file.read_text(encoding="utf-8")):
            there = {**drafts[each["base"]], "draft": each["draft"], "base": each["base"]}
            there["problems"] = worker.check(wiki, there["question"], Draft.read(each["draft"]))
            state.replace_file(HOME / "drafts" / f"{each['id']}.json", state.dump_json(there))
            print(each["id"], there["problems"] or "passes the checks of the code")


if __name__ == "__main__":
    main()
