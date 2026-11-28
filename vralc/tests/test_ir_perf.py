# SPDX-License-Identifier: AGPL-3.0-only
"""Defectos de rendimiento del IR generado por vralc (y sus flags opt-in).

1. Atributos "target-cpu"/"target-features" (--cpu / --features): sin ellos
   ThinLTO no inlinea la transition en un caller C compilado con -march=...
   cuando su lista de features no coincide con la del modelo de CPU.
2. Reducciones sin semilla +0.0: 'fadd 0.0, x' no se puede borrar sin 'nsz'
   (cambia -0.0 por +0.0) y quedaba como vaddss/vaddps extra en cada tick.
3. --fp-contract: 'contract' en fadd/fsub/fmul para permitir FMA.

Los tests de IR son texto puro (no necesitan clang). Los marcados
@integration compilan con clang/opt/llvm-link y se saltan si no están.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

import pytest

HERE  = os.path.dirname(os.path.abspath(__file__))
ROOT  = os.path.join(HERE, "..", "..")
VRALC = os.path.join(HERE, "..", "src", "compiler.py")
CWRU  = os.path.join(ROOT, "vigil", "motor_health_cwru.vral")

sys.path.insert(0, os.path.join(HERE, "..", "src"))
from codegen import CodegenError, validate_cpu, validate_features  # noqa: E402

# Usa todos los builtins con reducción que el dominio CWRU no cubre.
_REDUCTIONS_SPEC = """\
domain Reductions
    verdicts NORMAL ALERT
    payload Float32[3]
    model M
        ref Float32[3]
        h   Float32
    end
    transition c
        a = dot(c.payload, model.ref)
        b = norm(c.payload)
        d = distancia(c.payload, model.ref)
        e = rms(c.payload)
        f = kurtosis(c.payload)
        a + b + d + e + f > model.h -> ALERT
        else -> NORMAL
    end
    coherence prev next
        true
    end
end
"""

# Un solo dominio (el --emit-ir multi-dominio igual invoca clang) con las
# cinco reducciones de vecindad.
_NB_SPEC = """\
domain NbAll
    verdicts NORMAL ALERT
    payload Float32[1]
    neighborhood spatial max 4
    model M
        threshold Float32
        hi        Float32
    end
    transition c neighbors
        vote = nb_vote(model.threshold)
        avg  = nb_mean()
        peak = nb_max()
        low  = nb_min()
        vote + avg + peak - low >= model.hi -> ALERT
        else -> NORMAL
    end
    coherence prev next
        true
    end
end
"""

_FP_ZERO = {"0.0", "0.000000e+00", "0x0000000000000000"}
_FOP_RE = re.compile(r"=\s*(fadd|fsub|fmul)((?:\s+[a-z]+)*?)\s+(float|double)\s+([^,]+),\s*(\S+)")


def _vralc(spec_path, *flags):
    return subprocess.run([sys.executable, VRALC, spec_path, "--emit-lib", "--emit-ir", *flags],
                          capture_output=True, text=True)


def _ir(spec_src=None, spec_file=None, *flags):
    """IR de un spec, compilado desde una copia en tmp (vralc escribe el .ll
    junto al .vral; así no se ensucia el repo)."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "spec.vral")
        if spec_file:
            shutil.copy(spec_file, path)
        else:
            with open(path, "w") as f:
                f.write(spec_src)
        r = _vralc(path, *flags)
    assert r.returncode == 0, "vralc falló: {}{}".format(r.stdout, r.stderr)
    return r.stdout


def _zero_seeded(ir):
    """Líneas fadd con un operando literal +0.0 (semilla o copia 'x + 0.0')."""
    bad = []
    for line in ir.splitlines():
        m = _FOP_RE.search(line)
        if m and m.group(1) == "fadd" and (m.group(4).strip() in _FP_ZERO or m.group(5) in _FP_ZERO):
            bad.append(line.strip())
    return bad


def _function(ir, name):
    m = re.search(r"^define [^\n]*@{}\(.*?^\}}".format(re.escape(name)), ir, re.M | re.S)
    assert m, "no se encontró @{} en el IR".format(name)
    return m.group(0)


# ── 2. Reducciones sin semilla +0.0 ──────────────────────────────────────────

def test_cwru_transition_has_no_zero_fadd():
    ir = _ir(spec_file=CWRU)
    # La transition incluye el builtin que llama (se inlinea en ella).
    for fn in ("transition", "mahalanobis", "motorhealthcwru_transition"):
        body = _function(ir, fn)
        assert "fadd float 0.0" not in body, body
        assert "0.000000e+00" not in body, body
        assert _zero_seeded(body) == [], "@{}: {}".format(fn, _zero_seeded(body))


