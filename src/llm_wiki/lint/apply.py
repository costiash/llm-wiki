"""Settling what a lint pass found. Each repair is one write, whole or not at all, under the lock of the pass."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field

from llm_wiki import clock, log, ops, pages, rules, schema, state, tx, validate, verdict, verify
from llm_wiki.errors import RefusedError
from llm_wiki.lint import detect, findings, links, passes
from llm_wiki.lint.findings import AGENT, ASKED, AUTOMATIC, DONE, LEFT, OPEN, PERSON, REJECTED, Finding, Pass
from llm_wiki.pages import Page
from llm_wiki.paths import DERIVED_PREFIX
from llm_wiki.rules import LINT
from llm_wiki.state import Operation, Wiki
from llm_wiki.tx import Change, Writer

MAX_FAILED = 2  # after that, a person looks at it
_WITH_TO = {"broken-link", "front-link", "orphan", "stub", "near-duplicate", "tag-synonyms"}


@dataclass
class Repair:
    """What one repair does to the pages."""

    # Slug -> the new text.
    pages: dict[str, str] = field(default_factory=dict)
    deleted: list[str] = field(default_factory=list)
    # Pages written by an agent and read by a verifier, or taken as they are by a person.
    vouched: frozenset[str] = frozenset()
    verdicts: list[str] = field(default_factory=list)
    # The same for the history, with all that was found.
    checked: Mapping[str, object] = field(default_factory=dict)
    # It is made of the drafts in staging.
    drafted: bool = False


@dataclass(frozen=True)
class Choice:
    """What a person said besides yes."""

    to: str | None = None
    delete: Sequence[str] = ()
    accept_partial: bool = False

    @property
    def is_for_one(self) -> bool:
        return self.to is not None or bool(self.delete)


@dataclass(frozen=True)
class _Work:
    """What a repair is made from."""

    wiki: Wiki
    finding: Finding
    choice: Choice
    live: Mapping[str, Page]


@dataclass(frozen=True)
class _Open:
    """The open pass, while the write lock is held."""

    wiki: Wiki
    writer: Writer
    operation: Operation
    this: Pass


@contextmanager
def _open(wiki: Wiki, op_id: str) -> Iterator[_Open]:
    with tx.writing(wiki.vault) as writer:
        operation = passes.opened(wiki.vault, op_id)
        this = findings.load(wiki.vault, op_id)
        if not this.looked:
            raise RefusedError("run `lint detect` first")
        yield _Open(wiki, writer, operation, this)


def automatic(wiki: Wiki, op_id: str) -> list[str]:
    """Repair everything that needs nobody's word."""
    with _open(wiki, op_id) as now:
        todo = [(finding.number, finding.kind) for finding in now.this.open() if finding.about.group == AUTOMATIC]
    said = []
    for number, kind in todo:
        try:
            said.append(_settle(wiki, op_id, number, Choice(), ""))
        except RefusedError as error:  # noqa: PERF203 - each item counts for itself
            if kind == "index":
                raise
            with _open(wiki, op_id) as now:
                finding = now.this.find(number)
                finding.state = LEFT
                finding.details.append(log.one_line(str(error)))
                findings.save(wiki.vault, op_id, now.this)
            said.append(f"{number}: left to a person: {error}")
    return said


def approved(wiki: Wiki, op_id: str, numbers: Sequence[int], choice: Choice) -> list[str]:
    """Do what a person said yes to, one after the other. What cannot be done stops nothing else."""
    todo = list(dict.fromkeys(numbers))
    with _open(wiki, op_id) as now:
        chosen = [_open_item(now.this, number, PERSON) for number in todo]
    for finding in chosen:
        if choice.to is not None and finding.kind not in _WITH_TO:
            raise RefusedError(f"--to says nothing about item {finding.number} ({finding.kind})")
        if choice.delete and finding.kind != "near-duplicate":
            raise RefusedError(f"--delete says nothing about item {finding.number} ({finding.kind}): "
                               f"{finding.about.yes}")
    if len(chosen) > 1 and choice.is_for_one:
        raise RefusedError("--to and --delete are about one item; approve the others in a command of their own")
    if len(chosen) > 1 and (written := [finding.number for finding in chosen if finding.about.drafts]):
        raise RefusedError(f"for {', '.join(map(str, written))} there have to be drafts in staging, and drafts are for "
                           "one item at a time; approve each of them in a command of its own")
    return _each(todo, lambda number: _settle(wiki, op_id, number, choice, "Approved by a person"))


