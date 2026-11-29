# SPDX-License-Identifier: AGPL-3.0-only
"""Las reglas de alarma fuera del host x86-64 con LLVM:

- Backend C (cgen.py), compilado con el compilador C del sistema: bit a bit
  igual que la semántica de referencia (alarm.Reference) en las cuatro
  especificaciones de test_alarm.py.
- Backend C frente al backend LLVM en un dominio genérico con max, min, abs,
  sqrt, ind y entradas NaN/inf: el mismo veredicto y el mismo estado.
- Cortex-M4F (mps2-an386, coma flotante por hardware) y Cortex-M3
  (mps2-an385, coma flotante por software) en QEMU: el .o que genera vralc,
  enlazado con un arnés en C, reproduce captura a captura los veredictos y el
  estado de la referencia calculados en el host.

Todos son de integración: necesitan cc, clang, arm-none-eabi-gcc o
qemu-system-arm, y se saltan si no están.
"""
import ctypes, os, shutil, struct, subprocess, sys, tempfile

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.path.insert(0, HERE)

import alarm as A                       # noqa: E402
import rules_table as T                 # noqa: E402
import test_alarm as TA                 # noqa: E402  (trazas y especificaciones)
from parser import parse_source_multi   # noqa: E402
from verifier import verify             # noqa: E402

pytestmark = pytest.mark.integration

SPECS = {"bloque": TA.example_text, "simple": lambda: TA.SIMPLE,
         "tabla": lambda: T.EXAMPLE_TABLA, "puntos": lambda: TA.POINTS_SIMPLE}

CC = shutil.which("cc") or shutil.which("gcc")
ARM_GCC = shutil.which("arm-none-eabi-gcc")
QEMU = shutil.which("qemu-system-arm")


def _setup(which, n):
    spec = A.parse_any(SPECS[which]())
    rng = np.random.default_rng(2026)
    model = {f: float(np.float32(rng.uniform(0.2, 3.0))) for f in spec.model_fields()}
    trace = TA._random_trace(spec, model, n, rng)
    return spec, model, trace


def _expected(spec, model, trace):
    ref = A.Reference(spec, model)
    verdicts, states = [], []
    for row in trace:
        verdicts.append(spec.verdicts.index(ref.step(row)) + 1)
        states.append(ref.state_vector())
    assert {spec.verdicts[v - 1] for v in verdicts} == set(spec.verdicts)
    return verdicts, states


def _bits(v):
    return struct.unpack("<I", struct.pack("<f", float(v)))[0]


def _canon(v):
    """Bits del float, con todos los NaN iguales."""
    return "nan" if v != v else _bits(v)


def _check_lib(lib_path, spec, model, trace):
    """El binario (cualquier backend) frente a la referencia, captura a captura."""
    lib = ctypes.CDLL(lib_path)
    fn = getattr(lib, spec.name.lower() + "_transition")
    P = ctypes.POINTER(ctypes.c_float)
    fn.restype = ctypes.c_int8
    fn.argtypes = [P] + [ctypes.c_float] * len(spec.model_fields()) + [P]
    params = [ctypes.c_float(model[f]) for f in spec.model_fields()]
    state = (ctypes.c_float * len(spec.state_fields()))()
    verdicts, states = _expected(spec, model, trace)
    for i, row in enumerate(trace):
        buf = np.ascontiguousarray(row, dtype=np.float32)
        got = fn(buf.ctypes.data_as(P), *params, state)
        assert got == verdicts[i], "captura {}: {} / esperado {}".format(i, got, verdicts[i])
        assert [_bits(v) for v in state] == [_bits(v) for v in states[i]], \
            "estado distinto en la captura {}".format(i)


def _write_c_backend(core, tmp, name):
    """Dominio del núcleo -> <name>_impl.c (backend C) + <name>.h (el de siempre)."""
    import cgen, header_gen
    (prog,) = parse_source_multi(core, name + ".vral")
    verify(prog)
    impl = os.path.join(tmp, name.lower() + "_impl.c")
    with open(impl, "w", encoding="utf-8") as f:
        f.write(cgen.generate_c(prog))
    with open(os.path.join(tmp, name.lower() + ".h"), "w", encoding="utf-8") as f:
        f.write(header_gen.generate_header(prog))
    return impl


