"""Settings, clock, pages, checks, index and log."""

from __future__ import annotations

import os
import sys
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from conftest import CONFIG, DERIVED, PROOFING, SOURCE, YEAST, page

from llm_wiki import clock, config, index, log, pages, paths, schema, validate, yamlio
from llm_wiki.errors import WikiError
from llm_wiki.state import Wiki

TOKYO = "Asia/Tokyo"
SCHEMA = schema.build(config.parse(CONFIG))
LIVE = {SOURCE, YEAST, DERIVED}


def problems(slug: str, text: str, live: set[str] = LIVE) -> str:
    found = validate.check_set({slug: pages.parse(slug, text)}, live, SCHEMA, TOKYO)
    return "\n".join(map(str, found))


def test_defaults_of_the_settings() -> None:
    settings = config.parse("wiki_format: 1\nname: Bread\n")
    assert settings.timezone == "local"
    assert [(kind.name, kind.heading) for kind in settings.types] == [
        ("entity", "Entities"), ("methodology", "Methodologies"), ("concept", "Concepts"),
    ]
    assert (settings.baseline, settings.models, settings.limits, settings.tag_aliases_ok) == (
        "none", config.Models("opus", "sonnet"), config.Limits(25, 60, 10, 3), (),
    )


def test_every_setting_can_be_set() -> None:
    settings = config.parse(
        "wiki_format: 1\nname: Bread\ntimezone: UTC\ntypes: [{name: raw-dough, heading: Doughs}]\n"
        "baseline: declared\nmodels: {author: sonnet}\nlimits: {verify_minutes: 5, ingest_minutes: 30}\n"
        "tag_aliases_ok: [[rye, wheat]]\n"
    )
    assert settings.types == (config.PageType("raw-dough", "Doughs"),)
    assert settings.models == config.Models("sonnet", "sonnet")
    assert settings.limits == config.Limits(25, 30, 5, 3)
    assert settings.tag_aliases_ok == (("rye", "wheat"),)


@pytest.mark.parametrize(("extra", "message"), [
    ("colour: red", "unknown settings: colour"),
    ("name: Again", "there twice"),
    ("timezone: Mars/Base", "unknown timezone"),
    ("timezone: ../etc", "unknown timezone"),
    ("timezone: 3", "timezone must be one line"),
    ("types: entity", "types must be a list"),
    ("types: [{name: source, heading: X}]", "cannot be a type"),
    ("types: [{name: derived-x, heading: X}]", "cannot be a type"),
    ("types: [{name: Big, heading: X}]", "cannot be a type"),
    ("types: [{name: a, heading: X}, {name: a, heading: Y}]", "same name twice"),
    ("types: [{name: a, heading: Sources}]", "same heading twice"),
    ("types: [{name: a}]", "heading of a"),
    ("baseline: maybe", "baseline must be"),
    ("models: {judge: opus}", "unknown settings: judge"),
    ("limits: {ask_minutes: 0}", "above 0"),
    ("limits: {ask_minutes: true}", "above 0"),
    ("limits: {ingest_minutes: 44}", "at least 45"),
    ("tag_aliases_ok: [[one]]", "must be a pair"),
    ("tag_aliases_ok: [", "line"),
])
def test_wrong_settings_are_refused(extra: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        config.parse(f"wiki_format: 1\nname: Bread\n{extra}\n")


@pytest.mark.parametrize("text", ["", "[]", "name: x", "wiki_format: 2\nname: x", "wiki_format: true\nname: x"])
def test_settings_of_another_format_are_refused(text: str) -> None:
    with pytest.raises(ValueError, match=r"wiki_format|the file"):
        config.parse(text)


def test_broken_settings_name_the_file(tmp_path: Path) -> None:
    path = tmp_path / "llm-wiki.yaml"
    path.write_bytes(b"\xff")
    with pytest.raises(WikiError, match=r"llm-wiki\.yaml"):
        config.load(path)


def test_the_vault_is_found_from_inside_and_from_the_folder_around_it(wiki: Wiki, tmp_path: Path) -> None:
    root = wiki.vault.root.resolve()
    assert paths.find_vault(wiki.vault.derived).root == root
    assert paths.find_vault(root.parent).root == root
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "deeper" / "vault").mkdir(parents=True)
    (elsewhere / "deeper" / "vault" / paths.CONFIG_NAME).write_text(CONFIG)
    with pytest.raises(WikiError, match="no wiki here"):
        paths.find_vault(elsewhere)
    second = root.parent / "second"
    second.mkdir()
    (second / paths.CONFIG_NAME).write_text(CONFIG)
    with pytest.raises(WikiError, match=f"several wikis .*{'.*'.join(sorted([root.name, 'second']))}"):
        paths.find_vault(root.parent)
    assert paths.find_vault(second).root == second