def _each(numbers: Sequence[int], settle: Callable[[int], str]) -> list[str]:
    """Settle some items. Each counts for itself, and what was done is said also if another one is refused."""
    said, refused = [], []
    for number in dict.fromkeys(numbers):
        try:
            said.append(settle(number))
        except RefusedError as error:  # noqa: PERF203 - see above
            if len(set(numbers)) == 1:
                raise
            refused.append(f"{number}: {error}")
    if refused:
        raise RefusedError("\n".join([*said, "not done:"]), refused)
    return said


def repaired(wiki: Wiki, op_id: str, number: int, *, accept_partial: bool = False) -> str:
    """Take the drafts live with which the agent repairs what it judged itself."""
    with _open(wiki, op_id) as now:
        _open_item(now.this, number, AGENT)
    return _settle(wiki, op_id, number, Choice(accept_partial=accept_partial), "")


def _open_item(this: Pass, number: int, group: str) -> Finding:
    finding = this.find(number)
    if finding.state != OPEN:
        raise RefusedError(f"item {number} is settled already: {finding.state}")
    if finding.about.group != group:
        how = {AUTOMATIC: "`lint apply` repairs it without asking", PERSON: "a person decides about it: --approved, "
               "--rejected or --refresh", AGENT: "you repair it with --repaired, or say why it is fine with --fine"}
        raise RefusedError(f"item {number} ({finding.kind}) is settled in another way: "
                           f"{how.get(finding.about.group, 'nothing here repairs it, it is only shown')}")
    return finding


def _settle(wiki: Wiki, op_id: str, number: int, choice: Choice, who: str) -> str:
    """Make one repair and write it."""
    vault = wiki.vault
    with _open(wiki, op_id) as now:
        finding = now.this.find(number)
        drafted = finding.about.drafts or (finding.kind == "outside" and _needs_draft(wiki, finding.pages[0]) and (
            state.staging_folder(vault, op_id) / f"{finding.pages[0]}.md").is_file())
        _refuse_if_changed(wiki, finding)
    if drafted:
        _have_judged(wiki, op_id, finding, choice)
    with _open(wiki, op_id) as now:
        finding = _open_item(now.this, number, finding.about.group)
        _refuse_if_changed(wiki, finding)
        work = _Work(wiki, finding, choice, pages.load_all(vault))
        repair = _with_drafts(work, now.operation) if drafted else _REPAIRS[finding.kind](work)
        finding.state = DONE
        return _write(now, work, repair, who)


def _refuse_if_changed(wiki: Wiki, finding: Finding) -> None:
    """Refuse a yes that was given to another text than the one that is live now."""
    changed = [slug for slug, seen in finding.seen.items()
               if state.sha256(state.read_bytes(wiki.vault.page(slug)) or b"") != seen]
    if finding.about.group == PERSON and changed:
        raise RefusedError(f"{', '.join(changed)} changed after the last look, so nobody has said yes to what is there "
                           f"now. Use `lint detect` again, and ask about item {finding.number} anew if it is still "
                           "listed")


# Drafts: an agent wrote them, so the checks and a verifier have to pass them.


def _have_judged(wiki: Wiki, op_id: str, finding: Finding, choice: Choice) -> None:
    ops.check(wiki, op_id)
    operation = state.load_operation(wiki.vault, op_id)
    files = state.staged_files(wiki.vault, op_id)
    # Before a verifier spends minutes on drafts that cannot go live for this item.
    _fitting(_Work(wiki, finding, choice, pages.load_all(wiki.vault)), operation, files)
    try:
        verify.run(wiki, op_id)
    except ops.FailedRepairError as error:
        with _open(wiki, op_id) as now:
            again = now.this.find(finding.number)
            again.failed += again.failed_on != state.digest(files)
            again.failed_on = state.digest(files)
            left = again.about.group == AGENT and again.failed >= MAX_FAILED
            again.state = LEFT if left else again.state
            now.writer.apply(findings.saving(wiki.vault, op_id, now.this), ops.noting(
                wiki, now.operation, "sent back", {"item": finding.kind, "pages": finding.pages,
                                                   "reason": str(error).encode("utf-8", "replace").decode()}))
        raise RefusedError(f"{error}" + (
            f"\nThat was the second time, so item {finding.number} is left to a person. Take the drafts out with "
            "`op drop`, and say in your report what is still wrong" if left else "")) from error


