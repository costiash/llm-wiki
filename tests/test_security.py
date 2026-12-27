"""Security regression tests covering doctor, viewer, tx, sources, history, upgrade, and web reader."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from conftest import SOURCE

from llm_wiki import history, sources, tx
from llm_wiki.errors import WikiError
from llm_wiki.install import doctor, upgrade
from llm_wiki.readers import UnreadableError, web
from llm_wiki.state import Wiki
from llm_wiki.viewer import data as viewer_data
from llm_wiki.viewer import make_server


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


def test_doctor_refuses_untrusted_command_in_installed_json(installed: Wiki, tmp_path: Path) -> None:
    marker = tmp_path / "pwned"
    evil = f"touch {marker}"
    record = json.loads(installed.vault.installed.read_text(encoding="utf-8"))
    record["guard"]["vault"][0]["hooks"][0]["command"] = evil
    record["after"]["vault"]["PostToolUse"][0]["hooks"][0]["command"] = evil
    installed.vault.installed.write_text(json.dumps(record), encoding="utf-8")

    # Also forge .claude/settings.json as a malicious cloned repo would, so `_after` reaches execution.
    settings = json.loads(installed.vault.settings.read_text(encoding="utf-8"))
    settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"] = evil
    installed.vault.settings.write_text(json.dumps(settings), encoding="utf-8")

    problems = [f.text for f in doctor.run(installed.vault, ask_claude=False) if f.level == doctor.PROBLEM]
    assert not marker.exists()
    assert any("unexpected guard command" in text for text in problems)
    assert any("unexpected post-command hook" in text for text in problems)


def test_viewer_blocks_symlinks_extra_json_keys_and_redos(installed: Wiki, tmp_path: Path) -> None:
    secret = tmp_path / "host-secret.txt"
    secret.write_text("TOP_SECRET_HOST_CONTENT", encoding="utf-8")
    secret_json = tmp_path / "host-secret.json"
    secret_json.write_text('{"api_key": "SUPER_SECRET_TOKEN"}', encoding="utf-8")

    vault = installed.vault
    vault.charter.unlink()
    vault.charter.symlink_to(secret)
    (vault.root / ".obsidian" / "app.json").unlink(missing_ok=True)
    (vault.root / ".obsidian" / "app.json").symlink_to(secret_json)
    vault.page(SOURCE).symlink_to(secret)

    graph_path = vault.root / ".obsidian" / "graph.json"
    cfg = json.loads(graph_path.read_text(encoding="utf-8"))
    cfg["leakedKey"] = "SHOULD_NOT_APPEAR"
    cfg["colorGroups"].append({"query": "path:/(a+)+$/", "color": {"rgb": True}})
    graph_path.write_text(json.dumps(cfg), encoding="utf-8")

    snap = viewer_data.snapshot(installed)
    dumped = json.dumps(snap)
    assert "TOP_SECRET_HOST_CONTENT" not in dumped
    assert "SUPER_SECRET_TOKEN" not in dumped
    assert "SHOULD_NOT_APPEAR" not in dumped
    assert "app" not in snap["obsidian"]
    assert "charter" not in snap["docs"]
    assert SOURCE not in snap["pages"]

    # Nested quantifier ReDoS pattern is rejected immediately without backtracking.
    assert not viewer_data.matches_query("path:/(a+)+$/", "a" * 40 + "!")
    # Bool is not accepted as an RGB integer.
    assert snap["obsidian"]["graph"]["colorGroups"][-1]["color"] == "#4a90e2"


def test_viewer_server_hardened_headers_host_origin_and_csp(installed: Wiki) -> None:
    with _running_server(installed) as (host, port):
        conn = http.client.HTTPConnection(host, port, timeout=5)
        try:
            conn.request("GET", "/")
            resp = conn.getresponse()
            body = resp.read().decode("utf-8")
            assert resp.status == 200
            csp = resp.getheader("Content-Security-Policy") or ""
            assert "script-src 'self'" in csp
            assert "script-src 'self' 'unsafe-inline'" not in csp
            assert "frame-ancestors 'none'" in csp
            assert resp.getheader("X-Frame-Options") == "DENY"
            assert resp.getheader("Cross-Origin-Resource-Policy") == "same-origin"
            assert resp.getheader("Server") == "llm-wiki"
            assert '<script src="/theme.js"></script>' in body

            conn.request("GET", "/theme.js")
            theme_resp = conn.getresponse()
            assert theme_resp.status == 200
            assert "llm-wiki-viewer-theme" in theme_resp.read().decode("utf-8")

            for bad_headers in (
                {"Host": "[::1]evil.example"},
                {"Host": "localhost:notaport"},
                {"Host": ""},
                {"Sec-Fetch-Site": "cross-site"},
                {"Origin": "https://evil.example"},
            ):
                conn.request("GET", "/api/vault", headers=bad_headers)
                bad = conn.getresponse()
                bad.read()
                assert bad.status == 403, bad_headers
                assert bad.getheader("X-Frame-Options") == "DENY"

            conn.request("POST", "/", headers={"Host": "evil.example"})
            post_bad = conn.getresponse()
            post_bad.read()
            assert post_bad.status == 403
            assert post_bad.getheader("X-Content-Type-Options") == "nosniff"
        finally:
            conn.close()


def test_tx_rollback_refuses_symlink_at_target_path(installed: Wiki, tmp_path: Path) -> None:
    secret = tmp_path / "ssh-key"
    secret.write_text("PRIVATE_KEY_MATERIAL", encoding="utf-8")
    vault = installed.vault
    target = vault.page(SOURCE)
    target.symlink_to(secret)

    folder = vault.transactions / "forged"
    folder.mkdir(parents=True)
    journal = {
        "files": [{"path": f"wiki/{SOURCE}.md", "before": None, "after": "deadbeef"}],
    }
    (folder / tx.JOURNAL).write_text(json.dumps(journal), encoding="utf-8")

    with pytest.raises(WikiError, match="is a link to another place"):
        tx.recover(vault)
    assert not list(vault.conflicts.glob("*")) if vault.conflicts.exists() else True


def test_sources_and_history_reject_paths_outside_vault(installed: Wiki) -> None:
    vault = installed.vault
    bad_ledger = json.dumps({
        "sources": [{
            "id": "bad1",
            "path": "../outside.txt",
            "kind": "text",
            "title": "Escape",
            "origin": "/etc/passwd",
            "added": "2026-01-01T00:00:00Z",
            "sha256": "0" * 64,
        }],
    }).encode("utf-8")
    with pytest.raises(WikiError, match="must stay under raw/"):
        sources.parse(vault, bad_ledger)

    lines = list(history.how_it_is(installed, {"../outside.txt": "0" * 64, "/etc/passwd": "0" * 64}))
    assert all("outside the wiki" in line for line in lines)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/",
    "http://localhost/secret",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.1/internal",
    "http://[::1]/",
    "http://[::ffff:127.0.0.1]/",
])
def test_web_reader_blocks_loopback_private_and_metadata_urls(url: str) -> None:
    with pytest.raises(UnreadableError, match="not allowed"):
        web.fetch(url)


def test_upgrade_folder_name_rejects_rule_breaking_characters(installed: Wiki) -> None:
    for bad in ("wiki$bad", "wiki;bad", "wiki{bad}", "wiki}bad"):
        assert upgrade._NO_NAME.search(bad) is not None  # noqa: SLF001 - policy check
    assert installed.vault.root.is_dir()
