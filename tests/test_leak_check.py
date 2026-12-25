from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import leak_check
import pytest

SCRIPT = Path(leak_check.__file__)
# Put together at run time, so this file does not trip the check it tests.
HOME = "/" + "home/someone"
MAC_HOME = "/" + "Users/someone"
WINDOWS_HOME = "C:" + r"\Users\someone"
EMAIL = "someone" + "@real-company.io"
LEAKS = [
    HOME,
    MAC_HOME,
    WINDOWS_HOME,
    WINDOWS_HOME.replace("\\", "\\\\"),
    r'{"stderr": "failed\n' + HOME + '"}',
    "cc -L" + HOME,
    "/mnt/c" + MAC_HOME,
    HOME.replace("/", "%2F"),
    "projects/" + HOME.replace("/", "-") + "-repo",
    EMAIL,
    "someone" + "@notexample.com",
    "someone" + "@example.com.evil.io",
    "git@github.com and " + EMAIL,
    "SecretProject",
    "the Acme file",
]


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in os.environ:
        if name.startswith("GIT_"):  # set inside a git hook, and they point at the real repo
            monkeypatch.delenv(name)
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Test Person")
    git(tmp_path, "config", "user.email", "test.person@example.com")
    (tmp_path / ".gitignore").write_text(f"{leak_check.WORDS_FILE}\n")
    (tmp_path / leak_check.WORDS_FILE).write_text("# comment\n\nsecretproject\n\\bacme\\b\n")
    return tmp_path


def run(repo: Path, *options: str, public: bool = False, branch: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *options], cwd=repo, capture_output=True, text=True,
                          check=False, env={**os.environ, "GITHUB_ACTIONS": "true" if public else "",
                                             "GITHUB_HEAD_REF": branch})


def test_clean_repo_passes_and_lists_identities(repo: Path) -> None:
    (repo / "a.md").write_text(
        "/home/<name>/x, $HOME/x, ~/x, https://site.example/home/page, "
        "someone@example.com, git@github.com:owner/repo.git, acmeism, the -home-page-link class\n" + "@pytest.fixture\n"
    )
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Clean message\n\nCo-Authored-By: Claude <noreply@anthropic.com>")
    result = run(repo)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Test Person <test.person@example.com>" in result.stdout


@pytest.mark.parametrize("leak", LEAKS)
@pytest.mark.parametrize("staged", [True, False])
def test_leak_in_a_tracked_or_new_file_fails(repo: Path, leak: str, *, staged: bool) -> None:
    (repo / "a.txt").write_text(f"fine\nsee {leak}\n")
    if staged:
        git(repo, "add", ".")
    result = run(repo)
    assert result.returncode == 1
    assert "a.txt:2: " in result.stdout


def test_leak_in_binary_file_path_and_link_fails(repo: Path) -> None:
    (repo / "blob.bin").write_bytes(b"\xff\x00\n" + EMAIL.encode())
    (repo / "secretproject.txt").write_text("fine\n")
    (repo / "link").symlink_to(HOME)
    (repo / "wide.txt").write_text(HOME, encoding="utf-16")
    result = run(repo)
    assert result.returncode == 1
    for expected in ("blob.bin:2: email", "path secretproject.txt: private word", "link (link target)", "wide.txt:1: "):
        assert expected in result.stdout


@pytest.mark.parametrize("on_disk", ["fixed\n", None])
def test_leak_that_is_staged_but_gone_from_disk_fails(repo: Path, on_disk: str | None) -> None:
    path = repo / "a.txt"
    path.write_text(HOME)
    git(repo, "add", ".")
    if on_disk is None:
        path.unlink()
    else:
        path.write_text(on_disk)
    result = run(repo)
    assert result.returncode == 1
    assert "a.txt (staged):1: home path" in result.stdout


def commit(repo: Path, message: str, *options: str) -> None:
    git(repo, *options, "commit", "-q", "--allow-empty", "-m", message)


def test_leak_in_an_old_commit_on_another_branch_fails(repo: Path) -> None:
    commit(repo, "Start")
    git(repo, "checkout", "-qb", "other")
    commit(repo, f"Clean title\n\nfrom {HOME}")
    commit(repo, "Clean")
    git(repo, "checkout", "-q", "-")
    result = run(repo)
    assert result.returncode == 1
    assert result.stdout.count("home path") == 1


