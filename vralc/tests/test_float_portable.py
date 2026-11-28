# SPDX-License-Identifier: AGPL-3.0-only
"""max/min/sqrt sin libm en targets sin instrucción nativa (axioma A2).

Regresión: llvm.maxnum/minnum se bajaban a llamadas a fmaxf/fminf en ARMv7
(Cortex-M4F, ARM32 Linux) y llvm.sqrt a sqrtf en targets sin FPU: el objeto
quedaba con símbolos de libm sin resolver. Ahora el codegen emite fcmp+select
(max/min) y sqrt por software (Newton, iteraciones fijas) en esos targets.

El IR es independiente del target salvo la línea 'target triple', así que la
expansión se ejecuta en el host (llvmlite JIT o clang) y se compara contra la
semántica de referencia: maxnum/minnum (NaN → el otro operando) e IEEE sqrt.
"""
import ctypes, math, os, re, shutil, struct, subprocess, sys, tempfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from parser   import parse_source_multi   # noqa: E402
from verifier import verify               # noqa: E402
from codegen  import generate             # noqa: E402

_SPEC = """\
domain FloatProbe
    verdicts LOW HIGH
    payload Float32[1]
    model P
        a Float32
        b Float32
    end
    state S
        mx Float32
        mn Float32
        sq Float32
    end
    transition c
        state.mx := max(model.a, model.b)
        state.mn := min(model.a, model.b)
        state.sq := sqrt(model.a)
        state.mx > 0.0 -> HIGH
        else -> LOW
    end
    coherence prev next
        true
    end
end
"""

NATIVE   = "x86_64-pc-linux-gnu"
EXPANDED = "thumbv7em-none-eabihf"    # max/min expandidos, sqrt por hardware
SOFT     = "thumbv6m-none-eabi"       # max/min expandidos y sqrt por software


def _ir(target: str) -> str:
    (program,) = parse_source_multi(_SPEC, "floatprobe.vral")
    verify(program)
    return generate(program, emit_lib=True, target=target)


# ── Estático ────────────────────────────────────────────────────────────────

def test_native_target_keeps_llvm_intrinsics():
    ir = _ir(NATIVE)
    assert "@llvm.maxnum" in ir and "@llvm.minnum" in ir and "@llvm.sqrt" in ir


@pytest.mark.parametrize("target", [EXPANDED, "armv7-unknown-linux-gnueabihf",
                                    "thumbv7m-none-eabi", SOFT, "riscv32-unknown-none-elf"])
def test_no_minmax_intrinsics_without_native_support(target):
    ir = _ir(target)
    assert "@llvm.maxnum" not in ir and "@llvm.minnum" not in ir


@pytest.mark.parametrize("target", ["thumbv7m-none-eabi", SOFT, "riscv32-unknown-none-elf"])
def test_no_sqrt_intrinsic_without_fpu(target):
    assert "@llvm.sqrt" not in _ir(target)


def test_expansions_are_branchless_in_ir():
    for target in (EXPANDED, SOFT):
        assert not re.search(r"^\s*br\s", _ir(target), re.M)


# ── Ejecución en el host ────────────────────────────────────────────────────

_FN = ctypes.CFUNCTYPE(ctypes.c_int8, ctypes.POINTER(ctypes.c_float),
                       ctypes.c_float, ctypes.c_float, ctypes.POINTER(ctypes.c_float))


