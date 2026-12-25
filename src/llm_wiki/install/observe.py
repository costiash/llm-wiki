"""Looking at a project before it gets a wiki: what it is about, and what in it could be a source.

Reads only, starts nothing but `git ls-files`, and sends nothing anywhere. What looks like a secret is left out,
because `align` may show the result to Claude, and it is kept in the wiki's folder.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from llm_wiki.log import one_line

_MAX_FILES = 20_000
_MAX_READ = 64_000  # bytes of one file
_MAX_README, _MAX_NOTES, _MAX_DOCS, _MAX_HEADINGS, _MAX_CANDIDATES = 4000, 2000, 40, 12, 40
_GIT_SECONDS = 20
_LANGUAGES = {
    ".py": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".ts": "TypeScript",
    ".tsx": "TypeScript", ".java": "Java", ".kt": "Kotlin", ".go": "Go", ".rs": "Rust", ".rb": "Ruby", ".php": "PHP",
    ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".hpp": "C++", ".cs": "C#", ".swift": "Swift", ".r": "R",
    ".jl": "Julia", ".scala": "Scala", ".sql": "SQL", ".sh": "Shell", ".lua": "Lua", ".ipynb": "Jupyter notebooks",
    ".tex": "LaTeX", ".md": "Markdown", ".html": "HTML", ".css": "CSS",
}
_NOT_WALKED = {"node_modules", "venv", "env", "vendor", "third_party", "site-packages", "__pycache__", "build", "dist",
               "target"}
_SOURCES_IN = re.compile(r"papers?|references?|literature|sources|research|reading|articles|bibliography")
_NO_SOURCE = re.compile(r"(readme|changelog|changes|license|licence|contributing|claude|agents|code_of_conduct|"
                        r"security|todo|index|notice)\b.*", re.IGNORECASE)
_INSTRUCTIONS = ("CLAUDE.md", "AGENTS.md")
_MANIFESTS = ("package.json", "pyproject.toml", "Cargo.toml", "composer.json", "go.mod")
_SECRET_FILE = re.compile(
    r"\.env|.*\.env$|.*\.(pem|key|p12|pfx|jks|keystore|kdbx|asc|gpg|ovpn|tfstate|tfvars)$|id_(rsa|dsa|ecdsa|ed25519)|"
    r"\.?(netrc|npmrc|pypirc|htpasswd|pgpass)|"
    r".*(secret(?![aeio])|credential|password|passwd|private[-_]?key|api[-_]?key|token(?!i[sz]))",
    re.IGNORECASE)
# What stands before a secret, such as DB_BARE= or "Password:", and how some of them begin. Any line can come, so
# nothing here may look at the same letters again and again.
# "First pass: collect the pages" is no label.
_BARE = r"(?:^\W{0,10}|(?<=[_.\"'{-])|(?<=, ))pass"
_WORD = (rf"(?:pass(?:word|wd|phrase|code)|{_BARE}|pwd|\bpw\b|secret|token|credential|authorization|(?:api|access|"
         r"private|secret|auth|account|client|encryption|signing)[-_ .]?(?:key|id))")
_BEHIND = r"[\"'`*_\]) ]{0,6}[:=]{1,2}>?[ \t\"'`*_]{0,8}"
# `tokenizers: ...` is no label, but tokenValue, token_2 and tokens are.
_LABEL = re.compile(
    rf"{_WORD}s?(?:(?-i:[A-Z])\w{{0,20}}|[\d_.-][\w.-]{{0,30}})?{_BEHIND}[^\s\"'`*]|pass\w{{0,12}}[ \t]{{0,3}}=|"
    rf"\s--?{_WORD}[ \t=]{{1,3}}\S|\bmysql\w{{0,10}}\s(?:.{{0,200}}\s)?-p\S", re.IGNORECASE)
# Its secret is on the next line.
_LABEL_ALONE = re.compile(
    rf"[\s#>*_`-]{{0,10}}(?:\w{{1,20}}[ _-]){{0,2}}{_WORD}s?(?:{_BEHIND}|[\s*_`#]{{0,5}})", re.IGNORECASE)
# The rows below this one hold secrets.
_COLUMN = re.compile(
    rf"(?:^|\|)[ \t`*]{{0,5}}(?:\w{{1,20}}[ _-]){{0,2}}{_WORD}s?[ \t`*]{{0,5}}(?:\||$)", re.IGNORECASE)
_AMOUNT = re.compile(r"\btokens\b\W{1,6}[\d.,]+ ?[km]?\b", re.IGNORECASE)  # `Max tokens: 4096`
_SECRET = re.compile(
    r"-----BEGIN|\b(?:AKIA|ASIA)[A-Z0-9]{12}|\b(?:gh[pousr]|hf|npm|pypi)[-_]\w{16}|\bgithub_pat_|\bglpat-|"
    r"\bxox[abeoprs]-|\b(?:sk|pk|rk|whsec)[-_][\w-]{16}|\bAIza|\bya29\.|\bGOCSPX-|\bSG\.[\w-]{16}|\beyJ[\w-]{10}|"
    r"hooks\.slack\.com/services/|/api/webhooks/|"
    r"\b(?:bearer|basic)\s+(?=[^\s\d=]{0,200}[\d=])[\w+/=.~-]{8}|"
    r"://[^/\s@]{0,200}:[^/\s@]{1,200}@|\s(?:-u|--user)[ =]?\S{1,200}:\S", re.IGNORECASE)
_LONG_WORD = re.compile(r"[A-Za-z0-9_+=]{32,}")
_MAX_LINE = 1000
_HEADING = re.compile(r"#{1,3}[ \t]+(?=\S)")
_README = {"", ".md", ".markdown", ".rst", ".txt"}


def look(project: Path, *, without: str) -> dict[str, Any]:
    """Return what can be seen of a project. `without` is the folder where the wiki goes."""
    files = [path for path in _files(project) if path.parts[0] != without and not _is_secret(path)]
    names = {str(path) for path in files}
    readme = next((path for path in files if len(path.parts) == 1 and path.stem.lower() == "readme"
                   and path.suffix.lower() in _README), None)
    docs = [path for path in files if path.suffix.lower() in {".md", ".rst"} and path != readme
            and path.name not in _INSTRUCTIONS]
    languages = Counter(_LANGUAGES[path.suffix.lower()] for path in files if path.suffix.lower() in _LANGUAGES)
    return {
        "name": project.name,
        "files": len(files),
        "languages": dict(languages.most_common(8)),
        "described_as": [about for name in _MANIFESTS if name in names if (about := _manifest(project, name))],
        "readme": _text(project / readme)[:_MAX_README] if readme else "",
        "instructions": {name: _text(project / name)[:_MAX_NOTES] for name in _INSTRUCTIONS if name in names},
        "topics": {str(path): headings for path in _by_depth(docs)[:_MAX_DOCS]
                   if (headings := _headings(project / path))},
        "candidate_sources": [str(path) for path in _by_depth(files) if _may_be_source(path)][:_MAX_CANDIDATES],
        "claude": _claude(project),
        "obsidian_vaults": _obsidian(project, files),
    }


def summary(profile: dict[str, Any]) -> list[str]:
    """Say in a few lines what was seen."""
    languages = ", ".join(profile["languages"]) or "none that is known"
    lines = [f"  {profile['files']} files; languages: {languages}"]
    if vaults := profile["obsidian_vaults"]:
        lines.append(f"  Obsidian vaults, which stay as they are: {', '.join(vaults)}")
    if skills := profile["claude"]["skills"]:
        lines.append(f"  skills for Claude, which stay as they are: {', '.join(skills)}")
    if found := profile["candidate_sources"]:
        lines.append(f"  could be sources ({len(found)}), and none is added by itself:")
        lines += [f"    {path}" for path in found[:10]]
        if len(found) > 10:
            lines.append(f"    and {len(found) - 10} more")
    return lines


def _files(project: Path) -> Iterator[PurePosixPath]:
    """Yield the files git knows or would take, or what a walk finds. No hidden ones, and no links."""
    # Only a repository of its own: some people keep their home folder in git, with rules that leave everything out.
    names = _from_git(project) if (project / ".git").exists() else _from_walk(project)
    count = 0
    for name in names:
        path = PurePosixPath(name)
        if any(part.startswith(".") or part in _NOT_WALKED for part in path.parts):
            continue
        if not name.isprintable() or not _is_file(project / path):
            continue
        yield path
        count += 1
        if count == _MAX_FILES:
            return


def _is_file(path: Path) -> bool:
    try:
        return not path.is_symlink() and path.is_file()
    except OSError:  # in a folder that may not be opened
        return False


def _from_git(project: Path) -> list[str]:
    """Ask git. If it does not answer, nobody knows what the person keeps out of git, so nothing is looked at."""
    # A repository can name programs to ask for changed files and to fetch missing parts. This starts none.
    command = ["git", "-c", "core.fsmonitor=false", "-c", "protocol.allow=never", "ls-files", "-z", "--cached",
               "--others", "--exclude-standard"]
    environment = {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"}
    try:
        done = subprocess.run(command, cwd=project, capture_output=True, timeout=_GIT_SECONDS, check=False,
                              env=environment)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if done.returncode:
        return []
    return sorted({os.fsdecode(name).encode("utf-8", "replace").decode() for name in done.stdout.split(b"\0") if name})


def _from_walk(project: Path) -> Iterator[str]:
    looked = 0
    for folder, folders, names in os.walk(project):
        folders[:] = sorted(name for name in folders if not name.startswith(".") and name not in _NOT_WALKED)
        for name in sorted(names):
            looked += 1
            if looked > _MAX_FILES * 5:
                return
            yield Path(folder, name).relative_to(project).as_posix().encode("utf-8", "replace").decode()


def _by_depth(paths: list[PurePosixPath]) -> list[PurePosixPath]:
    return sorted(paths, key=lambda path: (len(path.parts), str(path)))


def _is_secret(path: PurePosixPath) -> bool:
    return any(_SECRET_FILE.match(part) for part in path.parts)


def _text(path: Path) -> str:
    """Return the beginning of a file, without lines that look like a secret."""
    lines, in_key, is_next, in_block, in_table = [], False, False, False, False
    for whole in _raw(path).splitlines():
        line = one_line(whole[:_MAX_LINE])
        is_fence = line.startswith(("```", "~~~"))
        if in_block:  # with a secret in it
            in_block = not is_fence
            continue
        if is_next and is_fence:
            in_block, is_next = True, False
            continue
        in_table = "|" in line and (in_table or _COLUMN.search(line) is not None)
        if in_table:
            continue
        in_key = in_key or "-----BEGIN" in line
        if not in_key and not _looks_secret(line) and not (is_next and line):
            lines.append(line)
        is_next = _LABEL_ALONE.fullmatch(line) is not None or (is_next and not line)
        in_key = in_key and "-----END" not in line
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _raw(path: Path) -> str:
    """Return the beginning of a text file as it is, or nothing if it is no text."""
    try:
        with path.open("rb") as file:
            data = file.read(_MAX_READ)
    except OSError:
        return ""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    return "" if b"\0" in data else data.decode("utf-8-sig", "replace")


def _looks_secret(line: str) -> bool:
    line = _AMOUNT.sub("", line)
    if _LABEL.search(line) or _SECRET.search(line):
        return True
    return any(re.search(r"\d", word) and re.search(r"[A-Za-z]", word) for word in _LONG_WORD.findall(line))


def _headings(path: Path) -> list[str]:
    lines = [line[match.end():].rstrip("# ")[:100] for line in _text(path).splitlines()
             if (match := _HEADING.match(line))]
    return [line for line in lines if line][:_MAX_HEADINGS]


def _manifest(project: Path, name: str) -> dict[str, str]:
    """Return name and description as a package file gives them."""
    text = _raw(project / name)
    if name == "go.mod":
        match = re.search(r"^module\s+(\S+)", text, re.MULTILINE)
        values = [("name", match[1])] if match else []
        return _described(name, values)
    if name.endswith(".json"):
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            return {}
        values = [(key, data.get(key)) for key in ("name", "description")] if isinstance(data, dict) else []
    else:  # Python has no reader for TOML before 3.11, and these two are simple lines
        values = [(match[1], match[2]) for line in text.splitlines() if (match := re.match(
            r"(name|description)[ \t]*=[ \t]*[\"']([^\"']*)[\"']", line[:_MAX_LINE]))]
    return _described(name, values)


def _described(name: str, values: Sequence[tuple[str, object]]) -> dict[str, str]:
    about = {key: one_line(value)[:300] for key, value in reversed(values)
             if isinstance(value, str) and value and not _looks_secret(value[:_MAX_LINE])}
    return {"file": name, **about} if about else {}


def _may_be_source(path: PurePosixPath) -> bool:
    if _NO_SOURCE.fullmatch(path.name) and path.suffix.lower() != ".pdf":
        return False
    return path.suffix.lower() == ".pdf" or (path.suffix.lower() in {".md", ".txt", ".html", ".htm"} and any(
        _SOURCES_IN.fullmatch(part.lower()) for part in path.parts[:-1]))


def _claude(project: Path) -> dict[str, Any]:
    folder = project / ".claude"
    skills = (path.parent.name for path in folder.glob("skills/*/SKILL.md"))
    rules = (path.name for path in folder.glob("rules/*.md"))
    return {"settings": _is_file(folder / "settings.json"),
            "skills": sorted(name for name in skills if name.isprintable()),
            "rules": sorted(name for name in rules if name.isprintable())}


def _obsidian(project: Path, files: list[PurePosixPath]) -> list[str]:
    folders = {folder for path in files for folder in path.parents}
    return sorted(str(folder) for folder in folders if (project / folder / ".obsidian").is_dir())