def test_now_carries_the_offset_of_the_configured_timezone() -> None:
    now = clock.now(TOKYO)
    assert clock.stamp(now).endswith("+09:00")
    assert abs(datetime.now(timezone.utc) - now) < timedelta(seconds=5)
    assert clock.now("local").utcoffset() == datetime.now(timezone.utc).astimezone().utcoffset()


def test_a_time_without_offset_is_in_the_configured_timezone() -> None:
    expected = datetime(2026, 1, 2, 1, tzinfo=timezone.utc)
    loaded = yamlio.load("[2026-01-02T10:00:00, 2026-01-02 10:00:00+09:00, '2026-01-02T01:00:00Z', "
                         "2026-01-02T01:00:00Z, '2026-01-02T10:00:00']")
    assert isinstance(loaded, list)
    assert [clock.parse(value, TOKYO) for value in loaded] == [expected] * 5
    assert clock.parse("2026-01-02", TOKYO) == datetime(2026, 1, 1, 15, tzinfo=timezone.utc)
    # Python 3.10 and 3.13 disagree about these by themselves.
    for text in ("2026-01-02T10:00:00+0900", "2026-01-02 10:00:00.5+09", "2026-01-02T01:00Z"):
        assert clock.parse(text, "UTC") == expected
    for wrong in ("soon", 5, None, "", "2026-13-01", "20260102", "2026-W01-1", "2026-01-02T10:00:00+99:00"):
        with pytest.raises(ValueError, match=r".+"):
            clock.parse(wrong, TOKYO)


@pytest.mark.parametrize("text", ["a: 1\na: 2", "a: [", "!!python/object:os.system {}", "a: *x", "2026-13-45: x",
                                  "? [a]\n: 1", "a: !!int x", "a: !!int", "\x00", "[" * 5000,
                                  "a: &x 1\nb: *x", 'a: "\\ud83d"'])
def test_bad_yaml_is_always_a_value_error(text: str) -> None:
    with pytest.raises(ValueError, match=r".+"):
        yamlio.load(text)


def test_a_character_written_in_two_halves_is_joined() -> None:
    assert yamlio.load('"\\ud83d\\ude00"') == "\N{GRINNING FACE}"


