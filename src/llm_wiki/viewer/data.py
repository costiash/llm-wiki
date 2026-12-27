"""Vault graph, page HTML, backlinks, provenance, and .obsidian/ config reader."""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from llm_wiki import custody, history, markup, pages, schema, sources, state
from llm_wiki.paths import DERIVED_PREFIX, Vault
from llm_wiki.state import Wiki

_H1 = re.compile(r"^#\s+(.+?)\s*#*\s*$")
_SLUG_CLEAN = re.compile(r"[^a-z0-9]+")
_TOKEN = re.compile(r'(-?)(path|tag|file):(?:/((?:\\.|[^/])*)/|"([^"]*)"|(\S+))')
_DEFAULT_GRAPH: dict[str, Any] = {
    "search": r"path:/^wiki\// -path:/^wiki\/(index|log)\.md$/",
    "showTags": False,
    "showAttachments": False,
    "hideUnresolved": False,
    "showOrphans": True,
    "colorGroups": [],
    "showArrow": False,
    "textFadeMultiplier": -1.0,
    "nodeSizeMultiplier": 0.95,
    "lineSizeMultiplier": 0.5,
    "centerStrength": 0.18,
    "repelStrength": 18,
    "linkStrength": 0.95,
    "linkDistance": 250,
}
_DEFAULT_PLUGINS: dict[str, bool] = {
    "file-explorer": True,
    "global-search": True,
    "switcher": True,
    "graph": True,
    "backlink": True,
    "outgoing-link": True,
    "page-preview": True,
    "properties": True,
    "outline": True,
}
_FALLBACK_HEX = "#4a90e2"
_GROUP_LABELS = (
    ("derived", "Derived"),
    ("source", "Source"),
    ("methodology", "Methodology"),
    ("concept", "Concept"),
    ("entity", "Entity"),
)
_VAULT_DOCS = (("charter", "CHARTER.md", "Charter"), ("index", "wiki/index.md", "Index"), ("log", "wiki/log.md", "Log"))
_DID_LABELS = {
    "created": "written",
    "updated": "updated",
    "traced": "traced",
    "edited": "repaired",
    "deleted": "deleted",
}


def load_obsidian(vault: Vault) -> dict[str, Any]:
    """Read .obsidian/graph.json (falling back to graph.default.json), core-plugins.json, and app.json."""
    obs = vault.root / ".obsidian"
    graph_file = obs / "graph.json"
    if not graph_file.is_file():
        graph_file = obs / "graph.default.json"
    graph = {**_DEFAULT_GRAPH, **_read_json_dict(graph_file)}
    plugins = {**_DEFAULT_PLUGINS, **_read_bool_dict(obs / "core-plugins.json")}
    app = _read_json_dict(obs / "app.json")
    raw_groups = graph.get("colorGroups")
    groups = _normalize_groups(raw_groups if isinstance(raw_groups, list) else [])
    graph["colorGroups"] = groups
    source_name = graph_file.name if graph_file.is_file() else "built-in defaults"
    return {"graph": graph, "plugins": plugins, "app": app, "graph_source": source_name}


def fingerprint(vault: Vault) -> str:
    """Return a fast digest of live wiki pages, .obsidian configs, and custody state for live refresh."""
    digest = hashlib.sha256()
    obs_dir = vault.root / ".obsidian"
    watched = [
        vault.charter,
        vault.config,
        vault.index,
        vault.log,
        vault.ops_ledger,
        vault.history_end,
        vault.sources_ledger,
        *(sorted(obs_dir.glob("*.json")) if obs_dir.is_dir() else ()),
        *pages.files(vault).values(),
    ]
    for path in watched:
        try:
            stat = path.stat()
        except OSError:
            continue
        rel = path.relative_to(vault.root).as_posix()
        digest.update(f"{rel}:{stat.st_mtime_ns}:{stat.st_size}\n".encode())
    return digest.hexdigest()[:24]


