"""install.sh, run by bash as a person runs it: from a file, from a pipe, with and without a terminal."""

from __future__ import annotations

import os
import pty
import select
import shutil
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import catchable

REPOSITORY = Path(__file__).resolve().parents[1]
SCRIPT = REPOSITORY / "install.sh"

pytestmark = pytest.mark.usefixtures("claude")


def commit(folder: Path) -> None:
    for command in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x", *command], cwd=folder, check=True)


@pytest.fixture(scope="module")
def clone(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Return a repository with what the installer needs of this one, as it is on the disk."""
    folder = tmp_path_factory.mktemp("clone") / "llm-wiki"
    for part in ("src", "template", "bin"):
        shutil.copytree(REPOSITORY / part, folder / part, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(REPOSITORY / ".gitignore", folder)
    commit(folder)
    return folder


def install(project: Path, *options: str, **environment: str) -> subprocess.CompletedProcess[str]:
    """Run it without a terminal."""
    return subprocess.run(["bash", SCRIPT, *options], cwd=project, capture_output=True, text=True, check=False,
                          stdin=subprocess.DEVNULL, start_new_session=True, env={**os.environ, **environment})


def everything(folder: Path) -> set[str]:
    return {str(path.relative_to(folder)) for path in folder.rglob("*")}


def test_it_installs_the_tool_and_a_wiki(project: Path, clone: Path, claude: Callable[..., None]) -> None:
    home = project.parent
    claude(name="bakery wiki")
    done = install(project, "--from", str(clone), "--yes", "--dir", "notes")
    assert done.returncode == 0, done.stderr
    assert "is not in your PATH" in done.stdout
    assert (project / "notes" / "wiki" / "index.md").is_file()
    assert (project / ".claude" / "settings.json").is_file()
    assert sorted(path.name for path in (home / ".local" / "share").iterdir()) == ["llm-wiki"]
    command = home / ".local" / "bin" / "llm-wiki"
    assert command.is_symlink()
    doctor = subprocess.run([command, "doctor"], cwd=project, capture_output=True, text=True, check=False)
    assert "This wiki works." in doctor.stdout, doctor.stdout
    (project / "notes" / "CLAUDE.md").unlink()
    assert "is back" in subprocess.run([command, "upgrade"], cwd=project, capture_output=True, text=True,
                                       check=True).stdout
    # Once more: the tool is replaced, and the wiki that is there stays as it is.
    before = everything(project)
    again = install(project, "--from", str(clone), "--yes")
    assert again.returncode == 1
    assert "there is a wiki already" in again.stderr
    assert everything(project) == before
    assert sorted(path.name for path in (home / ".local" / "share").iterdir()) == ["llm-wiki"]


def test_a_dry_run_writes_nothing(project: Path, clone: Path, tmp_path: Path) -> None:
    before = everything(project.parent)
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    done = install(project, "--from", str(clone), "--dry-run", TMPDIR=str(temporary))
    assert done.returncode == 0, done.stderr
    assert "New wiki in" in done.stdout
    assert everything(project.parent) == before
    assert not list(temporary.iterdir())


def test_without_a_project_only_the_tool_comes(project: Path, clone: Path) -> None:
    done = install(project.parent, "--from", str(clone), "--yes")
    assert (done.returncode, "llm-wiki init" in done.stdout) == (0, True)
    assert sorted(path.name for path in project.iterdir()) == [".git", "README.md"]


def test_the_latest_release_is_taken(project: Path, clone: Path, tmp_path: Path) -> None:
    released = tmp_path / "released"
    shutil.copytree(clone, released)
    address = f"file://{released}"
    assert "no release yet" in install(project, "--yes", LLM_WIKI_REPO=address).stderr
    for tag in ("v0.9.0", "v0.10.0", "v0.2.0", "v0.11.0-rc1", "other"):
        subprocess.run(["git", "tag", tag], cwd=released, check=True)
        if tag == "v0.10.0":
            (released / "newer").write_text("x")
            subprocess.run(["git", "add", "-A"], cwd=released, check=True)
            subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x", "commit", "-qm", "y"], cwd=released,
                           check=True)
    assert install(project, "--yes", LLM_WIKI_REPO=address).returncode == 0
    tool = project.parent / ".local" / "share" / "llm-wiki"
    tag = subprocess.run(["git", "describe", "--tags"], cwd=tool, capture_output=True, text=True, check=True).stdout
    assert tag == "v0.10.0\n"


@pytest.mark.parametrize(("options", "why"), [
    (["--no"], "there is no option --no"), (["--from"], "--from needs a value"),
    (["--dir", ""], "--dir needs a value"), (["--from", "/nowhere"], "no folder"), (["--from", "."], "cannot clone"),
    ([], "no terminal to ask on"),
])
def test_what_stops_it(project: Path, options: list[str], why: str) -> None:
    before = everything(project)
    done = install(project, *([*options, "--yes"] if options else []))
    assert done.returncode == 1
    assert why in done.stderr
    assert everything(project) == before
    assert not (project.parent / ".local" / "share" / "llm-wiki").exists()


def test_it_says_everything_that_is_missing(
    project: Path, clone: Path, tmp_path: Path, claude: Callable[..., None],
) -> None:
    claude(version="2.1.353 (Claude Code)")
    folder = tmp_path / "old"
    folder.mkdir()
    for name, text in {"git": "echo git version 2.28.9", **dict.fromkeys(
            ["python3", *(f"python3.{number}" for number in range(10, 17))], "exit 1")}.items():
        (folder / name).write_text(f"#!/bin/sh\n{text}\n")
        (folder / name).chmod(0o755)
    done = install(project, "--from", str(clone), "--yes", PATH=f"{folder}:{os.environ['PATH']}")
    assert done.returncode == 1
    for part in ("git 2.29 or newer (2.28.9)", "Python 3.10 or newer", "Claude Code 2.1.354 or newer"):
        assert part in done.stderr
    assert not (project.parent / ".local").exists()


@pytest.mark.parametrize("place", [".local/share/llm-wiki", ".local/bin/llm-wiki"])
def test_files_of_somebody_else_stay(project: Path, clone: Path, place: str) -> None:
    path = project.parent / place
    path.parent.mkdir(parents=True)
    path.write_text("mine")
    done = install(project, "--from", str(clone), "--yes")
    assert (done.returncode, path.read_text()) == (1, "mine")
    assert "move it away first" in done.stderr
    path.unlink()
    assert install(project, "--from", str(clone), "--yes").returncode == 0
    (project.parent / ".local/share/llm-wiki/src/mine.py").write_text("x = 1\n")
    assert "no untouched copy" in install(project, "--from", str(clone), "--yes").stderr


def test_a_download_that_is_cut_off_runs_nothing(project: Path) -> None:
    text = SCRIPT.read_text().rstrip()
    before = everything(project.parent)
    ends = [*range(0, len(text), 211), *range(len(text) - 40, len(text))]
    for end in ends:
        done = subprocess.run(["bash"], input=text[:end], text=True, capture_output=True, cwd=project, check=False,
                              start_new_session=True)
        assert done.stdout == "", text[:end][-60:]
        assert "install.sh:" not in done.stderr
    assert everything(project.parent) == before


@pytest.mark.parametrize(("answer", "code"), [("y", 0), ("n", 1)])
def test_from_a_pipe_it_asks_on_the_terminal(project: Path, clone: Path, answer: str, code: int) -> None:
    pid, terminal = pty.fork()
    if not pid:
        os.chdir(project)
        os.execvp("bash", ["bash", "-c", f"cat '{SCRIPT}' | bash -s -- --from '{clone}'"])  # noqa: S606
    said, answers, limit = b"", {b"for a proposal?": b"n\n", b"Write these files?": f"{answer}\n".encode()}, 60
    start = time.monotonic()
    while time.monotonic() - start < limit:
        if not select.select([terminal], [], [], 1)[0]:
            continue
        try:
            said += os.read(terminal, 65536)
        except OSError:  # the other side is gone
            break
        for question in [question for question in answers if question in said]:
            os.write(terminal, answers.pop(question))
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == code, said.decode()
    assert not answers, "it did not ask"
    assert (project / "llm-wiki").exists() == (answer == "y")


def tool_of(project: Path) -> Path:
    return project.parent / ".local" / "share" / "llm-wiki"


@pytest.mark.parametrize("work", ["commit", "stash", "hidden", "ignored", "excluded"])
def test_work_of_a_person_in_the_tool_stays(project: Path, clone: Path, work: str) -> None:
    assert install(project.parent, "--from", str(clone), "--yes").returncode == 0
    assert install(project.parent, "--from", str(clone), "--yes").returncode == 0, "untouched, so it is replaced"
    tool = tool_of(project)
    (tool / "bin" / "llm-wiki").open("a").write("# mine\n")
    git = ["git", "-c", "user.name=x", "-c", "user.email=x"]
    if work in {"hidden", "ignored", "excluded"}:
        subprocess.run(["git", "checkout", "-q", "."], cwd=tool, check=True)
        if work == "hidden":
            subprocess.run(["git", "config", "status.showUntrackedFiles", "no"], cwd=tool, check=True)
        if work == "excluded":
            (tool / ".git" / "info" / "exclude").write_text("mine\n")
        mine = tool / ("CLAUDE.local.md" if work == "ignored" else "mine")
        mine.write_text("mine")
    else:
        subprocess.run([*git, *({"commit": ["commit", "-qam", "mine"], "stash": ["stash", "-q"]}[work])], cwd=tool,
                       check=True)
    done = install(project.parent, "--from", str(clone), "--yes")
    assert (done.returncode, "no untouched copy" in done.stderr) == (1, True)
    if work in {"hidden", "ignored", "excluded"}:
        assert mine.read_text() == "mine"
    if work == "commit":
        assert "# mine" in (tool / "bin" / "llm-wiki").read_text()


def test_a_version_that_does_not_start_replaces_nothing(project: Path, clone: Path, tmp_path: Path) -> None:
    assert install(project.parent, "--from", str(clone), "--yes").returncode == 0
    broken = tmp_path / "broken"
    shutil.copytree(clone, broken)
    (broken / "bin" / "llm-wiki").unlink()
    commit(broken)
    done = install(project.parent, "--from", str(broken), "--yes")
    assert (done.returncode, "does not start here" in done.stderr) == (1, True)
    assert subprocess.run([tool_of(project) / "bin" / "llm-wiki", "--version"], check=False).returncode == 0
    # Git may be set to give every file the line ends of Windows.
    (project.parent / ".gitconfig").write_text("[core]\n\tautocrlf = true\n")
    for _ in range(2):
        assert install(project.parent, "--from", str(clone), "--yes").returncode == 0


def test_a_change_during_the_download_stays(project: Path, clone: Path, tmp_path: Path) -> None:
    assert install(project.parent, "--from", str(clone), "--yes").returncode == 0
    program = tool_of(project) / "bin" / "llm-wiki"
    git = tmp_path / "bin" / "git"
    git.parent.mkdir(exist_ok=True)
    git.write_text(f'#!/bin/sh\ncase "$1" in clone) echo "# mine" >>"{program}" ;; esac\n'
                   f'exec "{shutil.which("git")}" "$@"\n')
    git.chmod(0o755)
    done = install(project.parent, "--from", str(clone), "--yes", PATH=f"{git.parent}:{os.environ['PATH']}")
    assert (done.returncode, "changed" in done.stderr) == (1, True), done.stderr
    assert program.read_text().endswith("# mine\n")
    assert [path.name for path in tool_of(project).parent.iterdir()] == ["llm-wiki"]


def test_the_old_version_comes_back_after_a_stop(project: Path, clone: Path, tmp_path: Path) -> None:
    assert install(project.parent, "--from", str(clone), "--yes").returncode == 0
    move = tmp_path / "bin" / "mv"
    move.parent.mkdir(exist_ok=True)
    share = tool_of(project).parent
    for name in ("TERM", "KILL"):
        stop = f'case "$*" in *.new/old) kill -{name} $PPID; sleep .2;; esac'
        move.write_text(f'#!/bin/sh\n/bin/mv "$@"\n{stop}\n')
        move.chmod(0o755)
        path = f"{move.parent}:{os.environ['PATH']}"
        with catchable(signal.SIGTERM):
            assert install(project.parent, "--from", str(clone), "--yes", PATH=path).returncode != 0
        assert [path.name for path in share.iterdir()] == ["llm-wiki" if name == "TERM" else "llm-wiki.new"]
    move.unlink()
    assert install(project.parent, "--yes", LLM_WIKI_REPO="file:///nowhere").returncode == 1
    assert [path.name for path in share.iterdir()] == ["llm-wiki"], "the old one is back, although nothing new came"
    assert install(project.parent, "--from", str(clone), "--yes", HOME=f"{project.parent}/").returncode == 0
    assert [path.name for path in share.iterdir()] == ["llm-wiki"]


def test_only_one_installation_at_a_time(project: Path, clone: Path) -> None:
    place = tool_of(project).with_name("llm-wiki.new")
    place.mkdir(parents=True)
    (place / "pid").write_text(str(os.getpid()))
    done = install(project.parent, "--from", str(clone), "--yes")
    assert (done.returncode, "another installation is running" in done.stderr) == (1, True)
    assert place.is_dir()


def test_other_shells_and_other_places(project: Path, clone: Path) -> None:
    sh_is_bash = subprocess.run(["sh", "-c", 'test -n "${BASH_VERSION:-}"'], check=False).returncode == 0
    done = subprocess.run(["sh", SCRIPT, "--from", str(clone), "--dry-run"],
                          cwd=project, capture_output=True, text=True, check=False)
    assert done.returncode == (0 if sh_is_bash else 1)
    if not sh_is_bash:
        assert "run it with bash" in done.stderr
    (project / "tool").symlink_to(clone)
    done = install(project, "--from", "tool", "--dry-run", CDPATH=".")
    assert done.returncode == 0, done.stderr
