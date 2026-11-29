"""Checks the .dockerignore allowlist keeps local secrets and data out of the build context.

Emulates Docker's (moby patternmatcher) semantics rather than gitignore's: patterns are anchored
at the context root, `**` spans directories, `*`/`?` never cross `/`, a pattern also excludes
everything under a matching directory, patterns apply in order, the last match wins and `!`
re-includes.
"""
import re
from pathlib import Path

import pytest

DOCKERIGNORE = Path(__file__).resolve().parents[2] / ".dockerignore"


def _to_regex(pattern):
    out, i = "^", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + "$")


class DockerIgnore:
    def __init__(self, text):
        self.rules = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            negate = line.startswith("!")
            pat = line[1:].strip() if negate else line
            self.rules.append((negate, _to_regex(pat.strip("/"))))

    def match_file(self, path):
        """True when `path` is excluded from the build context."""
        parts = path.split("/")
        candidates = ["/".join(parts[: n + 1]) for n in range(len(parts))]
        excluded = False
        for negate, rx in self.rules:
            if any(rx.match(c) for c in candidates):
                excluded = not negate
        return excluded


@pytest.fixture(scope="module")
def spec():
    return DockerIgnore(DOCKERIGNORE.read_text())


@pytest.mark.parametrize(
    "path",
    [
        "screener/.token_cache.json",
        "screener/screener.db",
        "screener/secrets_local.py",
        "screener/screener.log",
        "screener/nav_cache/x.json",
        "screener/desktop/app.py",
        "screener/tools/probe_kite.py",
        "data/08_aum_ter.csv",
        "screener.db",
        ".env",
        "tests/web/test_api.py",
        "web/__pycache__/app.cpython-312.pyc",
    ],
)
def test_excluded(spec, path):
    assert spec.match_file(path), f"{path} would be sent to the build context"


@pytest.mark.parametrize(
    "path",
    [
        "web/app.py",
        "web/static/index.html",
        "screener/__init__.py",
        "screener/core/universe.json",
        "data/ETF_Index_Shortlist.xlsx",
        "requirements-web.txt",
        "constraints-web.txt",
    ],
)
def test_included(spec, path):
    assert not spec.match_file(path), f"{path} is missing from the build context"