def snapshot(wiki: Wiki) -> dict[str, Any]:
    """Build a JSON-serializable read-only snapshot of the vault for the localhost viewer."""
    vault = wiki.vault
    obsidian = load_obsidian(vault)
    graph_cfg = obsidian["graph"]
    loaded = pages.load_all(vault)
    kind_headings = {kind.type: kind.heading for kind in schema.build(wiki.config).kinds}
    steps = state.read_results(vault)
    source_by_page = {row.page: row for row in sources.load(vault) if row.page}
    search_query = str(graph_cfg.get("search", ""))
    groups: list[dict[str, str]] = graph_cfg["colorGroups"]

    page_records: dict[str, dict[str, Any]] = {}
    backlinks: dict[str, list[dict[str, str]]] = {slug: [] for slug in loaded}
    all_edges: list[dict[str, Any]] = []
    unresolved_nodes: dict[str, dict[str, Any]] = {}
    all_tags: dict[str, int] = {}

    for slug, page in loaded.items():
        rel_path = vault.page(slug).relative_to(vault.root).as_posix()
        title = _page_title(slug, page)
        page_type = str(page.front.get("type") or _infer_type(slug))
        tags = _string_list(page.front.get("tags"))
        for tag in tags:
            all_tags[tag] = all_tags.get(tag, 0) + 1
        color, group_label = _match_group(rel_path, tags, groups, kind_headings.get(page_type, page_type.title()))
        included = matches_query(search_query, rel_path, tags)
        outgoing = _collect_links(slug, page)
        outline, rendered_html = _render_page_body(page, loaded)
        provenance = _page_provenance(rel_path, slug, steps)
        src_row = source_by_page.get(slug)

        resolved_out: list[dict[str, Any]] = []
        for target in outgoing:
            exists = target in loaded
            resolved_out.append({"slug": target, "exists": exists})
            if included:
                if exists:
                    all_edges.append({"source": slug, "target": target, "resolved": True})
                elif not graph_cfg.get("hideUnresolved", False):
                    all_edges.append({"source": slug, "target": target, "resolved": False})
                    unresolved_nodes.setdefault(target, {
                        "id": target, "title": target, "type": "unresolved", "layer": "unresolved",
                        "color": "#a8231b", "group": "Unresolved", "rel_path": "", "unresolved": True,
                        "stale": False, "degree": 0, "summary": "Referenced link with no live page yet.",
                    })
            if exists:
                backlinks[target].append({
                    "slug": slug, "title": title, "type": page_type,
                    "snippet": _link_snippet(page.body, target),
                })

        page_records[slug] = {
            "slug": slug,
            "rel_path": rel_path,
            "title": title,
            "type": page_type,
            "kind_heading": kind_headings.get(page_type, page_type.title()),
            "layer": "derived" if slug.startswith(DERIVED_PREFIX) else "source",
            "color": color,
            "group": group_label,
            "in_graph": included,
            "created": str(page.front.get("created", "")),
            "updated": str(page.front.get("updated", "")),
            "summary": str(page.front.get("index_summary", "")),
            "tags": tags,
            "stale": bool(page.front.get("stale", False)),
            "stale_by_citation": page.front.get("stale_by_citation") or {},
            "supersedes": str(page.front.get("supersedes", "")),
            "source_origin": src_row.path if src_row else "",
            "source_title": src_row.title if src_row else "",
            "word_count": len(page.body.split()),
            "outline": outline,
            "html": rendered_html,
            "outgoing": resolved_out,
            "backlinks": [],
            "properties": _clean_properties(page.front),
            "provenance": provenance,
            "searchable": " ".join([
                slug, title, page_type, str(page.front.get("index_summary", "")),
                " ".join(tags), pages.without_code(page.body),
            ]).lower(),
            "error": page.error or "",
        }

    for slug, items in backlinks.items():
        page_records[slug]["backlinks"] = items

    nodes = _build_nodes(page_records, all_edges, unresolved_nodes)
    custody_gaps = history.gaps(wiki)
    vault_docs = _read_vault_docs(vault, loaded)
    return {
        "fingerprint": fingerprint(vault),
        "meta": {
            "name": wiki.config.name,
            "page_count": len(loaded),
            "source_count": len(sources.load(vault)),
            "edge_count": len(all_edges),
            "custody_steps": len(steps),
            "custody_ok": custody_gaps == [],
            "custody_gaps": [] if custody_gaps is None else custody_gaps,
            "custody_unfinished": custody_gaps is None,
            "types": [{"type": k.type, "heading": k.heading} for k in schema.build(wiki.config).kinds],
        },
        "obsidian": obsidian,
        "graph": {"nodes": nodes, "edges": all_edges},
        "pages": page_records,
        "docs": vault_docs,
        "tags": sorted(all_tags.items(), key=lambda item: (-item[1], item[0])),
    }


def matches_query(query: str, rel_path: str, tags: Sequence[str] = ()) -> bool:
    """Evaluate a subset of Obsidian's graph search/colorGroup query syntax against a vault path."""
    tokens = list(_TOKEN.finditer(query.strip()))
    if not tokens:
        return True
    tag_set = {tag.lower().lstrip("#") for tag in tags}
    for match in tokens:
        negated, field, regex_pat, quoted, bare = match.groups()
        hit = _token_matches(field, regex_pat, quoted or bare or "", rel_path, tag_set)
        if (not negated and not hit) or (negated and hit):
            return False
    return True


