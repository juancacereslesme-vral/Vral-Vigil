# SPDX-License-Identifier: AGPL-3.0-only
"""verify_axioms.py: detección de símbolos externos (A2) y de saltos (A3).

Antes A2 solo buscaba instrucciones de syscall: un objeto que llamaba a fmaxf o
sqrtf (libm) pasaba como PASS. Y el patrón de x86 contaba jmp como condicional.
Los objetos se generan con llvmlite si está disponible (no hace falta clang).
"""
import os, re, sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

import verify_axioms as V          # noqa: E402  (no importa compiler.py: corre en Windows)
from parser   import parse_source_multi   # noqa: E402
from verifier import verify               # noqa: E402
from codegen  import generate             # noqa: E402


# ── Patrones de salto ───────────────────────────────────────────────────────

@pytest.mark.parametrize("target,line,expected", [
    ("x86-64-linux", "\tjne\t0x20 <transition+0x20>", True),
    ("x86-64-linux", "\tjmp\t0x20 <transition+0x20>", False),
    ("x86-64-linux", "\tjmpq\t*%rax", False),
    ("x86-64-linux", "\tcmovll\t%ecx, %eax", False),
    ("arm64-linux", "\tb.ne\t0x10 <transition+0x10>", True),
    ("arm64-linux", "\tcbz\tw0, 0x10", True),
    ("arm64-linux", "\tbl\t0x0 <fmaxf>", False),
    ("cortex-m4f", "\tbne.w\t0x40", True),
    ("cortex-m4f", "\tb.w\t0x40 <transition+0x40>", False),
    ("cortex-m4f", "\tbl\t0x0 <fmaxf>", False),
    ("cortex-m4f", "\tvmovgt.f32\ts0, s1", False),
    ("riscv32-bare", "\tbnez\ta0, 0x10", True),
])
def test_cond_jump_patterns(target, line, expected):
    assert bool(V._COND_JUMP[target].search(line)) is expected


# ── Clasificación A2 ────────────────────────────────────────────────────────

def test_classify_a2():
    assert V.classify_a2(set(), False) == ("PASS", [])
    assert V.classify_a2({"_GLOBAL_OFFSET_TABLE_"}, False) == ("PASS", [])
    assert V.classify_a2({"__addsf3", "__aeabi_fmul"}, True)[0] == "RUNTIME"
    assert V.classify_a2({"__addsf3"}, False)[0] == "FAIL"     # hard-float no debería
    assert V.classify_a2({"__addsf3", "sqrtf"}, True) == ("FAIL", ["sqrtf"])
    assert V.classify_a2({"fmaxf"}, False) == ("FAIL", ["fmaxf"])


def test_reference_specs_compile_to_ir():
    for name, spec in V.SPECS:
        (program,) = parse_source_multi(spec, name)
        verify(program)
        assert "@transition" in generate(program, emit_lib=True)


# ── Objetos reales (llvmlite) ───────────────────────────────────────────────

llvm = pytest.importorskip("llvmlite.binding")

_FEATURES = {"thumbv7em-none-eabihf": "+vfp4d16sp", "riscv32-unknown-none-elf": "+m,+c"}


def _object(ir: str, triple: str) -> bytes:
    llvm.initialize_all_targets(); llvm.initialize_all_asmprinters()
    mod = llvm.parse_assembly(ir)
    mod.triple = triple
    mod.verify()
    tm = llvm.Target.from_triple(triple).create_target_machine(
        opt=3, features=_FEATURES.get(triple, ""), reloc="pic")
    pb = llvm.create_pass_builder(tm, llvm.create_pipeline_tuning_options(speed_level=3))
    pb.getModulePassManager().run(mod, pb)
    return tm.emit_object(mod)


@pytest.mark.parametrize("spec_name,spec", V.SPECS)
@pytest.mark.parametrize("name,triple,softfloat", V.TARGETS)
def test_reference_specs_have_no_libc_symbols(spec_name, spec, name, triple, softfloat):
    (program,) = parse_source_multi(spec, spec_name)
    verify(program)
    undefined = V.undefined_symbols(_object(generate(program, emit_lib=True, target=triple), triple))
    verdict, syms = V.classify_a2(undefined, softfloat)
    assert verdict == ("RUNTIME" if softfloat else "PASS"), (name, sorted(undefined))


def test_libm_call_is_detected():
    # logf: sin instrucción nativa en ningún target, siempre queda como llamada.
    # (fmaxf no sirve en x86: a -O3 LLVM la reconoce y la convierte en maxss.)
    ir = ("declare float @logf(float)\n"
          "define float @f(float %a) {\n"
          "  %r = call float @logf(float %a)\n  ret float %r\n}\n")
    for triple in ("x86_64-pc-linux-gnu", "thumbv7em-none-eabihf"):
        undefined = V.undefined_symbols(_object(ir, triple))
        assert V.classify_a2(undefined, False) == ("FAIL", ["logf"])


def test_old_codegen_pattern_fails_a2_on_cortex_m4f():
    """Lo que emitía el codegen antes (llvm.maxnum) deja fmaxf sin resolver en M4F."""
    ir = ("declare float @llvm.maxnum.f32(float, float)\n"
          "define float @f(float %a, float %b) {\n"
          "  %r = call float @llvm.maxnum.f32(float %a, float %b)\n  ret float %r\n}\n")
    undefined = V.undefined_symbols(_object(ir, "thumbv7em-none-eabihf"))
    assert V.classify_a2(undefined, False) == ("FAIL", ["fmaxf"])