def _with_drafts(work: _Work, operation: Operation) -> Repair:
    finding = work.finding
    files = state.staged_files(work.wiki.vault, operation.id)
    digest = state.digest(files)
    if not operation.passed.get(ops.VALIDATE) == operation.passed.get(ops.VERIFY) == digest:
        raise RefusedError("staging changed after the verifier read it; run this again")
    judges = rules.of(operation).judges(files)
    said = {agent: operation.verdicts.get(f"{agent} {digest}") for agent in judges}
    if any(each in {None, rules.VERIFIERS[agent].bad} for agent, each in said.items()):
        raise RefusedError("the verifier has not passed exactly these drafts; run this again")
    if said.get("citation-verifier") == rules.PARTIAL and not work.choice.accept_partial:
        raise RefusedError("the citation check found small gaps. A person decides whether the page goes live with "
                           "them: show them the findings, and if they agree, use --accept-partial")
    staged = _fitting(work, operation, files)
    texts = {slug: page.text for slug, page in staged.items()}
    verdicts = [f"{agent.split('-')[0].capitalize()}: {each}" for agent, each in said.items()]
    checked = verdict.for_history(work.wiki.vault, operation, digest, said)
    checked |= {"accepted": True} if said.get("citation-verifier") == rules.PARTIAL else {}
    if finding.kind != "duplicate":
        return Repair(texts, [], frozenset(texts), verdicts, checked, drafted=True)
    repair = _deleting(work, finding.pages[1:], finding.pages[0], drafts=staged)
    return Repair(repair.pages, repair.deleted, frozenset(texts), verdicts, checked, drafted=True)


def _fitting(work: _Work, operation: Operation, files: Mapping[str, bytes]) -> dict[str, Page]:
    """Return the drafts, if they can be the repair of this item."""
    staged = {slug: page for slug, (page, _) in ops.staged_pages(work.wiki, operation, files).items()}
    same = [slug for slug, page in staged.items() if slug in work.live and page.text == work.live[slug].text]
    why = (f"nothing was changed in {', '.join(same)}; write the repair, or take it out with `op drop`"
           if same and work.finding.kind != "duplicate"  # the page that stays can have all of it already
           else _unfitting(work, staged))
    if why:
        raise RefusedError(f"the drafts in staging do not fit item {work.finding.number}: {why}")
    return staged


def _unfitting(work: _Work, staged: Mapping[str, Page]) -> str | None:  # noqa: PLR0911 - one answer for each rule
    """Return why these drafts are not the repair of this item, or None."""
    kind, about = work.finding.kind, work.finding.pages
    new = [slug for slug in staged if slug not in work.live]
    other = sorted(set(staged) - set(about) - set(new))
    if kind in {"form", "outside", "duplicate"}:
        if set(staged) != {about[0]}:
            return f"there must be a draft of {about[0]}, and nothing else"
        return _unmerged(work, staged[about[0]]) if kind == "duplicate" else None
    if any(slug.startswith(DERIVED_PREFIX) for slug in staged):
        return "it is about pages of the source layer, and answers stay as they are"
    if kind == "own-page":
        if len(new) != 1:
            return "there must be one new page"
        return f"no part of it: {', '.join(other)}" if other else None
    if new:
        return f"it needs no new page: {', '.join(new)}"
    # The page that has to change can be another one than the one that was reported, but not all of them.
    return None if not about or set(about) & set(staged) else f"there is no draft of {' or '.join(about)}"


