# SPDX-License-Identifier: AGPL-3.0-only
"""El .o/.so generado solo exporta la ABI del header.

Regresión: con un solo dominio, codegen daba linkage externo a las funciones
auxiliares ('transition', 'coherence', 'mahalanobis', 'dot', 'norm',
'distancia', 'rms', 'kurtosis'); solo eran internas en multi-dominio. Un
firmware que ya definía, p. ej., 'norm' o 'transition', o que enlazaba dos
dominios compilados por separado, fallaba con símbolos duplicados.

Los tests de IR son texto puro (sin clang). Los @integration compilan y
enlazan con clang.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from parser import parse_source, parse_source_multi  # noqa: E402
from verifier import verify                          # noqa: E402
from codegen import generate                         # noqa: E402

CWRU  = os.path.join(ROOT, "vigil", "motor_health_cwru.vral")
MOTOR = os.path.join(ROOT, "vigil", "motor_health.vral")
NB    = os.path.join(HERE, "test_nb.vral")

# Usa todos los builtins que se emiten como función auxiliar.
_HELPERS_SPEC = """\
domain Helpers
    verdicts NORMAL ALERT
    payload Float32[3]
    model M
        ref     Float32[3]
        inv_cov Float32[3,3]
        h       Float32
    end
    transition c
        a = dot(c.payload, model.ref)
        b = norm(c.payload)
        d = distancia(c.payload, model.ref)
        e = rms(c.payload)
        f = kurtosis(c.payload)
        g = mahalanobis(c.payload, model.ref, model.inv_cov)
        a + b + d + e + f + g > model.h -> ALERT
        else -> NORMAL
    end
    coherence prev next
        true
    end
end
"""

_DEFINE = re.compile(r"^define\s+([^@\n]*)@([\w.$]+)\(", re.M)
_GLOBAL = re.compile(r"^@([\w.$]+)\s*=\s*([^\n]*)$", re.M)
_LOCAL  = ("internal", "private")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _ir(src, emit_lib=True):
    prog = parse_source(src)
    verify(prog)
    return prog.domain.name.lower(), generate(prog, emit_lib=emit_lib)


def _exported(ir):
    """Nombres con linkage externo: funciones definidas y variables globales."""
    names = {n for pre, n in _DEFINE.findall(ir) if not pre.split() or pre.split()[0] not in _LOCAL}
    names |= {n for n, rest in _GLOBAL.findall(ir) if rest.split()[0] not in _LOCAL}
    return names


@pytest.mark.parametrize("src", [_read(CWRU), _read(MOTOR), _HELPERS_SPEC],
                         ids=["cwru", "motor_health", "helpers"])
def test_library_exports_only_header_abi(src):
    dom, ir = _ir(src)
    exported = _exported(ir)
    assert "{}_transition".format(dom) in exported
    assert exported <= {"{}_transition".format(dom), "{}_coherence".format(dom)}, sorted(exported)


def test_every_helper_is_internal():
    _, ir = _ir(_HELPERS_SPEC)
    defined = {n: pre for pre, n in _DEFINE.findall(ir)}
    for helper in ("transition", "coherence", "dot", "norm", "distancia", "rms",
                   "kurtosis", "mahalanobis"):
        assert helper in defined, "no se emitió @{}".format(helper)
        assert defined[helper].split()[0] == "internal", "@{}: '{}'".format(helper, defined[helper])


def test_test_binary_exports_only_main():
    # Sin --emit-lib el IR trae un main de prueba que llama a @transition.
    dom, ir = _ir(_read(CWRU), emit_lib=False)
    exported = _exported(ir)
    assert "main" in exported
    assert exported <= {"main", "{}_transition".format(dom), "{}_coherence".format(dom)}, sorted(exported)


def test_multi_domain_exports_only_each_abi():
    for prog in parse_source_multi(_read(NB)):
        verify(prog)
        dom = prog.domain.name.lower()
        exported = _exported(generate(prog, emit_lib=True, multi_domain=True))
        assert exported <= {"{}_transition".format(dom), "{}_coherence".format(dom)}, sorted(exported)


# ── Integración: enlazar dos dominios compilados por separado ────────────────

pytestmark_clang = pytest.mark.skipif(shutil.which("clang") is None, reason="requiere clang")


@pytest.mark.integration
@pytestmark_clang
def test_two_single_domain_objects_link_together():
    """Antes: 'duplicate symbol: transition' / 'mahalanobis' al enlazar."""
    with tempfile.TemporaryDirectory() as tmp:
        objs, abi = [], set()
        for path in (CWRU, MOTOR):
            dom, ir = _ir(_read(path))
            ll = os.path.join(tmp, dom + ".ll")
            obj = os.path.join(tmp, dom + ".o")
            with open(ll, "w") as f:
                f.write(ir)
            r = subprocess.run(["clang", "-O3", "-fPIC", "-c", ll, "-o", obj],
                               capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
            objs.append(obj)
            abi |= {"{}_transition".format(dom), "{}_coherence".format(dom)}
        so = os.path.join(tmp, "both.so")
        r = subprocess.run(["clang", "-shared"] + objs + ["-o", so], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr

        nm = shutil.which("llvm-nm") or shutil.which("nm")
        if nm is None:
            pytest.skip("sin nm para listar símbolos")
        for obj in objs:
            out = subprocess.run([nm, "-g", "--defined-only", obj],
                                 capture_output=True, text=True, check=True).stdout
            syms = {line.split()[-1] for line in out.splitlines() if line.strip()}
            assert syms <= abi, sorted(syms)