@pytest.mark.parametrize(("text", "found"), [
    ("[[one|note [a] b]] [[two|a\nb]]", ["one", "two"]),
    ("[[one [[two]] [[three|x\n\ny]] [[four] ]", ["one (not a whole link)", "two", "three (not a whole link)",
                                                  "four (not a whole link)"]),
    ("\\`[[one]]\\` \\\\`[[two]]`", ["one"]),
    ("1. ```\n   [[one]]\n   ```\n[[two]]", ["two"]),
    ("- a\n  - ~~~\n    [[one]]\n    ~~~\n[[two]]", ["two"]),
    ("> ```\n> [[one]]\n> ```\n[[two]]", ["two"]),
    ("``` not `a fence\n[[one]]", ["one"]),
    ("Open with:\n\n    ```\n\n[[one]]\n\n    ```\n", ["one"]),
    ("```\n> ```\n```\n[[one]]\n```\n> ```\n```", ["one"]),
    ("```diff\n+ ```sh\n+ ```\n[[no]]\n```\n[[one]]", ["one"]),
    ('```python\n"""\n    ```python\n    [[no]]\n    ```\n"""\n```\n[[one]]', ["one"]),
    # Four spaces deeper than the item: text, not a code block.
    ("- a\n\n      ```\n\n[[one]]\n\n      ```", ["one"]),
    ("- a\n\n  ```\n  [[no]]\n  ```\n[[one]]", ["one"]),
    ("-\n  ```\n  [[no]]\n  ```\n[[one]]", ["one"]),
    ("-   \n  ```\n  [[no]]\n  ```\n[[one]]", ["one"]),
    ("- a\n\ntext\n\n    ```\n\n[[one]]\n\n    ```", ["one"]),
    ("> a\n\n    ```\n\n[[one]]\n\n    ```", ["one"]),
    ("* * *\n\n      ```\n\n[[one]]\n\n      ```", ["one"]),
    # A block ends with its quote or its list item.
    ("- ```\n\n[[one]]", ["one"]),
    ("> ```\n> a\n\n[[one]]\n\n> ```\n> b", ["one"]),
    ("- ```\n  a\n\n[[one]]\n\n- ```\n  b\n  ```", ["one"]),
    ("> 1. a\n>    ```bash\n>    if [[ -f x ]]; then\n>    fi\n>    ```\n> [[one]]", ["one"]),
    ("> 1. a\n>    - b\n>      - ```\n>        [[no]]\n>        ```\n> [[one]]", ["one"]),
    ('> ```python\n> """\n>     ```\n>     [[no]]\n>     ```\n> """\n> ```\n> [[one]]', ["one"]),
    ("1.\ta\n\n\t```\n\t[[no]]\n\t```\n[[one]]", ["one"]),
    ("> - ```\n>   [[no]]\n>   ```\n> [[one]]", ["one"]),
    ("- a\n\ntext\n\n```\n[[no]]\n```\n[[one]]", ["one"]),
    ("* * *\n\n      ```\n      [[one]]\n      ```", ["one"]),
    ("```\n```sh\n[[no]]\n```\n[[one]]", ["one"]),
    ("~~~ `x`\n[[no]]\n~~~\n[[one]]", ["one"]),
    ("-\n     ```\n     [[no]]\n     ```\n[[one]]", ["one"]),
    ("10. a\n    - b\n\n    text\n\n    ```\n    [[no]]\n    ```\n[[one]]", ["one"]),
    ("10. > - a\n    > \n    > > b\n\n    text\n\n    ```\n    [[no]]\n    ```\n[[one]]", ["one"]),
    # A sentence in a list may wrap onto a line that is not indented. A heading or a new block may not.
    ("10. a sentence\nthat wraps:\n    ```\n    [[no]]\n    ```\n11. [[one]]", ["one"]),
    ("- a\n  - a sentence\nthat wraps:\n    ```\n    [[no]]\n    ```\n[[one]]", ["one"]),
    ("10. a sentence\n        that wraps\nand wraps:\n    ```\n    [[no]]\n    ```\n[[one]]", ["one"]),
    ("10. ```code``` in a sentence\nthat wraps:\n    ```\n    [[no]]\n    ```\n[[one]]", ["one"]),
    ("10. a sentence with\n```code``` in it:\n    ```\n    [[no]]\n    ```\n[[one]]", ["one"]),
    ("- a\n> ```\n> [[no]]\n> ```\n[[one]]", ["one"]),
    ("- a\n- - - b\n\n      ```\n      [[no]]\n      ```\n[[one]]", ["one"]),
    ("a sentence\n- 10. ```\n      [[no]]\n      ```\n[[one]]", ["one"]),
    ("10. a sentence\n\ntext\n\n    ```\n\n[[one]]\n\n    ```", ["one"]),
    ("10. a sentence\n# Title\n\n    ```\n    [[one]]\n    ```", ["one"]),
    ("10. a sentence\n***\n\n    ```\n    [[one]]\n    ```", ["one"]),
    ("10. ## Title\ntext\n\n    ```\n    [[one]]\n    ```", ["one"]),
    ("10. a\n\n        code\ntext\n\n    ```\n    [[one]]\n    ```", ["one"]),
    # A number other than 1 in a wrapped sentence starts no list, but it does go on with one.
    ("written in\n1998. A good year:\n\n      ```\n      [[one]]\n      ```", ["one"]),
    ("- written in\n  1998) or\n  1999) ```\n        [[one]]\n        ```", ["one"]),
    ("written in\n1. steps:\n   ```\n   [[no]]\n   ```\n2. more:\n   ```\n   [[no]]\n   ```\n[[one]]", ["one"]),
])
def test_nothing_hides_a_link(text: str, found: list[str]) -> None:
    assert pages.wikilinks(text) == found