def _unmerged(work: _Work, draft: Page) -> str | None:
    """Return what the draft of two pages in one leaves out."""
    gone = [work.live[slug] for slug in work.finding.pages[1:]]
    wanted = {source for page in gone for source in detect.linked(page, "sources")} & set(work.live)
    if lost := sorted(wanted - set(detect.linked(draft, "sources"))):
        return f"'sources' has to name {log.links(lost)} as well"
    kept = {rules.wording(entry) for entry in pages.traces(draft.text)}
    if missing := [entry.text for page in gone for entry in pages.traces(page.text)
                   if entry.targets != [draft.slug] and rules.wording(entry) not in kept]:
        return f"lines under ## {schema.TRACES} of the page that goes are missing:\n" + "\n".join(missing)
    return None


# Repairs that need no author.


def _index(_: _Work) -> Repair:
    return Repair()  # every write makes the index anew


def _tags(work: _Work) -> Repair:
    texts = {}
    for slug in work.finding.pages:
        good, wrong = detect.good_tags(work.live[slug].front.get("tags")) if slug in work.live else ([], [])
        text = pages.with_field(work.live[slug].text, "tags", _tag_list(good)) if wrong else ""
        if text and pages.parse(slug, text).front.get("tags") == good and not work.wiki.vault.page(slug).is_symlink():
            texts[slug] = text
    if not texts:
        raise RefusedError(f"the tags of {', '.join(work.finding.pages)} are written in a way the tool cannot change")
    return Repair(texts)


def _tag_list(tags: Collection[str]) -> str:
    # In quotes, because a tag such as `true` or `1e3` would come back as something else.
    return "[" + ", ".join(json.dumps(tag, ensure_ascii=False) for tag in dict.fromkeys(tags)) + "]"


def _broken_link(work: _Work) -> Repair:
    (slug,), (target,) = work.finding.pages, work.finding.names
    new, page = _page_named(work, work.choice.to), _live(work, slug)
    if new and target.endswith(pages.NOT_WHOLE):
        raise RefusedError("this link has no end, so nobody can say what belongs to it. Without --to, its brackets go")
    text = links.relinked(page, links.leading_to({target}, new), front=False)
    if new and slug.startswith(DERIVED_PREFIX):  # what an answer cites also stands in its frontmatter
        name = "derived_citations" if new.startswith(DERIVED_PREFIX) else "sources"
        text = links.with_links(text, page, name, dict.fromkeys([*detect.linked(page, name), new]))
    return Repair({slug: text})


def _page_named(work: _Work, name: str | None) -> str | None:
    if name is not None and name not in work.live:
        raise RefusedError(f"there is no page {name}")
    return name


def _live(work: _Work, slug: str) -> Page:
    page = work.live.get(slug)
    if page is None or page.error:
        raise RefusedError(f"{slug} is gone, or cannot be read: {page.error if page else 'there is no such page'}")
    return page


def _front_link(work: _Work) -> Repair:  # noqa: C901 - one step for each field with links
    """Write each list of links anew, with what may stand in it."""
    page = _live(work, work.finding.pages[0])
    known = validate.Known.of(work.live)
    new = _page_named(work, work.choice.to)
    lost: set[str] = set()

    def fitting(targets: Sequence[str], allowed: Collection[str]) -> list[str]:
        lost.update(target for target in targets if target not in work.live)
        turned = [new or target if target not in work.live else target for target in targets]
        return [target for target in dict.fromkeys(turned) if target in allowed and target != page.slug]

    cited = detect.uncollected(page, work.live)
    text = pages.with_field(page.text, "sources", links.as_list(cited)) if cited else page.text
    is_source = page.front.get("type") == schema.SOURCE
    layer = {"sources": frozenset() if is_source else known.source_layer}
    if page.slug.startswith(DERIVED_PREFIX):
        layer["derived_citations"] = known.derived
    for name, allowed in layer.items():
        if name == "sources" and cited:
            continue
        value = page.front.get(name)
        there = fitting(_targets(value, work.live), allowed)
        if name == "derived_citations":
            there += [link for link in dict.fromkeys(page.links)
                      if link in known.derived and link not in {page.slug, *there}]
        if value != [f"[[{slug}]]" for slug in there] and (name in page.front or there):
            text = pages.with_field(text, name, links.as_list(there))
    if schema.STALE_BY_CITATION in page.front:
        mark = page.front[schema.STALE_BY_CITATION]
        way = _targets(mark.get("path") if isinstance(mark, dict) else mark, work.live)
        text = links.with_path(text, page, fitting(way, known.derived))
    if "supersedes" in page.front:
        there = fitting(_targets(page.front["supersedes"], work.live), known.sources)
        text = (pages.with_field(text, "supersedes", json.dumps(f"[[{there[0]}]]")) if there
                else pages.without_field(text, "supersedes"))
    if new and new not in {slug for allowed in layer.values() for slug in allowed} | known.sources:
        raise RefusedError(f"the frontmatter of {page.slug} cannot link to {new}")
    if new and len(lost) != 1:
        raise RefusedError(f"--to replaces one link that leads nowhere, and there are {len(lost)}: {', '.join(lost)}. "
                           "Without it, they are taken out")
    return Repair({page.slug: text})


