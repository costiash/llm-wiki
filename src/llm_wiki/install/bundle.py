"""Packing the tool into the one file that lives in a vault."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
_MAIN = b"import sys\n\nfrom llm_wiki.cli import main\n\nsys.exit(main())\n"


def build() -> bytes:
    """Return a Python zipapp. The same source gives the same bytes on every machine, so nothing in it is packed
    (compression differs between machines) and every file has the same date.
    """
    files = {"__main__.py": _MAIN}
    for path in PACKAGE.rglob("*"):
        if path.is_file() and (path.suffix == ".py" or path.name in {"LICENSE", "README.md"}):
            files[f"{PACKAGE.name}/{path.relative_to(PACKAGE).as_posix()}"] = path.read_bytes()
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_STORED) as archive:
        for name in sorted(files):
            entry = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, files[name])
    return packed.getvalue()