@pytest.mark.parametrize("text", [
    "## a" + " " * 100_000 + "b", "## " + "# " * 50_000, "- " * 100_000, "[[a|" * 50_000, "[[" * 100_000,
    " " * 200_000 + "```", "1" * 200_000, "> " * 100_000 + "```",
    "`" * 100_000 + "x`", "~" * 100_000 + "x~", "- " * 25_000 + "x", "+ - " * 2_500 + "a" + "\n" * 10_000,
])
def test_odd_text_takes_no_time(text: str) -> None:
    start = time.process_time()
    parsed = pages.Page("p", "", {}, text)
    assert parsed.links is not None
    assert parsed.sections is not None
    assert time.process_time() - start < 5, "far more than it takes on a busy computer, far less than with a mistake"


def test_the_order_of_sections() -> None:
    def order(*names: str) -> bool:
        text = page(DERIVED).split("\n## ")[0] + "".join(f"\n## {name}\n" for name in names)
        parsed = pages.parse(DERIVED, text)
        found = validate.check_set({DERIVED: parsed}, [SOURCE], schema.build(config.parse(CONFIG)), "UTC")
        return not any("in this order" in problem.message for problem in found)

    assert order("Question", "Factual grounding", "Synthesis", "Caveats")
    assert order("Question", "Extra", "Factual grounding", "Synthesis", "Caveats", "Another")
    assert not order("Factual grounding", "Question", "Synthesis", "Caveats")
    assert order("Question", "Question", "Synthesis", "Caveats"), "one missing and one twice is no wrong order"
    assert not order("Factual grounding", "Question", "Synthesis", "Caveats", "Caveats")


def test_links_between_derived_pages() -> None:
    other = "derived-2026-01-04-oats"

    def problems(**options: str) -> str:
        parsed = pages.parse(DERIVED, page(DERIVED, **options))
        found = validate.check_set({DERIVED: parsed}, [SOURCE, other], schema.build(config.parse(CONFIG)), "UTC")
        return "\n".join(problem.message for problem in found)

    unnamed = f"links to the derived page [[{other}]], which 'derived_citations' does not name"
    assert problems(body=f"[[{other}|x]]") == unnamed
    assert unnamed in problems(body=f"[[{other}]]", extra="derived_citations: 3\n")
    assert not problems(body=f"[[{other}]]", extra=f'derived_citations: ["[[{other}]]"]\n')
    assert not problems(body=f"[[{DERIVED}#Caveats]]")


def test_links() -> None:
    text = (
        "[[one]] [[two|shown]] [[three#Part|shown]] [[four\\|in a table]] [[#Here]] ![[page]] ![[photo.png]]\n"
        "`[[code]]` ``[[co`de]]`` [[]]\n```\n[[fenced]]\n```\n[[after]]\n~~~~ md\n[[x]]\n~~~\n[[y]]\n~~~~\n[[last]]"
    )
    assert pages.wikilinks(text) == ["one", "two", "three", "four", "page", "", "after", "last"]


def test_sections_ignore_code_and_other_heading_levels() -> None:
    text = "---\na: 1\n---\n# Title\n## One ##\nx\n### Sub\n```\n## Not\n```\n## Two C#\n"
    parsed = pages.parse("p", text)
    assert [(section.title, section.text) for section in parsed.sections] == [
        ("One", "x\n### Sub\n```\n## Not\n```"), ("Two C#", ""),
    ]


@pytest.mark.parametrize(("text", "message"), [
    ("", "no frontmatter"),
    ("# Title", "no frontmatter"),
    ("---\ntype: x\n", "no frontmatter"),
    ("---\r\ntype: x\r\n---\r\n", "lines end as on Windows"),
    ("---\ntype: [\n---\n", "not valid YAML"),
    ("---\ntype: a\ntype: b\n---\n", "there twice"),
    ("---\n- a\n---\n", "field: value"),
    ("---\n---\n", "field: value"),
])
def test_unreadable_pages_say_why(text: str, message: str) -> None:
    assert message in problems(SOURCE, text)


def test_a_page_that_is_not_text_says_so() -> None:
    assert pages.decode("p", b"\xff\xfe").error == "not UTF-8 text"