def _targets(value: object, live: Collection[str]) -> list[str]:
    """Return the pages that a list of links means, also where somebody forgot the quotes or the brackets."""
    if isinstance(value, list):
        return [target for entry in value for target in _targets(entry, live)]
    if not isinstance(value, str):
        return []
    found = pages.wikilinks(value) or [value]
    return [name for each in found if (name := each.strip().removesuffix(".md")) in live or name != value.strip()]


def _outside(work: _Work) -> Repair:
    """Take a page as a person left it."""
    (slug,), (what,) = work.finding.pages, work.finding.names
    if what == detect.DELETED:
        if slug in work.live:
            raise RefusedError(f"{slug} is there again; run `lint detect`")
        return Repair(deleted=[slug])
    page = _live(work, slug)
    if wrong := _wrong_form(work.wiki, page, work.live):
        raise RefusedError(f"{slug} does not have the form of a page, so it cannot stay as it is. Copy it with `op "
                           "stage`, repair the copy, and approve this item again", wrong)
    return Repair({slug: page.text}, vouched=frozenset({slug}))


def _wrong_form(wiki: Wiki, page: Page, live: Collection[str]) -> list[str]:
    return [problem.message for problem in validate.check(page, wiki.schema, validate.Known.of(live),
                                                          wiki.config.timezone, page.front)
            if problem.about == validate.FORM]


def _needs_draft(wiki: Wiki, slug: str) -> bool:
    live = pages.load_all(wiki.vault)
    return slug in live and bool(_wrong_form(wiki, live[slug], live))


def _stale(work: _Work) -> Repair:
    page = _live(work, work.finding.pages[0])
    text = pages.with_field(pages.without_field(page.text, schema.STALE_BY_CITATION), "stale", "true")
    return Repair({page.slug: text})


def _by_citation(work: _Work) -> Repair:
    page, path = _live(work, work.finding.pages[0]), work.finding.names
    for slug in path:
        front = work.live[slug].front if slug in work.live else {}
        if not (front.get("stale") or front.get(schema.STALE_BY_CITATION)):
            raise RefusedError(f"{slug}, which it cites, has no mark yet; that one is decided first")
    text = pages.without_field(page.text, "stale") if "stale" in page.front else page.text
    return Repair({page.slug: links.with_path(text, page, path)})


def _delete(work: _Work) -> Repair:
    """Delete a page that adds nothing. Links lead to its one source, if there is one."""
    names = [name for name in work.finding.names if name in work.live]
    page = _live(work, work.finding.pages[0])
    more = ({*detect.linked(page, "sources")} & {*work.live} - {*names}) | {*detect.uncollected(page, work.live)}
    if more:
        raise RefusedError(f"{page.slug} rests on {log.links(sorted(more))} by now, so it is not deleted. Use `lint "
                           "detect` again")
    return _deleting(work, work.finding.pages, _page_named(work, work.choice.to) or (names[0] if names else None))


def _near_duplicate(work: _Work) -> Repair:
    about, gone = work.finding.pages, list(dict.fromkeys(work.choice.delete))
    left = [slug for slug in about if slug not in gone]
    if not gone or set(gone) - set(about) or not left:
        raise RefusedError(f"say with --delete which of these go; at least one stays: {', '.join(about)}")
    new = _page_named(work, work.choice.to) or (left[0] if len(left) == 1 else None)
    linking = [slug for slug, page in work.live.items() if slug not in gone and set(gone) & {
        *page.links, *detect.linked(page, "derived_citations")}]
    if new is None and linking:
        raise RefusedError(f"say with --to <page> where the links to it lead from now on; {', '.join(linking)} have "
                           "some")
    return _deleting(work, gone, new)


