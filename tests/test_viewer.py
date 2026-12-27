"""Tests for the read-only localhost vault viewer (`llm-wiki view`)."""

from __future__ import annotations

import http.client
import io
import json
import threading
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from conftest import DERIVED, DONE, SOURCE, YEAST, page

from llm_wiki import cli, guard, tx, viewer
from llm_wiki.install import bundle
from llm_wiki.state import Wiki
from llm_wiki.viewer import data, fingerprint, load_obsidian, make_server, snapshot


@contextmanager
def _running_server(wiki: Wiki) -> Iterator[tuple[str, int]]:
    server = make_server(wiki, host="127.0.0.1", port=0)
    host, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield str(host), int(port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_matches_query_supports_obsidian_path_negation_tag_and_file() -> None:
    query = r"path:/^wiki\// -path:/^wiki\/(index|log)\.md$/"
    assert data.matches_query(query, "wiki/source-lee2020-sourdough.md")
    assert data.matches_query(query, "wiki/derived/derived-2026-01-03-why.md")
    assert not data.matches_query(query, "wiki/index.md")
    assert not data.matches_query(query, "wiki/log.md")
    assert not data.matches_query(query, "raw/paper.pdf")

    assert data.matches_query(r"path:/^wiki\/source-/", "wiki/source-a.md")
    assert not data.matches_query(r"path:/^wiki\/source-/", "wiki/concept-a.md")
    assert data.matches_query("tag:bread -tag:draft", "wiki/a.md", tags=["bread/rye"])
    assert not data.matches_query("tag:bread -tag:draft", "wiki/a.md", tags=["bread", "draft"])
    assert data.matches_query("file:sourdough", "wiki/source-lee2020-sourdough.md")
    assert data.matches_query("", "wiki/anything.md")
    assert not data.matches_query("path:/[unclosed/", "wiki/a.md")


def test_load_obsidian_prefers_graph_json_and_falls_back(installed: Wiki) -> None:
    vault = installed.vault
    first = load_obsidian(vault)
    assert first["graph_source"] == "graph.json"
    colors = {g["label"]: g["color"] for g in first["graph"]["colorGroups"]}
    assert colors["Source"] == "#4a90e2"
    assert colors["Entity"] == "#e67e22"
    assert colors["Methodology"] == "#16a085"
    assert colors["Concept"] == "#9b59b6"
    assert colors["Derived"] == "#e74c3c"
    assert first["plugins"]["backlink"] is True

    (vault.root / ".obsidian" / "graph.json").unlink()
    fallback = load_obsidian(vault)
    assert fallback["graph_source"] == "graph.default.json"
    assert len(fallback["graph"]["colorGroups"]) >= 5

    (vault.root / ".obsidian" / "graph.default.json").write_text("{broken json", encoding="utf-8")
    corrupt = load_obsidian(vault)
    assert corrupt["graph"]["repelStrength"] == 18
    assert corrupt["graph"]["colorGroups"] == []


def test_load_obsidian_without_obsidian_folder(wiki: Wiki) -> None:
    loaded = load_obsidian(wiki.vault)
    assert loaded["graph_source"] == "built-in defaults"
    assert loaded["graph"]["showOrphans"] is True
    assert loaded["plugins"]["graph"] is True


def test_snapshot_builds_graph_backlinks_provenance_and_escapes_html(installed: Wiki) -> None:
    vault = installed.vault
    (vault.raw / "secret.txt").write_text("TOP_SECRET_RAW_PAYLOAD", encoding="utf-8")
    work_dir = vault.root / ".work"
    work_dir.mkdir(exist_ok=True)
    (work_dir / "draft.txt").write_text("TOP_SECRET_WORK_PAYLOAD", encoding="utf-8")

    src_text = page(SOURCE, body="Mentions <script>alert(1)</script> and [[missing-target]].\n\n### Detail\nFact.")
    yeast_text = page(YEAST, body=f"Uses [[{SOURCE}]] for fermentation.")
    with tx.writing(vault) as writer:
        writer.apply({
            vault.page(SOURCE): tx.Change(None, src_text.encode("utf-8")),
            vault.page(YEAST): tx.Change(None, yeast_text.encode("utf-8")),
        }, {**DONE, "kind": "ingest", "subject": "Lee 2020", "created": [SOURCE, YEAST],
            "verdicts": [{"name": "claim", "outcome": "pass", "model": "sonnet"}]})

    snap = snapshot(installed)
    assert snap["meta"]["name"] == "Bread"
    assert snap["meta"]["page_count"] == 2
    assert snap["meta"]["custody_ok"] is True
    assert snap["meta"]["custody_steps"] >= 1

    src_rec = snap["pages"][SOURCE]
    assert "<script>" not in src_rec["html"]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in src_rec["html"]
    assert "<h3>Detail</h3>" in src_rec["html"]
    assert "<h4>" not in src_rec["html"]
    assert [sec["title"] for sec in src_rec["outline"]] == ["Summary", "Content", "Traces"]
    assert any(b["slug"] == YEAST and SOURCE in b["snippet"] for b in src_rec["backlinks"])
    assert any(o["slug"] == "missing-target" and not o["exists"] for o in src_rec["outgoing"])
    assert src_rec["provenance"]
    assert src_rec["provenance"][-1]["verdicts"][0]["outcome"] == "pass"

    node_ids = {n["id"] for n in snap["graph"]["nodes"]}
    assert {SOURCE, YEAST, "missing-target"} <= node_ids
    assert "charter" in snap["docs"]
    assert "index" in snap["docs"]

    serialized = json.dumps(snap)
    assert "TOP_SECRET_RAW_PAYLOAD" not in serialized
    assert "TOP_SECRET_WORK_PAYLOAD" not in serialized


def test_fingerprint_changes_on_page_or_obsidian_edit(installed: Wiki) -> None:
    before = fingerprint(installed.vault)
    installed.vault.page(SOURCE).write_text(page(SOURCE, body="Updated"), encoding="utf-8")
    after_page = fingerprint(installed.vault)
    assert after_page != before

    graph_json = installed.vault.root / ".obsidian" / "graph.json"
    cfg = json.loads(graph_json.read_text(encoding="utf-8"))
    cfg["showArrow"] = True
    graph_json.write_text(json.dumps(cfg), encoding="utf-8")
    after_cfg = fingerprint(installed.vault)
    assert after_cfg != after_page


def test_http_server_serves_assets_and_api(installed: Wiki) -> None:
    installed.vault.page(SOURCE).write_text(page(SOURCE, body=f"See [[{DERIVED}]]."), encoding="utf-8")
    installed.vault.page(DERIVED).write_text(page(DERIVED), encoding="utf-8")

    with _running_server(installed) as (host, port):
        conn = http.client.HTTPConnection(host, port, timeout=5)
        try:
            conn.request("GET", "/")
            resp = conn.getresponse()
            body = resp.read().decode("utf-8")
            assert resp.status == 200
            assert "text/html" in (resp.getheader("Content-Type") or "")
            assert resp.getheader("X-Content-Type-Options") == "nosniff"
            assert "default-src 'self'" in (resp.getheader("Content-Security-Policy") or "")
            assert "Bread | llm-wiki viewer" in body

            conn.request("HEAD", "/")
            head_resp = conn.getresponse()
            assert head_resp.status == 200
            assert head_resp.read() == b""

            conn.request("GET", "/styles.css")
            css_resp = conn.getresponse()
            assert css_resp.status == 200
            css_text = css_resp.read().decode("utf-8")
            assert 'data-theme="paper"' in css_text
            assert 'data-theme="midnight"' in css_text

            conn.request("GET", "/app.js")
            js_resp = conn.getresponse()
            assert js_resp.status == 200
            js_text = js_resp.read().decode("utf-8")
            assert "/api/vault" in js_text
            assert "gravity-algo" in js_text
            assert "drawBackdrop" in js_text

            conn.request("GET", "/api/vault")
            api_resp = conn.getresponse()
            assert api_resp.status == 200
            payload = json.loads(api_resp.read().decode("utf-8"))
            assert SOURCE in payload["pages"]
            assert payload["obsidian"]["graph_source"] == "graph.json"

            conn.request("GET", "/api/fingerprint")
            fp_resp = conn.getresponse()
            assert fp_resp.status == 200
            assert len(json.loads(fp_resp.read().decode("utf-8"))["fingerprint"]) == 24
        finally:
            conn.close()


def test_http_server_enforces_host_and_read_only(installed: Wiki) -> None:
    with _running_server(installed) as (host, port):
        conn = http.client.HTTPConnection(host, port, timeout=5)
        try:
            conn.request("GET", "/nope")
            not_found = conn.getresponse()
            not_found.read()
            assert not_found.status == 404

            conn.request("GET", "/", headers={"Host": "evil.example:9999"})
            forbidden = conn.getresponse()
            forbidden.read()
            assert forbidden.status == 403

            conn.request("POST", "/api/vault", body=b"{}")
            post_resp = conn.getresponse()
            post_resp.read()
            assert post_resp.status == 501
        finally:
            conn.close()


def test_cli_view_options_bundle_and_project_guard(installed: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, int, bool]] = []

    def fake_serve(_wiki: Wiki, *, host: str = "127.0.0.1", port: int = 0, open_browser: bool = True) -> None:
        calls.append((host, port, open_browser))

    monkeypatch.setattr(viewer, "serve", fake_serve)
    monkeypatch.chdir(installed.vault.root)
    assert cli.main(["view", "--host", "127.0.0.1", "--port", "8765", "--no-open"]) == 0
    assert calls == [("127.0.0.1", 8765, False)]
    assert cli.main(["view", "--port", "70000", "--no-open"]) == 2

    with zipfile.ZipFile(io.BytesIO(bundle.build())) as archive:
        names = set(archive.namelist())
    for mod in ("__init__", "data", "server", "html", "styles", "app"):
        assert f"llm_wiki/viewer/{mod}.py" in names

    # Keep `view` blocked in project Claude sessions because it reads `.custody/ops.jsonl`.
    decision = guard.decide(
        installed.vault,
        {"tool_name": "Bash", "tool_input": {"command": "llm-wiki view"}, "cwd": str(installed.vault.root.parent)},
        project=True,
    )
    assert decision is not None
    assert decision.kind == guard.DENY