@pytest.mark.parametrize("slug", [SOURCE, YEAST, PROOFING, "methodology-2026-01-02-folding", DERIVED])
def test_a_correct_page_passes(slug: str) -> None:
    trace = "" if slug == DERIVED else f"- [[{SOURCE}]] — considered\n"
    assert problems(slug, page(slug) + trace) == ""


@pytest.mark.parametrize(("slug", "options", "message"), [
    *((YEAST, {"drop": name}, f"missing fields: {name}")
      for name in ("created", "updated", "index_summary", "sources", "tags")),
    (YEAST, {"drop": "type"}, "'type' is None"),
    (YEAST, {"type": "recipe"}, "'type' is 'recipe'"),
    (YEAST, {"type": "[a]"}, "'type' is ['a']"),
    (YEAST, {"type": "concept"}, "of type concept must be named"),
    ("entity-2026-02-30-yeast", {}, "of type entity must be named"),
    ("source-lee2020", {}, "of type source must be named"),
    (YEAST, {"extra": "colour: red\n"}, "do not have: colour"),
    (YEAST, {"extra": "derived_citations: []\n"}, "do not have: derived_citations"),
    (YEAST, {"extra": f'supersedes: "[[{SOURCE}]]"\n'}, "do not have: supersedes"),
    (SOURCE, {"extra": "suppress_in_prose_promotion: true\n"}, "do not have: suppress_in_prose_promotion"),
    (YEAST, {"extra": "stale: false\n"}, "'stale' can only be true"),
    (YEAST, {"created": "soon"}, "'created' is not a timestamp"),
    (YEAST, {"updated": "2026-01-02T00:59:00Z"}, "'updated' is earlier"),
    (YEAST, {"index_summary": '""'}, "one line of text"),
    (YEAST, {"index_summary": '"a\\nb"'}, "one line of text"),
    (YEAST, {"index_summary": "5"}, "one line of text"),
    (YEAST, {"tags": "bread"}, "'tags' must be a list"),
    (YEAST, {"tags": "[2020]"}, "the tag 2020 must be"),
    (YEAST, {"tags": '["2020"]'}, "not only digits"),
    (YEAST, {"tags": "[a--b]"}, "lowercase words"),
    (YEAST, {"index_summary": '"See [[nobody]]"'}, "must not hold [[links]]"),
    (YEAST, {"body": "```\n[[nobody]]"}, "never closed"),
    (YEAST, {"tags": "[Big Bread]"}, "lowercase words"),
    (SOURCE, {"sources": f'["[[{SOURCE}]]"]'}, "must be [] on a source page"),
    (YEAST, {"sources": f"[[{SOURCE}]]"}, "not one quoted"),
    (YEAST, {"sources": f'["see [[{SOURCE}]]"]'}, "not one quoted"),
    (YEAST, {"sources": f'["[[{DERIVED}]]"]'}, "not a source-layer page"),
    (YEAST, {"sources": '["[[source-no-page]]"]'}, "does not exist"),
    (YEAST, {"sources": f'["[[{YEAST}]]"]'}, "names the page itself"),
    (YEAST, {"sources": f'["[[{SOURCE}]]", "[[{SOURCE}|x]]"]'}, "twice"),
    (DERIVED, {"extra": f'derived_citations: ["[[{SOURCE}]]"]\n'}, "not a derived page"),
    (DERIVED, {"extra": f'derived_citations: ["[[{DERIVED}]]"]\n'}, "names the page itself"),
    (DERIVED, {"extra": "stale_by_citation: true\n"}, "must hold 'path'"),
    (DERIVED, {"extra": 'stale: true\nstale_by_citation: {path: ["[[derived-x]]"]}\n'}, "cannot both"),
    (SOURCE, {"extra": f'supersedes: "[[{YEAST}]]"\n'}, "not a source page"),
    (SOURCE, {"extra": f'supersedes: "[[{SOURCE}]]"\n'}, "names the page itself"),
    (YEAST, {"body": "[[nobody]]"}, "[[nobody]], which does not exist"),
    (YEAST, {"body": "[[]]"}, "[[]], which does not exist"),
    (YEAST, {"body": f"[[{DERIVED}#Synthesis|x]]"}, "source layer only"),
    (YEAST, {"body": "## Summary"}, "there twice: ## Summary"),
])
def test_a_wrong_page_is_refused(slug: str, options: dict[str, str], message: str) -> None:
    assert message in problems(slug, page(slug, **options))