class _Lib:
    """Compila el IR (sin 'target triple') para el host: clang o llvmlite."""

    def __init__(self, ir: str, tmp: str):
        ir = re.sub(r'^target triple = "[^"]*"\n', "", ir, flags=re.M)
        if shutil.which("clang"):
            ll, so = os.path.join(tmp, "f.ll"), os.path.join(tmp, "f.so")
            with open(ll, "w") as f:
                f.write(ir)
            r = subprocess.run(["clang", "-shared", "-fPIC", "-O2", ll, "-o", so],
                               capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
            self._keep = ctypes.CDLL(so)
            self.fn = ctypes.cast(self._keep.floatprobe_transition, _FN)
        else:
            import llvmlite.binding as llvm
            llvm.initialize_native_target(); llvm.initialize_native_asmprinter()
            mod = llvm.parse_assembly(ir)
            mod.triple = llvm.get_process_triple()
            mod.verify()
            tm = llvm.Target.from_triple(mod.triple).create_target_machine(opt=2)
            self._keep = llvm.create_mcjit_compiler(mod, tm)
            self._keep.finalize_object()
            self.fn = _FN(self._keep.get_function_address("floatprobe_transition"))

    def __call__(self, a: float, b: float):
        state = (ctypes.c_float * 3)()
        self.fn((ctypes.c_float * 1)(0.0), a, b, state)
        return tuple(state)


def _have_backend():
    if shutil.which("clang"):
        return True
    try:
        import llvmlite.binding  # noqa: F401
        return True
    except ImportError:
        return False


def _f32(x: float) -> float:
    return struct.unpack("f", struct.pack("f", x))[0]


def _ulps(a: float, b: float) -> int:
    ia = struct.unpack("i", struct.pack("f", a))[0]
    ib = struct.unpack("i", struct.pack("f", b))[0]
    return abs(ia - ib)


def _ref_max(a, b):
    return b if math.isnan(a) else a if math.isnan(b) else max(a, b)


def _ref_min(a, b):
    return b if math.isnan(a) else a if math.isnan(b) else min(a, b)


INF, NAN = float("inf"), float("nan")
_PAIRS = [(1.0, 2.0), (2.0, 1.0), (-3.5, -3.25), (0.0, -0.0), (NAN, 1.5), (1.5, NAN),
          (NAN, NAN), (-INF, 7.0), (INF, -INF), (1e-40, -1e-40), (3.0, 3.0)]


def _same(x, y):
    return (math.isnan(x) and math.isnan(y)) or x == y


@pytest.mark.integration
@pytest.mark.skipif(not _have_backend(), reason="requiere clang o llvmlite")
@pytest.mark.parametrize("target", [NATIVE, EXPANDED, SOFT])
def test_minmax_semantics(target):
    with tempfile.TemporaryDirectory() as tmp:
        lib = _Lib(_ir(target), tmp)
        for a, b in _PAIRS:
            mx, mn, _ = lib(a, b)
            a32, b32 = _f32(a), _f32(b)
            assert _same(mx, _f32(_ref_max(a32, b32))), (target, a, b, mx)
            assert _same(mn, _f32(_ref_min(a32, b32))), (target, a, b, mn)


@pytest.mark.integration
@pytest.mark.skipif(not _have_backend(), reason="requiere clang o llvmlite")
@pytest.mark.parametrize("target", [NATIVE, SOFT])
def test_sqrt_matches_ieee(target):
    values = [0.0, -0.0, 1.0, 2.0, 0.25, 3.0e-38, 1.5e-39, 1e-45, 123456.789, 3.4e38,
              INF, -1.0, -INF, NAN]
    values += [10.0 ** e * m for e in range(-30, 31, 3) for m in (1.0, 1.7, 3.3, 9.9)]
    max_ulps = 0
    with tempfile.TemporaryDirectory() as tmp:
        lib = _Lib(_ir(target), tmp)
        for x in values:
            x32 = _f32(x)
            _, _, got = lib(x32, 0.0)
            if math.isnan(x32) or x32 < 0:
                assert math.isnan(got), (target, x, got)
            elif math.isinf(x32) or x32 == 0.0:
                assert got == x32 and math.copysign(1, got) == math.copysign(1, x32), (x, got)
            else:
                exp = _f32(math.sqrt(x32))
                u = _ulps(got, exp)               # subnormales incluidos (se escalan)
                assert u <= 2, (target, x32, got, exp, u)
                max_ulps = max(max_ulps, u)
    if target == NATIVE:
        assert max_ulps == 0
