"""What a Python program changes, read off its text."""

import subprocess
import sys
from pathlib import Path

import pytest

from llm_wiki import code
from llm_wiki.shell import UNKNOWN


@pytest.mark.parametrize(("text", "writes"), [
    ("open('a', 'w')", {"a"}), ("open('a')", set()), ("open(b'a', 'ab')", {"a"}), ("open(file='a', mode='r+')", {"a"}),
    ("open('a', input())", {"a"}), ("p = 'ra' + 'w'\nopen(p + '/\\x61', 'x')", {"raw/a"}),
    ("import sys\nopen(sys.argv[1], 'w')", {"one"}),
    ("import sys\nfor a in sys.argv[1:]: open(a, 'w')", {"one", "two"}),
    ("from pathlib import Path\nPath('a', 'b').write_text('x')", {"a/b"}),
    ("from pathlib import Path\nfor p in Path('a').glob('*'): p.unlink()", {f"a/{UNKNOWN}"}),
    ("from pathlib import Path as P\n(P('a') / 'b').with_suffix('.c').touch()", {f"a/{UNKNOWN}"}),
    ("import os as o\no.replace('a', 'b')", {"a", "b"}), ("'a-b'.replace('-', '+')", set()),
    ("from shutil import copy as c\nc('a', 'b')", {"b"}), ("import shutil\nshutil.move('a', 'b')", {"a", "b"}),
    ("def f(p, m): open(p, m)\nf('a', 'r')\nf('b', 'w')", {"a", "b"}),
    ("import json\njson.dump({}, open('a', 'w'))", {"a"}), ("x = [1]\nx.remove(1)\nx.copy()", set()),
    ("a = []\na.append('b')\nfor c in a: open(c, 'w')", {"b"}),
    ("a = ['x']\na[0] = 'b'\nfor c in a: open(c, 'w')", {"x", "b"}),
    ("a = ['x']\na.extend(['b'])\nfor c in a: open(c, 'w')", {"x", "b"}),
    ("a = ['x']\nb = a\nb.append('y')\nfor c in a: open(c, 'w')", {"x", UNKNOWN}),
    ("def add(a): a.append('y')\nb = ['x']\nadd(b)\nfor c in b: open(c, 'w')", {"x", UNKNOWN}),
    ("import glob\nfor p in ['x', 'z'] + glob.glob('b/*.md'): open(p, 'w')",
     {"x", "z", f"b/{UNKNOWN}.md", f"xb/{UNKNOWN}.md", f"zb/{UNKNOWN}.md"}),
    ("from itertools import chain\nfor p in chain(['x'], ['b']): open(p, 'w')", {"x", "b"}),
    ("from pathlib import Path\ndef resolve(s): return Path('b') / s\nresolve('a').write_text('x')", {UNKNOWN}),
    ("from pathlib import Path\nclass F:\n    def __init__(self, p): p.write_text('x')\nF(Path('b'))", {"b"}),
    ("open(' b '.strip(), 'w')", {"b"}), ("import os\nopen(os.path.join(*['a', 'b']), 'w')", {UNKNOWN}),
    ("import glob\nfor p in glob.glob('*.md'): open(p, 'w')", {f"./{UNKNOWN}.md"}),
    ("p = 'c' + '/x'\nopen(p, 'w')", {"c/x"}),
    ("import sys\nsys.stdout.write('x')", set()), ("with open('a') as f: print(f.read())", set()),
])
def test_what_a_program_writes(text: str, writes: set[str]) -> None:
    found = code.python(text, ["one", "two"])
    assert found
    assert set(found.writes) == writes


def test_folders_and_links() -> None:
    found = code.python("import shutil, tarfile, os, tempfile\nshutil.rmtree('a')\nshutil.copytree('x', 'b')\n"
                        "tarfile.open('t').extractall('c')\nos.symlink('d', 'e')\ntempfile.mkstemp(dir='f')")
    assert found
    assert found.sweeps == ["a"]
    assert set(found.fills) == {"b", "c", "f"}
    assert found.links == [("d", "e")]