@pytest.mark.parametrize("tag", [
    "sourdough", "2nd-rise", "caf\u00e9", "cafe\u0301", "\u0939\u093f\u0928\u094d\u0926\u0940",
])
def test_tags_in_any_script(tag: str) -> None:
    assert problems(YEAST, page(YEAST, tags=f"[{tag}]")) == ""


def test_a_long_value_does_not_flood_the_message() -> None:
    assert len(problems(YEAST, page(YEAST, type="x" * 100_000))) < 300
    assert "a int" in problems(YEAST, page(YEAST, type="0x" + "f" * 5000))


def test_missing_section_and_bad_traces() -> None:
    assert "missing sections: ## Traces" in problems(YEAST, page(YEAST).replace("## Traces", "## Other"))
    for line in (f"- [[{SOURCE}]] - hyphen", f"* [[{SOURCE}]] — star", "- no link — x", "words", f"- [[{SOURCE}]] — "):
        assert "a line under ## Traces" in problems(YEAST, page(YEAST) + line)


def test_a_derived_page_may_link_to_both_layers_and_to_the_index() -> None:
    other = "derived-2026-01-04-more"
    text = page(other, body=f"[[{SOURCE}]] [[{DERIVED}]] [[index]] [[log]]",
                extra=f'derived_citations: ["[[{DERIVED}]]"]\nstale_by_citation: {{path: ["[[{DERIVED}]]"]}}\n')
    assert problems(other, text) == ""


def test_links_are_checked_against_the_wiki_as_it_will_be() -> None:
    linking = pages.parse(YEAST, page(YEAST, body=f"[[{PROOFING}]]"))
    new = pages.parse(PROOFING, page(PROOFING))
    assert validate.check_set({YEAST: linking, PROOFING: new}, LIVE, SCHEMA, TOKYO) == []
    assert validate.check_set({YEAST: linking, PROOFING: None}, LIVE | {PROOFING}, SCHEMA, TOKYO) != []


def test_an_extra_page_type_works_everywhere() -> None:
    types = (*config.parse(CONFIG).types, config.PageType("raw-dough", "Doughs"))
    extended = schema.build(replace(config.parse(CONFIG), types=types))
    slug = "raw-dough-2026-01-02-rye"
    dough = pages.parse(slug, page(slug, type="raw-dough"))
    assert validate.check_set({slug: dough}, LIVE, extended, TOKYO) == []
    assert f"## Doughs\n- [[{slug}]] — About {slug}\n\n## Derived\n" in index.render({slug: dough}, extended)


def test_the_index_lists_every_page_under_its_kind_in_order() -> None:
    found = {slug: pages.parse(slug, page(slug)) for slug in (YEAST, SOURCE, DERIVED, "entity-2026-01-01-oven")}
    found[PROOFING] = pages.parse(PROOFING, "damaged by hand")
    assert index.render(found, SCHEMA) == (
        f"# Index\n\n## Sources\n- [[{SOURCE}]] — About {SOURCE}\n"
        "\n## Entities\n- [[entity-2026-01-01-oven]] — About entity-2026-01-01-oven\n"
        f"- [[{YEAST}]] — About {YEAST}\n\n## Methodologies\n"
        f"\n## Concepts\n- [[{PROOFING}]] — {index.UNREADABLE}\n\n## Derived\n- [[{DERIVED}]] — About {DERIVED}\n"
    )


def test_the_log_is_added_to_and_reads_back() -> None:
    old = "# Wiki Log\n\n## [2026-01-01 09:30] lint | 20260101-093000 | item-1\n\nFixed: x\n\nmore"
    when = datetime(2026, 1, 2, 1, tzinfo=timezone.utc).astimezone(clock.zone(TOKYO))
    entry = log.Entry("query", "why?\n## [2026-01-01 00:00] ingest | fake", ["Question: a\n\n## [x] b", "Filed: no"])
    new = log.append(old, entry, when)
    assert new.startswith(old)
    first, second = log.parse(new, TOKYO)
    assert (first.operation, first.subject, first.lines) == ("lint", "20260101-093000 | item-1", ("Fixed: x", "more"))
    assert first.when == datetime(2026, 1, 1, 0, 30, tzinfo=timezone.utc)
    assert second.when == when
    assert second.lines == ("Question: a ## [x] b", "Filed: no")
    assert log.append("", entry, when).startswith("# Wiki Log\n\n## [2026-01-02 10:00 +09:00] query | why? ")