def test_all_reductions_start_from_first_term():
    ir = _ir(spec_src=_REDUCTIONS_SPEC)
    assert _zero_seeded(ir) == []
    # n=3 elementos => exactamente 2 sumas por reducción (nada de semilla).
    assert len(re.findall(r"%acc\d+ = fadd", _function(ir, "dot"))) == 2
    assert len(re.findall(r"%rms_acc\d+ = fadd", _function(ir, "rms"))) == 2


def test_neighborhood_reductions_have_no_zero_fadd():
    ir = _ir(spec_src=_NB_SPEC)
    assert "@llvm.maxnum" in ir and "@llvm.minnum" in ir
    assert _zero_seeded(ir) == []


# ── 1. Atributos de subtarget (opt-in) ───────────────────────────────────────

def test_default_ir_has_no_target_attributes():
    ir = _ir(spec_file=CWRU)
    assert "attributes #" not in ir
    assert "target-cpu" not in ir and "target-features" not in ir
    assert not re.search(r"^define .*#\d+ \{$", ir, re.M)


def test_cpu_and_features_go_on_every_define():
    ir = _ir(None, CWRU, "--cpu", "skylake-avx512", "--features", "+avx512f,-pku")
    defines = [l for l in ir.splitlines() if l.startswith("define ")]
    assert len(defines) >= 4, defines   # mahalanobis, transition, coherence, wrappers
    for d in defines:
        assert d.endswith(" #0 {"), d
    assert 'attributes #0 = { "target-cpu"="skylake-avx512" "target-features"="+avx512f,-pku" }' in ir


@pytest.mark.parametrize("flags", [
    ("--cpu", 'x" "target-features"="+evil'),     # cerrar el string e inyectar
    ("--cpu", "a b"),
    ("--cpu", "cpu}"),
    ("--features", "avx2"),                       # falta el signo
    ("--features", '+avx2" }'),
    ("--features", "+avx2 +fma"),                 # espacio dentro de un item
])
def test_invalid_cpu_or_features_rejected(flags):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "spec.vral")
        shutil.copy(CWRU, path)
        r = _vralc(path, *flags)
    assert r.returncode != 0
    assert "define" not in r.stdout


def test_validators():
    assert validate_cpu("x86-64-v3") == "x86-64-v3"
    assert validate_features(" +avx2, +fma ,-avx512f") == "+avx2,+fma,-avx512f"
    for bad in ("", "-", "+", "+a=b", "+a;b"):
        with pytest.raises(CodegenError):
            validate_features(bad)
    with pytest.raises(CodegenError):
        validate_cpu("")


# ── 3. --fp-contract ─────────────────────────────────────────────────────────

def test_fp_contract_off_by_default():
    ir = _ir(spec_file=CWRU)
    assert " contract " not in ir


def test_fp_contract_flags_every_fadd_fsub_fmul():
    ir = _ir(None, CWRU, "--fp-contract")
    ops = [m for m in (_FOP_RE.search(l) for l in ir.splitlines()) if m]
    assert len(ops) >= 10
    for m in ops:
        assert "contract" in m.group(2).split(), m.group(0)
    # Solo 'contract': nada de nsz/fast, que cambiarían más que el redondeo.
    assert not re.search(r"\b(nsz|fast|reassoc|nnan|ninf|arcp|afn)\b", ir)


# ── Integración con clang / LLVM ─────────────────────────────────────────────

def _need(*tools):
    missing = [t for t in tools if shutil.which(t) is None]
    if missing:
        pytest.skip("falta(n) {} en PATH".format(", ".join(missing)))


def _run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, "{}\n{}{}".format(" ".join(cmd), r.stdout, r.stderr)
    return r


def _asm(ir, tmp, name):
    ll = os.path.join(tmp, name + ".ll")
    s = os.path.join(tmp, name + ".s")
    with open(ll, "w") as f:
        f.write(ir)
    _run(["clang", "-O3", "-S", ll, "-o", s])
    with open(s) as f:
        return f.read()


@pytest.mark.integration
def test_fp_contract_emits_fma_and_default_does_not():
    _need("clang")
    fma = re.compile(r"\bvf(n?)m(add|sub)\d*ss\b")
    # FMA disponible en ambos casos vía atributos (no depende del host ni de
    # las -target-feature que pase el driver): la única diferencia es el flag.
    attrs = ("--cpu", "haswell", "--features", "+avx2,+fma")
    with tempfile.TemporaryDirectory() as tmp:
        plain = _asm(_ir(None, CWRU, *attrs), tmp, "plain")
        contr = _asm(_ir(None, CWRU, *attrs, "--fp-contract"), tmp, "contract")
    assert not fma.search(plain), "FMA sin --fp-contract: cambia el redondeo por defecto"
    assert fma.search(contr), "--fp-contract no produjo FMA en haswell"


