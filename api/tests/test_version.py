# SPDX-License-Identifier: AGPL-3.0-only
"""La versión se declara a mano en varios sitios: deben coincidir.

_VERSION en api/main.py es la fuente canónica. Antes, el CHANGELOG llamaba
"v0.3.0" a la versión que el tag, CITATION.cff y la landing llamaban 0.2.0.
"""
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _read(rel):
    path = ROOT / rel
    if not path.exists():
        # La imagen Docker solo copia vralc/, api/ y vigil/ (ver Dockerfile):
        # ahí no hay CITATION.cff ni CHANGELOG.md. El job 'test' de CI, sobre
        # el checkout completo, es el que hace esta comprobación.
        pytest.skip("{} no está en este árbol".format(rel))
    return path.read_text(encoding="utf-8")


VERSION = re.search(r'^_VERSION\s*=\s*"([^"]+)"', _read("api/main.py"), re.M).group(1)
MAJOR_MINOR = ".".join(VERSION.split(".")[:2])


def test_version_is_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSION), VERSION


def test_citation_matches():
    m = re.search(r"^version:\s*([^\s#]+)", _read("CITATION.cff"), re.M)
    assert m and m.group(1).strip("\"'") == VERSION


def test_pyproject_matches():
    m = re.search(r'^version\s*=\s*"([^"]+)"', _read("pyproject.toml"), re.M)
    assert m and m.group(1) == VERSION


def test_landing_matches():
    html = _read("api/static/index.html")
    shown = re.findall(r"\bv(\d+\.\d+) alpha\b", html)
    shown += re.findall(r"VRAL Compiler v(\d+\.\d+)", html)
    assert len(shown) >= 3, "badge, pie y comentario del IR: alguno dejó de existir"
    assert set(shown) == {MAJOR_MINOR}, shown


def test_changelog_latest_release_matches():
    headings = re.findall(r"^## (\S+)", _read("CHANGELOG.md"), re.M)
    releases = [h for h in headings if h.lower() != "unreleased"]
    assert releases and releases[0] == "v" + VERSION, headings[:3]
    assert len(releases) == len(set(releases)), "versión repetida en el CHANGELOG"