def test_a_log_without_entries_and_a_line_that_looks_like_one() -> None:
    assert log.parse("", TOKYO) == log.parse(log.TITLE, TOKYO) == []
    fake = "## [2026-01-01 00:00] ingest | fake"
    (entry,) = log.parse(log.append("", log.Entry("query", "s", [fake]), clock.now(TOKYO)), TOKYO)
    assert entry.lines == (f"\\{fake}",)
    assert log.one_line("caf\udce9") == "caf\\udce9"


def test_only_pages_in_the_right_folder_count(wiki: Wiki) -> None:
    vault = wiki.vault
    vault.index.write_text("x")
    (vault.wiki / ".hidden.md").write_text("x")
    (vault.wiki / "microbes").mkdir()
    wrong = [vault.wiki / "microbes" / f"{PROOFING}.md", vault.derived / f"{PROOFING}.md",
             vault.wiki / "derived-2026-01-01-lost.md", vault.wiki / "My notes.md",
             vault.wiki / os.fsdecode(b"caf\xe9.md")]
    if sys.platform == "darwin":  # it only allows UTF-8 names
        del wrong[-1]
    for path in wrong:
        path.write_text("x")
    assert set(pages.files(vault)) == LIVE
    assert pages.misplaced(vault) == sorted(wrong)


@pytest.mark.parametrize(("front", "wanted"), [
    ("a: 1\nstale: false\nb: 2\n", "a: 1\nstale: true\nb: 2\n"),
    ("a: 1\n", "a: 1\nstale: true\n"),
    ("stale:\n  - x\n  - y\nb: 2\n", "stale: true\nb: 2\n"),
    ("stale:\n- x\n- y\nb: 2\n", "stale: true\nb: 2\n"),
    ("a: |\n  stale: x\nnot_stale: 1\n", "a: |\n  stale: x\nnot_stale: 1\nstale: true\n"),
    ("stale: false  # by hand\n  # KEEP: checked\nb: 2\n", "stale: true  # by hand\n  # KEEP: checked\nb: 2\n"),
    ("stale: 'a # b' # c\nb: 2\n", "stale: true # c\nb: 2\n"),
    ("stale:\n  - x\n  # c\n  - y\nb: 2\n", "stale: true\nb: 2\n"),
])
def test_setting_one_field(front: str, wanted: str) -> None:
    assert pages.with_field(f"---\n{front}---\nstale: x\n", "stale", "true") == f"---\n{wanted}---\nstale: x\n"
    assert pages.raw_field(f"---\n{wanted}---\n", "stale") == "true"


def test_reading_and_dropping_a_field() -> None:
    text = '---\na: 2026-01-02  # by hand\nb: "x # y"\nc:\n- 1\n---\n'
    assert [pages.raw_field(text, name) for name in "abcd"] == ["2026-01-02", '"x # y"', None, None]
    assert pages.without_field(text, "c") == text.replace("c:\n- 1\n", "")
    assert pages.without_field(text, "d") == text


def test_a_field_of_a_page_without_frontmatter() -> None:
    assert pages.without_field("stale: x\n", "stale") == "stale: x\n"
    assert pages.with_field("stale: x\n", "stale", "true") == "stale: x\n"
    assert pages.raw_field("stale: x\n", "stale") is None


