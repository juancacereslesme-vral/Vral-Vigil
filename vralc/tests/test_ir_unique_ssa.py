# SPDX-License-Identifier: AGPL-3.0-only
"""Cada registro SSA del IR emitido se define una sola vez, para todo intrínseco y n.

Regresión: kurtosis emitía %kt_d2{i} y %kt_d{i}; con i=0 y i=20 ambos daban
%kt_d20 y clang rechazaba el IR para payloads de n >= 21.
"""
import os, re, shutil, subprocess, sys, tempfile
from collections import Counter

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

# En proceso (no vía compiler.py, que importa `resource` y solo corre en Unix).
from parser   import parse_source_multi   # noqa: E402
from verifier import verify               # noqa: E402
from codegen  import generate             # noqa: E402

# Un dominio por intrínseco vectorial, con payload Float32[n].
_EXPRS = {
    "kurtosis":    "kurtosis(c.payload)",
    "rms":         "rms(c.payload)",
    "norm":        "norm(c.payload)",
    "dot":         "dot(c.payload, model.mean)",
    "distancia":   "distancia(c.payload, model.mean)",
    "mahalanobis": "mahalanobis(c.payload, model.mean, model.inv_cov)",
}
_SIZES = [1, 2, 9, 10, 11, 19, 20, 21, 32, 41, 64]


def _spec(expr: str, n: int) -> str:
    return """\
domain SsaCheck
    verdicts NORMAL ALERT
    payload Float32[{n}]
    model M
        mean    Float32[{n}]
        inv_cov Float32[{n},{n}]
        h       Float32
    end
    transition c
        {expr} > model.h -> ALERT
        else -> NORMAL
    end
    coherence prev next
        true
    end
end
""".format(n=n, expr=expr)


def _emit_ir(spec: str) -> str:
    (program,) = parse_source_multi(spec, "spec.vral")
    verify(program)
    return generate(program, emit_lib=True)


def _duplicate_defs(ir: str) -> list:
    """Registros definidos más de una vez dentro de una misma función."""
    dups = []
    for body in re.findall(r"^define [^\n]*\{\n(.*?)^\}", ir, re.M | re.S):
        defs = Counter(re.findall(r"^\s*(%[\w.]+)\s*=", body, re.M))
        dups += [name for name, c in defs.items() if c > 1]
    return dups


@pytest.mark.parametrize("fn", sorted(_EXPRS))
def test_unique_ssa_names(fn):
    for n in _SIZES:
        ir = _emit_ir(_spec(_EXPRS[fn], n))
        assert "@" + fn in ir, "el IR no contiene @{}".format(fn)
        dups = _duplicate_defs(ir)
        assert not dups, "{}(n={}): registros SSA duplicados {}".format(fn, n, dups[:5])


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("clang") is None, reason="requiere clang")
def test_kurtosis_n64_compiles_with_clang():
    ir = _emit_ir(_spec(_EXPRS["kurtosis"], 64))
    with tempfile.TemporaryDirectory() as tmp:
        ll = os.path.join(tmp, "k.ll")
        with open(ll, "w") as f:
            f.write(ir)
        r = subprocess.run(["clang", "-c", "-O2", ll, "-o", os.path.join(tmp, "k.o")],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