def _token_matches(field: str, regex_pat: str | None, literal: str, rel_path: str, tag_set: set[str]) -> bool:
    if field == "tag":
        wanted = (regex_pat or literal).lower().lstrip("#")
        if regex_pat is not None:
            return _safe_search(regex_pat, " ".join(tag_set))
        return any(tag == wanted or tag.startswith(f"{wanted}/") for tag in tag_set)
    target = Path(rel_path).stem if field == "file" else rel_path
    if regex_pat is not None:
        return _safe_search(regex_pat, target)
    return literal.lower() in target.lower()


def _safe_search(js_regex: str, text: str) -> bool:
    pattern = js_regex.replace(r"\/", "/")
    try:
        return re.search(pattern, text) is not None
    except re.error:
        return False


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _read_bool_dict(path: Path) -> dict[str, bool]:
    raw = _read_json_dict(path)
    return {key: bool(val) for key, val in raw.items() if isinstance(val, bool)}


def _rgb_to_hex(rgb: object) -> str:
    if isinstance(rgb, int) and 0 <= rgb <= 0xFFFFFF:
        return f"#{rgb:06x}"
    return _FALLBACK_HEX


def _group_label(query: str, index_num: int) -> str:
    lower = query.lower()
    for key, label in _GROUP_LABELS:
        if key in lower:
            return label
    cleaned = re.sub(r"^path:/\^?wiki\\?/", "", query).strip("/$")
    return cleaned[:24] or f"Group {index_num + 1}"


def _normalize_groups(raw_groups: Sequence[object]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for idx, entry in enumerate(raw_groups):
        if not isinstance(entry, dict):
            continue
        query = str(entry.get("query", "")).strip()
        color_obj = entry.get("color")
        rgb = color_obj.get("rgb") if isinstance(color_obj, dict) else None
        if query:
            out.append({"query": query, "color": _rgb_to_hex(rgb), "label": _group_label(query, idx)})
    return out


def _match_group(
    rel_path: str, tags: Sequence[str], groups: Sequence[Mapping[str, str]], default_label: str,
) -> tuple[str, str]:
    for group in groups:
        if matches_query(group["query"], rel_path, tags):
            return group["color"], group["label"]
    return _FALLBACK_HEX, default_label


def _page_title(slug: str, page: pages.Page) -> str:
    for line in page.body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if match := _H1.match(stripped):
            return match[1].strip()
        break
    return pages.topic(slug).replace("-", " ").title()


def _infer_type(slug: str) -> str:
    return slug.partition("-")[0] or "page"


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, (str, int, float))]


def _collect_links(slug: str, page: pages.Page) -> list[str]:
    seen: dict[str, None] = {}
    for target in page.links:
        if target and target != slug and pages.NOT_WHOLE not in target:
            seen[target] = None
    for field in ("sources", "derived_citations", "supersedes"):
        raw = page.front.get(field)
        items = raw if isinstance(raw, list) else ([raw] if isinstance(raw, str) else [])
        for entry in items:
            for target in pages.wikilinks(str(entry)):
                if target and target != slug and pages.NOT_WHOLE not in target:
                    seen[target] = None
    return list(seen)


def _anchor_id(title: str, counts: dict[str, int]) -> str:
    base = _SLUG_CLEAN.sub("-", title.lower()).strip("-") or "section"
    num = counts.get(base, 0) + 1
    counts[base] = num
    return base if num == 1 else f"{base}-{num}"


def _make_linker(known: Mapping[str, pages.Page]) -> markup.Link:
    def render_link(target: str, shown: str, _whole: str) -> str:
        label = html.escape(shown or target)
        slug_esc = html.escape(target)
        if target in known:
            return f'<a class="wikilink" data-slug="{slug_esc}" href="#page/{slug_esc}">{label}</a>'
        return f'<span class="wikilink is-unresolved" data-slug="{slug_esc}">{label}</span>'

    return render_link