def _cc_shared(src, out, tmp):
    r = subprocess.run([CC, "-std=c99", "-O2", "-fPIC", "-shared", "-ffp-contract=off",
                        "-I", tmp, src, "-o", out, "-lm"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


# ── Backend C ────────────────────────────────────────────────────────────────

@pytest.mark.skipif(CC is None, reason="requiere un compilador C")
@pytest.mark.parametrize("which", list(SPECS))
def test_c_backend_matches_reference_bit_for_bit(which):
    spec, model, trace = _setup(which, 20000)
    with tempfile.TemporaryDirectory() as tmp:
        impl = _write_c_backend(A.to_core(spec), tmp, spec.name)
        so = os.path.join(tmp, "alarm_c.so")
        _cc_shared(impl, so, tmp)
        _check_lib(so, spec, model, trace)


GENERIC = """\
domain Generico
    verdicts NORMAL ALTO BAJO INVALIDO
    payload Float32[3]
    model M
        k     Float32
        h     Float32
        decay Float32
    end
    state S
        s  Float32
        lo Float32
    end
    transition c
        x = sqrt(abs(c.payload[0])) + min(c.payload[1], c.payload[2])
        state.s := max(0.0, model.decay * state.s + x - model.k)
        state.lo := min(state.lo, x) * ind(state.s > 0.0)
        state.s > model.h -> ALTO
        state.lo < -1.0 -> BAJO
        anynonfinite(c.payload) -> INVALIDO
        else -> NORMAL
    end
    coherence prev next
        true
    end
end
"""


@pytest.mark.skipif(CC is None or shutil.which("clang") is None, reason="requiere cc y clang")
def test_c_backend_matches_llvm_backend_with_nan():
    """max/min con NaN (semántica maxnum), sqrt, abs, ind y estado de dos campos."""
    from compiler import compile_vral
    rng = np.random.default_rng(7)
    rows = rng.normal(0.0, 2.0, size=(5000, 3)).astype(np.float32)
    bad = rng.random(rows.shape) < 0.03
    rows[bad] = rng.choice([np.nan, np.inf, -np.inf], size=int(bad.sum()))
    k, h, decay = np.float32(0.8), np.float32(6.0), np.float32(0.95)
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "generico.vral")
        with open(src, "w", encoding="utf-8") as f:
            f.write(GENERIC)
        so_llvm = os.path.join(tmp, "generico.so")
        assert compile_vral(src, so_llvm, emit_lib=True) == 0
        impl = _write_c_backend(GENERIC, tmp, "Generico")
        so_c = os.path.join(tmp, "generico_c.so")
        _cc_shared(impl, so_c, tmp)
        P = ctypes.POINTER(ctypes.c_float)
        fns, states = [], []
        for path in (so_llvm, so_c):
            fn = ctypes.CDLL(path).generico_transition
            fn.restype = ctypes.c_int8
            fn.argtypes = [P, ctypes.c_float, ctypes.c_float, ctypes.c_float, P]
            fns.append(fn)
            states.append((ctypes.c_float * 2)())
        seen = set()
        for i, row in enumerate(rows):
            buf = np.ascontiguousarray(row)
            out = [fn(buf.ctypes.data_as(P), k, h, decay, st) for fn, st in zip(fns, states)]
            seen.add(out[0])
            assert out[0] == out[1], "captura {}: LLVM {} / C {}".format(i, *out)
            # Bit a bit salvo el signo y la carga de un NaN, que IEEE 754 no fija
            # (aquí sale de -inf * 0) y no cambia ningún veredicto: toda
            # comparación con NaN es falsa y max/min lo detectan con isnan.
            assert [_canon(v) for v in states[0]] == [_canon(v) for v in states[1]], \
                "estado distinto en la captura {}: {} / {}".format(i, list(states[0]), list(states[1]))
        assert seen == {1, 2, 3, 4}, seen


# ── Cortex-M en QEMU ─────────────────────────────────────────────────────────

TARGETS = {
    # triple de vralc, flags de arm-none-eabi-gcc, máquina de QEMU
    "cortex-m4f": ("thumbv7em-none-eabihf",
                   ["-mcpu=cortex-m4", "-mthumb", "-mfpu=fpv4-sp-d16", "-mfloat-abi=hard"],
                   "mps2-an386"),
    "cortex-m3": ("thumbv7m-none-eabi", ["-mcpu=cortex-m3", "-mthumb", "-mfloat-abi=soft"],
                  "mps2-an385"),
}


def _data_h(spec, model, trace, verdicts, states):
    name = spec.name.lower()
    L = ["/* Generado por test_alarm_targets.py */", "#include <stdint.h>",
         '#include "{}.h"'.format(name), "",
         "#define N_TICKS {}".format(len(trace)), "#define N_PAYLOAD {}".format(len(spec.payload)),
         "#define N_STATE {}".format(len(spec.state_fields())),
         "#define N_PARAMS {}".format(len(spec.model_fields()))]
    args = ", ".join("params[{}]".format(i) for i in range(len(spec.model_fields())))
    L.append("#define CALL(x, s) {}_transition((x), {}, (s))".format(name, args))
    L.append("static const uint32_t PARAMS_BITS[N_PARAMS] = {{{}}};".format(
        ", ".join("0x{:08x}u".format(_bits(model[f])) for f in spec.model_fields())))
    L.append("static const uint32_t TRACE_BITS[N_TICKS][N_PAYLOAD] = {")
    L += ["  {{{}}},".format(", ".join("0x{:08x}u".format(_bits(v)) for v in row)) for row in trace]
    L.append("};")
    L.append("static const int8_t EXPECTED_V[N_TICKS] = {")
    L += ["  " + ", ".join(str(v) for v in verdicts[i:i + 32]) + "," for i in range(0, len(verdicts), 32)]
    L.append("};")
    L.append("static const uint32_t EXPECTED_S[N_TICKS][N_STATE] = {")
    L += ["  {{{}}},".format(", ".join("0x{:08x}u".format(_bits(v)) for v in st)) for st in states]
    L.append("};")
    return "\n".join(L) + "\n"


@pytest.mark.skipif(ARM_GCC is None or QEMU is None or shutil.which("clang") is None,
                    reason="requiere clang, arm-none-eabi-gcc y qemu-system-arm")
@pytest.mark.parametrize("target", list(TARGETS))
@pytest.mark.parametrize("which", ["bloque", "tabla"])
def test_cortex_m_in_qemu_matches_reference_bit_for_bit(target, which):
    from compiler import compile_vral
    triple, cflags, machine = TARGETS[target]
    spec, model, trace = _setup(which, 3000)
    verdicts, states = _expected(spec, model, trace)
    qd = os.path.join(HERE, "qemu")
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, spec.name.lower() + ".vral")
        with open(src, "w", encoding="utf-8") as f:
            f.write(SPECS[which]())
        obj = os.path.join(tmp, spec.name.lower() + ".o")
        assert compile_vral(src, obj, target=triple) == 0
        with open(os.path.join(tmp, "data.h"), "w", encoding="utf-8") as f:
            f.write(_data_h(spec, model, trace, verdicts, states))
        flags = cflags + ["-O2", "-ffunction-sections", "-I", tmp]
        for c in ("startup.c", "harness.c"):
            r = subprocess.run([ARM_GCC] + flags + ["-c", os.path.join(qd, c),
                                "-o", os.path.join(tmp, c[:-2] + ".o")], capture_output=True, text=True)
            assert r.returncode == 0, r.stdout + r.stderr
        elf = os.path.join(tmp, "test.elf")
        r = subprocess.run([ARM_GCC] + cflags + ["-nostartfiles", "-T", os.path.join(qd, "link.ld"),
                            "--specs=nano.specs", "--specs=nosys.specs",
                            os.path.join(tmp, "startup.o"), os.path.join(tmp, "harness.o"), obj,
                            "-lgcc", "-Wl,--gc-sections", "-o", elf], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        r = subprocess.run([QEMU, "-M", machine, "-nographic",
                            "-semihosting-config", "enable=on,target=native", "-kernel", elf],
                           capture_output=True, text=True, timeout=300)
        log = r.stdout + r.stderr
        assert "RESULTADO: OK {} capturas".format(len(trace)) in log, log[-2000:]
        assert r.returncode == 0, log[-2000:]