def _deleting(work: _Work, gone: Sequence[str], new: str | None, drafts: Mapping[str, Page] | None = None) -> Repair:
    """Delete pages, and let every link to them lead to another one."""
    if new in gone:
        raise RefusedError(f"{new} is deleted itself")
    texts = {}
    for slug, page in {**work.live, **(drafts or {})}.items():
        if slug in gone or page.error:
            continue
        change = links.leading_to(gone, new)
        if new and new.startswith(DERIVED_PREFIX) and not slug.startswith(DERIVED_PREFIX):
            change = links.leading_to(gone, None)  # a page about sources links to no answer
        text = links.relinked(page, change)
        if text != page.text or slug in (drafts or {}):
            texts[slug] = text
    return Repair(texts, [slug for slug in gone if slug in work.live])


def _tag_synonyms(work: _Work) -> Repair:
    keep = work.choice.to or work.finding.names[0]
    if not schema.is_tag(keep):
        raise RefusedError(f"{keep} is no tag")
    gone = set(work.finding.names) - {keep}
    texts = {}
    for slug, page in work.live.items():
        tags = page.front.get("tags")
        if isinstance(tags, list) and gone & {tag for tag in tags if isinstance(tag, str)} and all(
                isinstance(tag, str) for tag in tags):
            texts[slug] = pages.with_field(page.text, "tags", _tag_list([keep if tag in gone else tag for tag in tags]))
    return Repair(texts)


_REPAIRS: dict[str, Callable[[_Work], Repair]] = {
    "index": _index, "tags": _tags, "broken-link": _broken_link, "front-link": _front_link, "outside": _outside,
    "stale": _stale, "stale-by-citation": _by_citation, "orphan": _delete, "stub": _delete,
    "near-duplicate": _near_duplicate, "tag-synonyms": _tag_synonyms,
}


def _write(now: _Open, work: _Work, repair: Repair, who: str) -> str:
    """Write one repair with the index, the log, the ledgers and the list of findings, as one transaction."""
    wiki, finding, vault, operation = now.wiki, work.finding, now.wiki.vault, now.operation
    before = {slug: work.live.get(slug) for slug in [*repair.pages, *repair.deleted]}
    after: dict[str, Page | None] = {}
    for slug, text in repair.pages.items():
        page = before[slug]
        same = page is not None and page.text == text
        after[slug] = pages.parse(slug, text if same or slug in repair.vouched else _dated(wiki, page, text))
    after |= dict.fromkeys(repair.deleted)
    changed = [slug for slug, page in after.items() if page and (old := before[slug]) and page.text != old.text]
    created = [slug for slug in repair.pages if before[slug] is None]
    # Only this yes is about what a person typed. Other repairs leave it open who wrote the rest of a page.
    taken = repair.vouched if finding.kind == "outside" else frozenset()
    if finding.kind != "index" and not (changed or created or repair.deleted or taken):
        raise RefusedError(f"there is nothing left to repair for item {finding.number}; run `lint detect` again")
    _refuse_new_faults(work, before, after)
    # Answers rest on what pages say. A page where only a link was turned says the same as before.
    said = {slug for slug in {*changed, *taken} if finding.about.material and slug in repair.vouched}
    done = {"created": created, "updated": sorted(said - set(created)), "edited": sorted({*changed} - said),
            "deleted": repair.deleted}
    record = {name: slugs for name, slugs in done.items() if slugs}
    lines = [finding.plain, *(f"{name.capitalize()}: {log.links(slugs)}" for name, slugs in record.items()),
             *repair.verdicts, *([who] if who else [])]
    ledger = state.load_pages_ledger(vault)
    texts = {slug: page.text.encode() if page else None for slug, page in after.items()}
    changes = {vault.page(slug): Change(state.read_bytes(vault.page(slug)), data) for slug, data in texts.items()}
    hashes: dict[str, str] = {}
    for slug, page in before.items():
        data = changes[vault.page(slug)].before
        if (pages.decode(slug, data) if data is not None else None) != page:
            raise RefusedError(f"{slug} was edited just now; nothing was changed, so try again")
        hashes |= {slug: state.sha256(data)} if data is not None else {}
    by_hand = {slug for slug, found in hashes.items() if slug not in {*taken, *repair.deleted}
               and ledger.get(slug) != found}
    _keep_seen(now.this, repair, hashes, texts)
    changes |= ops.bookkeeping(wiki, after, log.Entry(LINT, finding.kind, lines), by_hand)
    changes |= findings.saving(vault, operation.id, now.this)
    now.writer.apply(changes, ops.noting(wiki, operation, "repaired", {
        "item": finding.kind, **record, **repair.checked, **({"decided": who} if who else {})}))
    if repair.drafted:
        _used(work, operation)
    parts = [f"{name}: {', '.join(slugs)}" for name, slugs in record.items()]
    return f"{finding.number}: done" + (f"; {'; '.join(parts)}" if parts else "")