_CALLER_C = r"""
#include <stdint.h>
int8_t motorhealthcwru_transition(float*, float*, float*, float, float, float, float*);
float samples[64][2];
volatile int sink;
int main(void) {
    float mean[2] = {0.072861f, 0.083779f};
    float inv_cov[4] = {141863.6022f, -34066.7030f, -34066.7030f, 93859.3678f};
    float state = 0.0f; int acc = 0;
    for (int i = 0; i < 1000000; i++) {
        acc += motorhealthcwru_transition(samples[i & 63], mean, inv_cov,
                                          0.710347f, 33.959328f, 0.99f, &state);
        if (state > 33.959328f) state = 0.0f;
    }
    sink = acc;
    return 0;
}
"""


@pytest.mark.integration
def test_thinlto_inlines_transition_only_with_matching_attributes():
    """Reproduce el rechazo de ThinLTO sin depender del host.

    El linker crea su TargetMachine con -mcpu=<cpu> pero SIN lista de
    features; una función sin atributos hereda entonces TODAS las features
    nominales de ese modelo de CPU. Si el caller C tiene alguna menos (en una
    VM el hipervisor oculta bits de CPUID; acá se simula con -mno-pku), el
    callee no es subconjunto del caller y el inliner lo rechaza. Con
    --cpu/--features iguales a los del caller, se inlinea.
    """
    _need("clang", "llvm-link", "opt")
    cflags = ["-O3", "-march=cascadelake", "-mno-pku", "-flto=thin", "-S", "-emit-llvm"]
    with tempfile.TemporaryDirectory() as tmp:
        caller_c = os.path.join(tmp, "caller.c")
        caller_ll = os.path.join(tmp, "caller.ll")
        with open(caller_c, "w") as f:
            f.write(_CALLER_C)
        _run(["clang", "--target=x86_64-pc-linux-gnu"] + cflags + [caller_c, "-o", caller_ll])
        with open(caller_ll) as f:
            caller_ir = f.read()
        cpu = re.search(r'"target-cpu"="([^"]*)"', caller_ir).group(1)
        feats = re.search(r'"target-features"="([^"]*)"', caller_ir).group(1)

        def calls_left(*vralc_flags):
            tag = "attrs" if vralc_flags else "plain"
            vral_ll = os.path.join(tmp, tag + ".ll")
            pre_ll = os.path.join(tmp, tag + "_pre.ll")
            linked = os.path.join(tmp, tag + "_linked.ll")
            out = os.path.join(tmp, tag + "_out.ll")
            with open(vral_ll, "w") as f:
                f.write(_ir(None, CWRU, *vralc_flags))
            # Igual que 'clang -O3 -march=... -flto=thin -c domain.ll'.
            _run(["clang"] + cflags + [vral_ll, "-o", pre_ll])
            _run(["llvm-link", "-S", caller_ll, pre_ll, "-o", linked])
            # Lo que hace el backend de LTO: O3 con TargetMachine(-mcpu, sin features).
            r = _run(["opt", "-mtriple=x86_64-pc-linux-gnu", "-mcpu=" + cpu,
                      "-passes=default<O3>", "-pass-remarks-missed=inline",
                      linked, "-S", "-o", out])
            with open(out) as f:
                main = _function(f.read(), "main")
            return main.count("@motorhealthcwru_transition("), r.stderr

        n_plain, remarks = calls_left()
        n_attrs, _ = calls_left("--cpu", cpu, "--features", feats)
    assert n_plain >= 1, "se esperaba reproducir el rechazo del inliner sin atributos"
    assert n_attrs == 0, "con --cpu/--features del caller la transition debe inlinearse"


@pytest.mark.integration
def test_cpu_native_copies_clang_attributes():
    _need("clang")
    import platform
    if platform.machine().lower() not in ("x86_64", "amd64"):
        pytest.skip("--cpu native se prueba en hosts x86-64")
    ir = _ir(None, CWRU, "--cpu", "native")
    m = re.search(r'attributes #0 = \{ "target-cpu"="([^"]+)" "target-features"="([^"]+)" \}', ir)
    assert m, ir[-400:]
    assert m.group(1) != "native"
    assert "+sse2" in m.group(2).split(",")
