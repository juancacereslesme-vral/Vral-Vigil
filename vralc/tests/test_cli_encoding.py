# SPDX-License-Identifier: AGPL-3.0-only
"""El CLI no se cae en consolas que no son UTF-8 (Windows: cp1252).

Regresión: en el runner de Windows, 'vralc: header  → x.h' fallaba con
UnicodeEncodeError porque '→' no existe en cp1252.
"""
import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import compiler   # noqa: E402
import calibrate  # noqa: E402


def _cp1252_stream():
    buf = io.BytesIO()
    return buf, io.TextIOWrapper(buf, encoding="cp1252", errors="strict")


def test_compiler_cli_replaces_unencodable(monkeypatch):
    buf, stream = _cp1252_stream()
    monkeypatch.setattr(sys, "stdout", stream)
    compiler._safe_stdio()
    print("vralc: header  → x.h")
    stream.flush()
    assert b"vralc: header  ? x.h" in buf.getvalue()


def test_calibrate_cli_replaces_unencodable(monkeypatch):
    buf, stream = _cp1252_stream()
    monkeypatch.setattr(sys, "stderr", stream)
    calibrate._safe_stdio()
    print("σ ≈ 0.5 → ok", file=sys.stderr)
    stream.flush()
    assert buf.getvalue().rstrip().endswith(b"? ok")