def _keep_seen(this: Pass, repair: Repair, before: Mapping[str, str], after: Mapping[str, bytes | None]) -> None:
    """Let a yes to another item count still, if all that the tool did to its page was to turn a link or a tag."""
    for finding in this.open():
        for slug, data in after.items():
            if slug in repair.vouched or finding.seen.get(slug, "") != before.get(slug):
                continue
            if data is not None:
                finding.seen[slug] = state.sha256(data)
            elif finding.kind not in {"duplicate", "near-duplicate"}:  # those are about both pages
                del finding.seen[slug]


def _dated(wiki: Wiki, before: Page | None, text: str) -> str:
    """Set the date of a change. A page can have a later one, if a person typed it."""
    now = wiki.now()
    try:
        last = max(clock.parse(before.front.get(name), wiki.config.timezone) for name in ("created", "updated")
                   ) if before else now
    except ValueError:
        return text  # the form of the page is a finding of its own
    return pages.with_field(text, "updated", clock.stamp(max(now, last)))


def _refuse_new_faults(work: _Work, before: Mapping[str, Page | None], after: Mapping[str, Page | None]) -> None:
    """Every repair passes the checks. What was wrong before is a finding of its own, and is no reason to stop."""
    wiki = work.wiki
    fronts = {slug: pages.salvaged(slug, state.read_bytes(wiki.vault.page(slug)) or b"").front if page.error
              else page.front for slug, page in before.items() if page}
    known = validate.check_set({slug: page for slug, page in before.items() if page}, work.live, wiki.schema,
                               wiki.config.timezone, fronts)
    found = validate.check_set(after, work.live, wiki.schema, wiki.config.timezone, fronts)
    # A fault that was there can read differently now, because the line it quotes had a link that was turned.
    many, still = (Counter(map(_without_quote, some)) for some in (known, found))
    new = [str(problem) for problem in found if problem not in known
           and still[_without_quote(problem)] > many[_without_quote(problem)]]
    if new:
        raise RefusedError("this repair would do harm:", new)


def _without_quote(problem: validate.Problem) -> tuple[str, str]:
    return problem.slug, re.sub(r"\[\[.*?\]\]", "", re.split(r""": ['"]""", problem.message)[0])


def _used(work: _Work, operation: Operation) -> None:
    """Take the drafts out of staging that are live now. After a crash before this, `opened` does it."""
    staging = state.staging_folder(work.wiki.vault, operation.id)
    for name in state.staged_files(work.wiki.vault, operation.id):
        if not rules.of(operation).is_extra(name):
            (staging / name).unlink()
    operation.base, operation.passed = {}, {}
    state.save_operation(work.wiki.vault, operation)


# Everything but a yes.