def _render_page_body(page: pages.Page, known: Mapping[str, pages.Page]) -> tuple[list[dict[str, str]], str]:
    linker = _make_linker(known)
    outline: list[dict[str, str]] = []
    counts: dict[str, int] = {}
    chunks: list[str] = []
    intro_lines: list[str] = []
    in_section = False
    for line, is_code in pages.code_lines(page.body):
        if not in_section and not is_code and _H1.match(line.strip()):
            continue
        heading = None if is_code else pages.title_of(line)
        if heading is not None:
            in_section = True
            break
        intro_lines.append(line)
    if intro := "\n".join(intro_lines).strip():
        chunks.append(_relevel_headings(markup.blocks(intro, linker), "h2"))
    for section in page.sections:
        sec_id = _anchor_id(section.title, counts)
        outline.append({"id": sec_id, "title": section.title})
        heading_html = markup.inline(section.title, linker)
        body_html = _relevel_headings(markup.blocks(section.text, linker), "h3")
        chunks.append(f'<section class="page-section" id="sec-{html.escape(sec_id)}">'
                      f"<h2>{heading_html}</h2>{body_html}</section>")
    if not chunks and page.body.strip():
        chunks.append(_relevel_headings(markup.blocks(page.body, linker), "h2"))
    return outline, "\n".join(chunks)


def _relevel_headings(fragment: str, tag: str) -> str:
    return fragment.replace("<h4>", f"<{tag}>").replace("</h4>", f"</{tag}>")


def _link_snippet(body: str, target: str) -> str:
    needle = f"[[{target}"
    for raw_line in body.splitlines():
        if needle in raw_line:
            text = re.sub(r"\s+", " ", raw_line).strip().lstrip("-* ")
            return text[:180] + ("..." if len(text) > 180 else "")
    return ""


def _clean_properties(front: Mapping[str, Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for key, value in front.items():
        if isinstance(value, list):
            shown = ", ".join(str(item) for item in value)
        elif isinstance(value, dict):
            shown = json.dumps(value, ensure_ascii=False)
        else:
            shown = str(value)
        rows.append({"key": str(key), "value": shown})
    return rows


def _page_provenance(rel_path: str, slug: str, steps: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    timeline: list[dict[str, Any]] = []
    for done in steps:
        changed = custody.changed(done)
        action = _step_action(done, rel_path, slug, changed)
        if not action:
            continue
        verdicts = [
            {
                "name": str(item.get("name", "")),
                "outcome": str(item.get("outcome", "")),
                "model": str(item.get("model", "")),
            }
            for item in (done.get("verdicts") or [])
            if isinstance(item, dict)
        ]
        timeline.append({
            "id": str(done.get("id", "")),
            "at": str(done.get("at", "")),
            "kind": str(done.get("kind", "")),
            "action": action,
            "subject": str(done.get("subject", "")),
            "source": str(done.get("source", "")),
            "verdicts": verdicts,
        })
    return timeline


def _step_action(done: Mapping[str, Any], rel_path: str, slug: str, changed: Mapping[str, Any]) -> str:
    for field, label in _DID_LABELS.items():
        items = done.get(field)
        if isinstance(items, list) and slug in items:
            return label
    if rel_path in changed:
        before, after = changed[rel_path]
        if before is None and after is not None:
            return "written"
        return "deleted" if after is None else "updated"
    return ""


def _build_nodes(
    records: Mapping[str, Mapping[str, Any]],
    edges: Sequence[Mapping[str, Any]],
    unresolved: Mapping[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    degree: dict[str, int] = {}
    for edge in edges:
        src, dst = str(edge["source"]), str(edge["target"])
        degree[src] = degree.get(src, 0) + 1
        degree[dst] = degree.get(dst, 0) + 1
    nodes: list[dict[str, Any]] = [
        {
            "id": slug,
            "title": rec["title"],
            "type": rec["type"],
            "layer": rec["layer"],
            "color": rec["color"],
            "group": rec["group"],
            "rel_path": rec["rel_path"],
            "tags": rec["tags"],
            "unresolved": False,
            "stale": rec["stale"],
            "degree": degree.get(slug, 0),
            "summary": rec["summary"],
        }
        for slug, rec in records.items()
        if rec["in_graph"]
    ]
    for slug, node in unresolved.items():
        nodes.append({**node, "degree": degree.get(slug, 0)})
    return nodes


def _read_vault_docs(vault: Vault, known: Mapping[str, pages.Page]) -> dict[str, dict[str, str]]:
    linker = _make_linker(known)
    docs: dict[str, dict[str, str]] = {}
    for key, rel_path, title in _VAULT_DOCS:
        path = vault.root / rel_path
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        docs[key] = {
            "id": key,
            "rel_path": rel_path,
            "title": title,
            "html": _relevel_headings(markup.blocks(text, linker), "h2"),
        }
    return docs