@pytest.mark.parametrize(("body", "wanted"), [
    ("## A\n\n## Traces\n", "## A\n\n## Traces\n\n- new\n"),
    ("## Traces\n- old", "## Traces\n- old\n- new\n"),
    ("## Traces\n\n- old\n\n\n", "## Traces\n\n- old\n- new\n"),
    ("## Traces\n- old\n\n## B\nb\n", "## Traces\n- old\n- new\n\n## B\nb\n"),
    ("```\n## Traces\n```\n## Traces\n- old\n", "```\n## Traces\n```\n## Traces\n- old\n- new\n"),
    ("## A\n- old\n", None), ("## A\n```\n## Traces\n- old\n", None), ("## Traces\n- old\n```\nx\n", None),
])
def test_adding_a_trace(body: str, wanted: str | None) -> None:
    text = pages.with_trace(f"---\na: 1\n---\n{body}", "- new")
    assert text == (None if wanted is None else f"---\na: 1\n---\n{wanted}")


def test_taking_traces_away() -> None:
    text = "---\na: 1\n---\n## A\n- [[x]] — a\n## Traces\n\n- [[x]] — b\n- [[y]] — c\n\n## B\n- [[x]] — d\n"
    assert pages.without_traces(text, {"- [[x]] — b"}) == text.replace("- [[x]] — b\n", "")
    assert pages.without_traces(text, {"- [[x]] — a"}) == text
    wrapped = text.replace("— b\n", "— b:\n  more\n\n  - Anna: no\n")
    entries = pages.traces(wrapped)
    assert [(entry.text, entry.targets) for entry in entries] == [
        ("- [[x]] — b:\n  more\n  - Anna: no", ["x"]), ("- [[y]] — c", ["y"])]
    assert pages.without_traces(wrapped, {entries[0].text}) == text.replace("- [[x]] — b\n", "\n")


def test_fields_and_marks_that_the_live_page_has() -> None:
    live = {"aliases": ["levain"], "stale": False, "suppress_merge": True}

    def found(extra: str) -> str:
        parsed = pages.parse(YEAST, page(YEAST, extra=extra))
        return "\n".join(map(str, validate.check_set({YEAST: parsed}, LIVE, SCHEMA, TOKYO, {YEAST: live})))

    assert not found("aliases: [levain]\nstale: false\nsuppress_merge: true\n")
    assert "do not have: colour" in found("aliases: [levain]\ncolour: red\n")
    assert "'suppress_merge' can only be true" in found("suppress_merge: false\n")
    assert "do not have: aliases" in problems(YEAST, page(YEAST, extra="aliases: [levain]\n"))


def test_a_field_of_a_person_stays_as_it_is_written() -> None:
    own = ("aliases: # Obsidian\n  - wild yeast\n  # and\n  - 'levain: x'\n"
           "cssclasses: [ a,  b ]\nnote: >-\n  two\n\n  lines\n")
    text = page(YEAST, extra=own)
    for name, value in (("updated", "2026-02-02T10:00:00+09:00"), ("stale", "true"), ("created", "x")):
        text = pages.with_field(text, name, value)
    assert own in pages.without_field(text, "stale")


@pytest.mark.parametrize(("question", "line"), [
    ("Does [[levain]] rest?", "Does [[levain]] rest?"), ("## Rye", "\\## Rye"), ("``` rye", "\\``` rye"),
    ("~~~ rye", "\\~~~ rye"), ("- ``` rye", "- \\``` rye"), ("# Rye", "# Rye"), ("Rye ## x ``` y", "Rye ## x ``` y"),
    ("Is a<b, and 5% of <LOD?", "Is a<b, and 5% of <LOD?"), ("Rye <!-- x", "Rye \\<!-- x"),
    ("<b>rye</b>", "\\<b>rye\\</b>"),
    ("Rye %%% x", "Rye %\\%\\% x"), ("Is `<b>` a tag?", "Is `<b>` a tag?"), ("\\\\<b> \\<i>", "\\\\\\<b> \\<i>"),
])
def test_a_question_is_quoted(question: str, line: str) -> None:
    assert pages.on_one_line(question) == line
    text = page(DERIVED, body=f"[[{SOURCE}]]").replace("## Question\n", f"## Question\n\n{line} [[x]] ![[loaf]] [[\n")
    parsed = pages.parse(DERIVED, text)
    assert parsed.links == [SOURCE]
    assert [section.title for section in parsed.sections] == ["Question", "Factual grounding", "Synthesis", "Caveats"]
    assert problems(DERIVED, text) == ""
    assert pages.parse(YEAST, page(YEAST, body="## Question\n[[x]]")).links == ["x"], "only an answer quotes one"