def rejected(wiki: Wiki, op_id: str, numbers: Sequence[int], *, for_good: bool = False) -> list[str]:
    """Record that a person said no. `for_good`: lint does not bring it up again."""
    with _open(wiki, op_id) as now:
        for number in numbers:
            finding = _open_item(now.this, number, PERSON)
            if for_good and not (finding.about.mark or finding.about.remembered):
                raise RefusedError(_no_mark(finding))

    def reject(number: int) -> str:
        with _open(wiki, op_id) as now:
            finding = _open_item(now.this, number, PERSON)
            if for_good and finding.about.mark:
                return _mark(now, finding)
            finding.state = REJECTED
            _decide(now, finding, detect.REFUSED_FOR_GOOD if for_good else detect.REFUSED)
            return f"{number}: rejected" + (" for good" if for_good else "")

    return _each(numbers, reject)


def _no_mark(finding: Finding) -> str:
    if finding.kind == "tag-synonyms":
        return (f"item {finding.number}: a person adds the pair to 'tag_aliases_ok' in llm-wiki.yaml: "
                f"[{', '.join(finding.names)}]. Then use --rejected")
    return (f"item {finding.number}: there is no mark that keeps lint from reporting this ({finding.kind}); use "
            "--rejected")


def _mark(now: _Open, finding: Finding) -> str:
    """Write into the pages that a person does not want to hear of it again."""
    work = _Work(now.wiki, finding, Choice(), pages.load_all(now.wiki.vault))
    mark = finding.about.mark or ""
    finding.state = REJECTED
    detect.again(now.wiki, now.this)
    repair = Repair({slug: pages.with_field(_live(work, slug).text, mark, "true") for slug in finding.pages})
    said = _write(now, work, repair, f"A person wants no more reports: {mark}")
    return said.replace("done", "rejected for good", 1)


def _decide(now: _Open, finding: Finding, result: str, details: Mapping[str, object] | None = None) -> None:
    """Record a decision that changes no page."""
    detect.again(now.wiki, now.this)
    record = {"item": finding.kind, "pages": finding.pages, "names": finding.names, **(details or {})}
    now.writer.apply(findings.saving(now.wiki.vault, now.operation.id, now.this),
                     ops.noting(now.wiki, now.operation, result, record))


def fine(wiki: Wiki, op_id: str, numbers: Sequence[int], why: str) -> list[str]:
    """Record that the agent looked at something and found nothing wrong."""
    with _open(wiki, op_id) as now:
        for number in numbers:
            _open_item(now.this, number, AGENT)

    def judge(number: int) -> str:
        with _open(wiki, op_id) as now:
            finding = _open_item(now.this, number, AGENT)
            finding.state = detect.JUDGED
            _decide(now, finding, detect.JUDGED, {"reason": log.one_line(why)})
            return f"{number}: judged fine"

    return _each(numbers, judge)


def refresh(wiki: Wiki, op_id: str, numbers: Sequence[int]) -> list[str]:
    """Log that a person wants a question answered anew. An answer is never changed: `/wiki-query` makes a new one.

    Whoever asks for that says that the answer is out of date, so it gets its mark as well.
    """

    def check(this: Pass, number: int) -> Finding:
        finding = this.find(number)
        if finding.kind not in {"stale", "stale-by-citation", "near-duplicate"}:
            raise RefusedError(f"item {number} ({finding.kind}) is about no answer that could be made anew")
        if finding.state not in {OPEN, DONE}:
            raise RefusedError(f"item {number} is settled already: {finding.state}")
        return finding

    def ask(number: int) -> str:
        with _open(wiki, op_id) as now:
            finding = check(now.this, number)
        if finding.state == OPEN and finding.kind != "near-duplicate":
            _settle(wiki, op_id, number, Choice(), "Approved by a person")
        with _open(wiki, op_id) as now:
            vault, finding = wiki.vault, check(now.this, number)
            finding.state = ASKED
            entry = log.Entry(LINT, "refresh asked", [f"Refresh: {log.links(finding.pages)}"])
            old, text = state.read_log(vault)
            record = {"item": finding.kind, "pages": finding.pages}
            now.writer.apply({vault.log: Change(old, log.append(text, entry, wiki.now()).encode()),
                              **findings.saving(vault, op_id, now.this)},
                             ops.noting(wiki, now.operation, ASKED, record))
        return f"{number}: logged; a person asks the question again with `/wiki-query`"

    with _open(wiki, op_id) as now:
        for number in numbers:
            check(now.this, number)
    return _each(numbers, ask)