@pytest.mark.parametrize("text", [
    "import os\nos.system('rm a')", "import subprocess\nsubprocess.run(['rm', 'a'])", "exec('x')", "eval('x')",
    "from os import *\nremove('a')", "import unheard_of",
    "f = open\nf('a', 'w')", "import os\ngetattr(os, 'remove')('a')",
    "__builtins__.open('a', 'w')", "open('a', **{'mode': 'w'})", "x.y.z.go()", "print(", "import runpy",
    "import urllib.request", "import logging\nlogging.basicConfig(filename='a')", "import os\nx = os.remove\nx('a')",
    "class A(metaclass=B): pass", "import os\ndef f(p): os.remove(p)\nf(**{'p': 'a'})",
    "class S(str): pass\nopen(S('x'), 'w')", "import os\nf = lambda p: os.remove(p)\np = 'x'\nf('a')",
    "from pathlib import Path\nPath.write_text(Path('a'), 'x')",
    "import pathlib\npathlib.Path.unlink(pathlib.Path('a'))",
    "import os\nos.chdir('a')\nopen('b', 'w')",
])
def test_programs_that_are_not_understood(text: str) -> None:
    assert code.python(text) is None


def test_other_languages() -> None:
    assert code.only_reads("perl", "print if /x/")
    assert code.only_reads("node", "console.log(require('fs').readFileSync('a', 'utf8'))")
    for language, text in (("perl", "unlink $_"), ("node", "fs.symlinkSync('a', 'b')"),
                           ("ruby", "File.write('a', 'x')"),
                           ("perl", "`rm a`"), ("perl", "#!/usr/bin/perl -pi\ns/a/b/"), ("unheard-of", "print"),
                           ("perl", f"print {UNKNOWN}")):
        assert not code.only_reads(language, text), text
    assert not code.places_unknown("fs.writeFileSync('/tmp/x', data)")
    assert not code.places_unknown("const p = '/tmp/x';\nfs.writeFileSync(p, data)")
    for text in ("fs.writeFileSync(name, data)", "fs.cpSync('/tmp/new', '.', {recursive: true})", "unlink $name"):
        assert code.places_unknown(text), text


def test_it_agrees_with_python(tmp_path: Path) -> None:
    """A program that is understood changes what this module says, and nothing else."""
    text = ("import os, sys\nfrom pathlib import Path\nroot = Path(sys.argv[1])\nnames = ['a', 'b']\n"
            "for name in names:\n    (root / f'{name}.txt').write_text(name)\n"
            "os.rename(root / 'a.txt', root / 'c.txt')\n")
    found = code.python(text, [str(tmp_path)])
    subprocess.run([sys.executable, "-c", text, str(tmp_path)], check=True)
    assert found
    assert {str(path) for path in tmp_path.iterdir()} == {str(tmp_path / "b.txt"), str(tmp_path / "c.txt")}
    assert set(found.writes) == {str(tmp_path / f"{name}.txt") for name in "abc"}


@pytest.mark.parametrize(("text", "wanted"), [
    ("x = ['a']\nfor i, one in enumerate(x):\n    x[i] = one.replace('a', 'b')\nfor one in x:\n    open(one, 'w')",
     {"a", "b"}),
    ("x = {}\nfor name in ['a']:\n    x[name] = 'b'\nfor one in x.values():\n    open(one, 'w')", {"b"}),
    ("import os\nopen(os.environ['X'], 'w')", {"given"}),
    ("import os\nos.environ['X'] = 'a'\nopen(os.environ['X'], 'w')", {"given", "a"}),
    ("import os\nos.environ.update(y)\nopen(os.getenv('X'), 'w')", {"given", UNKNOWN}),
    ("from pathlib import Path\nopen(Path('/a/b/c').parents[1] / 'd', 'w')", {"/a/b/c/../../d"}),
    ("import os\nopen(os.path.join('a', os.pardir, 'b'), 'w')", {"a/../b"}),
    ("from pathlib import Path\nopen(Path('a') / Path.cwd() / 'b', 'w')", {"~+/b"}),
])
def test_what_is_written(text: str, wanted: set[str]) -> None:
    found = code.python(text, (), {"X": frozenset({"given"})})
    assert found
    assert set(found.writes) - {UNKNOWN} == wanted - {UNKNOWN}
    assert UNKNOWN in found.writes or UNKNOWN not in wanted


def test_the_folders_of_modules() -> None:
    text = ("import os, sys\nfrom pathlib import Path\nROOT = Path(__file__).resolve().parents[1]\n"
            "if str(ROOT / 'lib') not in sys.path:\n    sys.path.insert(0, str(ROOT / 'lib'))\n"
            "sys.path.append(os.path.join(os.path.dirname(__file__), os.pardir))\n")
    assert set(code.folders(text, "/a/b/c.py")) == {"/a/b/c.py/../../lib", "/a/b/c.py/../.."}