def test_leak_removed_by_a_later_commit_fails(repo: Path) -> None:
    (repo / "a.txt").write_text(HOME)
    git(repo, "add", ".")
    commit(repo, "Add")
    git(repo, "rm", "-q", "a.txt")
    commit(repo, "Remove")
    result = run(repo)
    assert result.returncode == 1
    assert "commit " in result.stdout.partition("Identities")[0]


@pytest.mark.parametrize(
    "command", [["branch", "secretproject-x"], ["tag", "secretproject-1"], ["tag", "-a", "v1", "-m", HOME]]
)
def test_leak_in_a_branch_or_tag_fails(repo: Path, command: list[str]) -> None:
    commit(repo, "Start")
    git(repo, *command)
    assert run(repo).returncode == 1


def test_identities_list_everyone_and_a_subfolder_checks_the_whole_repo(repo: Path) -> None:
    commit(repo, "Start")
    git(repo, "checkout", "-qb", "other")
    commit(repo, "More", "-c", "author.name=Ann", "-c", "committer.name=Carl")
    git(repo, "-c", "user.name=Tess", "tag", "-a", "v1", "-m", "Release")
    git(repo, "checkout", "-q", "-")
    (repo / "a.txt").write_text(HOME)
    (repo / "sub").mkdir()
    result = run(repo / "sub")
    assert result.returncode == 1
    for name in ("Ann", "Carl", "Tess", "Test Person"):
        assert f"  {name} <test.person@example.com>" in result.stdout


def test_one_very_long_line_is_quick(repo: Path) -> None:
    (repo / "a.txt").write_text("a" * 1_000_000)
    subprocess.run([sys.executable, str(SCRIPT)], cwd=repo, capture_output=True, check=True, timeout=20)


def test_ignored_file_is_not_checked(repo: Path) -> None:
    (repo / ".gitignore").write_text(f"{leak_check.WORDS_FILE}\nprivate.md\n")
    (repo / "private.md").write_text(HOME)
    assert run(repo).returncode == 0


@pytest.mark.parametrize("content", [None, "# only a comment\n", "broken(\n"])
def test_missing_empty_or_broken_word_list_fails(repo: Path, content: str | None) -> None:
    words = repo / leak_check.WORDS_FILE
    if content is None:
        words.unlink()
    else:
        words.write_text(content)
    result = run(repo)
    assert result.returncode == 2
    assert "word list" in result.stderr


def test_without_the_words_it_says_so_and_finds_the_rest(repo: Path) -> None:
    (repo / leak_check.WORDS_FILE).unlink()
    (repo / "a.txt").write_text("secretproject\n")
    result = run(repo, "--without-words")
    assert result.returncode == 0
    assert "NOT looked for" in result.stdout
    (repo / "a.txt").write_text(HOME)
    assert run(repo, "--without-words").returncode == 1


def test_branches_of_the_remote_and_of_a_pull_request_count(repo: Path) -> None:
    commit(repo, "Start")
    assert run(repo, branch="fine").returncode == 0
    assert "branch names" in run(repo, branch="secretproject-x").stdout
    git(repo, "update-ref", "refs/remotes/origin/secretproject-x", "HEAD")
    assert "branch names" in run(repo).stdout


def test_a_file_cannot_pass_for_the_number_of_a_commit(repo: Path) -> None:
    (repo / "x.bin").write_bytes(b"\x01" + EMAIL.encode() + b"\n")
    git(repo, "add", ".")
    commit(repo, "Start")
    said = run(repo, public=True).stdout
    assert re.search(r"^commit [0-9a-f]{4,}:", said, re.MULTILINE), said
    assert EMAIL not in said


@pytest.mark.parametrize("staged", [True, False])
def test_a_public_log_shows_where_and_not_what(repo: Path, *, staged: bool) -> None:
    (repo / leak_check.WORDS_FILE).write_text("^secret\nsecretproject$\n")
    (repo / "a.txt").write_text(f"{EMAIL}\nsecretproject\n{HOME}\n")
    (repo / "secretproject.txt").write_text(HOME)
    if staged:
        git(repo, "add", ".")
        (repo / "secretproject.txt").write_text(EMAIL)
    commit(repo, "secretproject")
    result = run(repo, public=True)
    assert result.returncode == 1
    assert {"a.txt:1: email", "a.txt:2: private word", "a.txt:3: home path"} <= set(result.stdout.splitlines())
    for secret in ("secretproject", EMAIL, HOME, "Test Person"):
        assert secret not in result.stdout + result.stderr
