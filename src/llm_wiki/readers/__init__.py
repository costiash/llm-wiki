"""Reading sources. Every reader turns the bytes of one source into the same thing: a Document."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from llm_wiki.errors import RefusedError, WikiError

PDF = "pdf"
WEB = "web"
TEXT = "text"
MAX_TITLE = 300
KINDS = {
    ".pdf": PDF,
    ".html": WEB, ".htm": WEB, ".xhtml": WEB,
    ".md": TEXT, ".markdown": TEXT, ".txt": TEXT, ".text": TEXT,
}


@dataclass(frozen=True)
class Document:
    title: str
    # A proposal for the <key> in source-<key>-<shortname>. Empty for papers: that is author and year, which
    # nobody can take from a PDF by rule.
    key_hint: str
    text: str
    page_count: int | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Origin:
    """What is known about a source besides its bytes."""

    name: str  # the file name it came with
    url: str | None = None
    charset: str | None = None  # from the server, which knows better than the page
    year: int | None = None  # when it was fetched


class UnreadableError(RefusedError):
    """This source has no text a reader can get at."""


class MissingToolError(WikiError):
    """A program the reader needs is not installed."""


@dataclass(frozen=True)
class Tool:
    command: str
    install: str
    needed_for: str
    major: int
    minimum: tuple[int, ...] = ()


TOOLS = (
    Tool("lit", "npm install -g @llamaindex/liteparse@2   (or: uv tool install 'liteparse>=2.26,<3')",
         "PDF files (npm needs Node 18 or newer)", 2, (2, 26)),
    Tool("trafilatura", "uv tool install 'trafilatura>=2,<3'   (or: pipx install 'trafilatura>=2,<3')",
         "web pages", 2),
)


def tool_problem(tool: Tool) -> str | None:
    """Return what is wrong with a program, or None if it works."""
    if shutil.which(tool.command) is None:
        return "not installed"
    try:
        result = subprocess.run([tool.command, "--version"], capture_output=True, text=True, errors="replace",
                                timeout=60, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"does not start: {error}"
    version = re.search(r"\d+(?:\.\d+)+", result.stdout)
    if result.returncode or version is None:
        return f"does not start: {last_line(result.stderr)}"
    found = tuple(int(part) for part in version[0].split("."))
    if found[0] != tool.major or (tool.minimum and found < tool.minimum):
        need = f"{'.'.join(map(str, tool.minimum))} or newer ({tool.major}.x)" if tool.minimum else f"{tool.major}.x"
        return f"is version {version[0]}, and llm-wiki needs {need}"
    return None


def last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:300] if lines else "it gave no reason"


def run_tool(command: Sequence[str], seconds: int, data: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run a reader's program in an empty folder of its own, so nothing lying around can change what it does."""
    tool = next(tool for tool in TOOLS if tool.command == command[0])
    program = shutil.which(tool.command)
    if program is None:
        raise MissingToolError(f"{tool.command} is not installed, and it is needed for {tool.needed_for}. "
                               f"Install it with: {tool.install}")
    with tempfile.TemporaryDirectory(prefix="llm-wiki-") as folder:
        try:
            return subprocess.run([program, *command[1:]], input=data or b"", capture_output=True, timeout=seconds,
                                  check=False, cwd=folder)
        except subprocess.TimeoutExpired:
            raise UnreadableError(f"{tool.command} was not done after {seconds} seconds") from None


def kind_of(name: str) -> str:
    kind = KINDS.get(Path(name).suffix.lower())
    if kind is None:
        raise UnreadableError(f"cannot read {name!r}; sources are PDF, HTML, Markdown or text files "
                              f"({' '.join(KINDS)})")
    return kind


def read(kind: str, data: bytes, origin: Origin) -> Document:
    from llm_wiki.readers import pdf, text, web  # noqa: PLC0415 - they import this module

    reader = {PDF: pdf.read, WEB: web.read, TEXT: text.read}[kind]
    document = reader(data, origin)
    if len(document.title) > MAX_TITLE:
        return replace(document, title=f"{document.title[:MAX_TITLE - 1]}…")
    return document


def key(text: str) -> str:
    """Return the letters and digits of a name in the form a slug allows; other scripts leave nothing."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", plain)


def title_from_name(name: str) -> str:
    return re.sub(r"[\s_-]+", " ", Path(name).stem).strip() or name


def tidy(text: str) -> str:
    """Drop spaces at line ends and long runs of empty lines."""
    lines = "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    return re.sub(r"\n{4,}", "\n\n\n", lines).strip("\n")
