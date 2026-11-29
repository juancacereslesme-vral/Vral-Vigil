# SPDX-License-Identifier: AGPL-3.0-only
"""Primitivas de vecindad (nb_*): nunca leen fuera del buffer de vecinos.

Regresiones:
  - nb_* cargaban %neighbors[i] para TODO i < max y luego descartaban el valor
    con select. La carga ocurría igual con i >= n_neighbors → lectura fuera del
    buffer del llamador (con n_neighbors = 0 o negativo, ya en i = 0).
  - nb_vote recorría siempre NB_MAX = 8, ignorando 'neighborhood ... max N'.
  - con n_neighbors > max, nb_count devolvía n y nb_mean dividía por n aunque
    solo se sumaban 'max' vecinos.
Semántica fijada: n_eff = clamp(n_neighbors, 0, max); todas las primitivas usan
n_eff y solo desreferencian vecinos i < n_eff.

El test de ejecución pone el buffer justo antes de una página sin acceso: una
lectura de más hace caer el proceso hijo. Usa clang si está (CI) o llvmlite.
"""
import json, math, os, re, shutil, subprocess, sys, tempfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC  = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

from parser   import parse_source_multi   # noqa: E402
from verifier import verify               # noqa: E402
from codegen  import generate             # noqa: E402

STRIDE = 2   # payload Float32[2]: el score de cada vecino es elem[0]

_SPEC = """\
domain NbProbe
    verdicts LOW HIGH
    payload Float32[2]
    neighborhood spatial max {max_n}
    model P
        t Float32
    end
    state S
        cnt  Float32
        vote Float32
        mx   Float32
        mn   Float32
        avg  Float32
    end
    transition c neighbors
        state.cnt  := nb_count()
        state.vote := nb_vote(model.t)
        state.mx   := nb_max()
        state.mn   := nb_min()
        state.avg  := nb_mean()
        state.cnt > 0.0 -> HIGH
        else -> LOW
    end
    coherence prev next
        true
    end
end
"""


def _ir(max_n: int, target: str = None) -> str:
    (program,) = parse_source_multi(_SPEC.format(max_n=max_n), "nbprobe.vral")
    verify(program)
    return generate(program, emit_lib=True, target=target)


def _transition_body(ir: str) -> str:
    m = re.search(r"^define [^\n]*@transition\([^\n]*\{\n(.*?)^\}", ir, re.M | re.S)
    assert m, "no se encontró @transition"
    return m.group(1)


# ── Estático: sin toolchain ─────────────────────────────────────────────────

@pytest.mark.parametrize("max_n", [1, 4, 8, 16])
def test_no_load_from_unguarded_neighbor_pointer(max_n):
    body = _transition_body(_ir(max_n))
    gep_regs = set(re.findall(r"^\s*(%[\w.]+) = getelementptr [^\n]*%neighbors,", body, re.M))
    assert gep_regs, "el IR no accede a %neighbors"
    loads = re.findall(r"^\s*%[\w.]+ = load [^,\n]+, [^,\n]+ (%[\w.]+)\s*$", body, re.M)
    assert loads, "no se encontraron loads en @transition"
    for ptr in loads:
        assert ptr not in gep_regs, "load directo de {} (sin guardia de rango)".format(ptr)
    assert not re.search(r"^\s*br\s", body, re.M), "la guardia de rango no debe usar br"
    # Relleno como global constante, no alloca: con alloca, SROA convierte
    # load(select(p, alloca)) en un salto condicional (ver codegen._emit_nb_prologue).
    assert "alloca" not in body


@pytest.mark.parametrize("max_n", [1, 4, 16])
def test_every_primitive_iterates_declared_max(max_n):
    body = _transition_body(_ir(max_n))
    n_geps = len(re.findall(r"getelementptr [^\n]*%neighbors,", body))
    # nb_vote, nb_max, nb_min, nb_mean recorren 'max_n' vecinos cada una
    assert n_geps == 4 * max_n, "esperaba {} accesos, hay {}".format(4 * max_n, n_geps)


# ── Ejecución con página de guardia ─────────────────────────────────────────

def _backend():
    if shutil.which("clang"):
        return "clang"
    try:
        import llvmlite.binding  # noqa: F401
        return "llvmlite"
    except ImportError:
        return None


# El hijo carga la función, coloca el buffer al final de una página seguida de
# una página sin acceso, llama y emite el estado como JSON.
_CHILD = r'''
import ctypes, json, mmap, sys
backend, path, nb_n, n_buf, t, values = sys.argv[1], sys.argv[2], int(sys.argv[3]), \
    int(sys.argv[4]), float(sys.argv[5]), json.loads(sys.argv[6])
FN = ctypes.CFUNCTYPE(ctypes.c_int8, ctypes.POINTER(ctypes.c_float), ctypes.c_float,
                      ctypes.POINTER(ctypes.c_float), ctypes.c_int32,
                      ctypes.POINTER(ctypes.c_float))
if backend == "clang":
    lib = ctypes.CDLL(path)
    fn = ctypes.cast(lib.nbprobe_transition, FN)
else:
    import llvmlite.binding as llvm
    llvm.initialize_native_target(); llvm.initialize_native_asmprinter()
    mod = llvm.parse_assembly(open(path).read())
    mod.triple = llvm.get_process_triple(); mod.verify()
    tm = llvm.Target.from_triple(mod.triple).create_target_machine()
    ee = llvm.create_mcjit_compiler(mod, tm); ee.finalize_object()
    fn = FN(ee.get_function_address("nbprobe_transition"))

PAGE = mmap.PAGESIZE
if sys.platform == "win32":
    k32 = ctypes.windll.kernel32
    k32.VirtualAlloc.restype = ctypes.c_void_p
    k32.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong, ctypes.c_ulong]
    k32.VirtualProtect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong,
                                   ctypes.POINTER(ctypes.c_ulong)]
    base = k32.VirtualAlloc(None, 2 * PAGE, 0x3000, 0x04)          # COMMIT|RESERVE, RW
    old = ctypes.c_ulong()
    assert k32.VirtualProtect(base + PAGE, PAGE, 0x01, ctypes.byref(old))  # NOACCESS
else:
    mm = mmap.mmap(-1, 2 * PAGE)
    base = ctypes.addressof(ctypes.c_char.from_buffer(mm))
    libc = ctypes.CDLL(None)
    libc.mprotect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    assert libc.mprotect(base + PAGE, PAGE, 0) == 0                 # PROT_NONE

n_floats = len(values)
assert n_floats == 2 * n_buf
start = base + PAGE - 4 * n_floats          # el último float toca la página de guardia
buf = (ctypes.c_float * max(n_floats, 1)).from_address(start) if n_floats else None
for i, v in enumerate(values):
    buf[i] = v
nb_ptr = ctypes.cast(ctypes.c_void_p(start), ctypes.POINTER(ctypes.c_float))
payload = (ctypes.c_float * 2)(0.0, 0.0)
state = (ctypes.c_float * 5)()
verdict = fn(payload, t, nb_ptr, nb_n, state)
print(json.dumps({"verdict": verdict, "state": list(state)}))
'''


def _reference(scores, nb_n, max_n, t):
    n_eff = min(max(nb_n, 0), max_n)
    s = scores[:n_eff]
    return {
        "cnt":  float(n_eff),
        "vote": float(sum(1 for x in s if x >= t)),
        "mx":   max(s) if s else -math.inf,
        "mn":   min(s) if s else math.inf,
        "avg":  sum(s) / n_eff if n_eff else 0.0,
    }


def _cases(max_n):
    # (nb_n, entradas reales en el buffer)
    return [(0, 0), (-1, 0), (1, 1), (max_n - 1, max_n - 1), (max_n, max_n),
            (max_n + 3, max_n + 3)]


@pytest.mark.integration
@pytest.mark.skipif(_backend() is None, reason="requiere clang o llvmlite")
@pytest.mark.parametrize("max_n", [4, 8])
# El IR de Cortex-M4F usa max/min expandidos (fcmp+select) en lugar de
# llvm.maxnum/minnum; sin la línea 'target triple' se ejecuta en el host.
@pytest.mark.parametrize("ir_target", ["x86_64-pc-linux-gnu", "thumbv7em-none-eabihf"])
def test_nb_reads_stay_in_bounds(max_n, ir_target):
    backend = _backend()
    ir = re.sub(r'^target triple = "[^"]*"\n', "", _ir(max_n, ir_target), flags=re.M)
    with tempfile.TemporaryDirectory() as tmp:
        ll = os.path.join(tmp, "nb.ll")
        with open(ll, "w") as f:
            f.write(ir)
        path = ll
        if backend == "clang":
            path = os.path.join(tmp, "nb.so")
            r = subprocess.run(["clang", "-shared", "-fPIC", "-O2", ll, "-o", path],
                               capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
        t = 0.5
        for nb_n, n_buf in _cases(max_n):
            if n_buf < 0:
                continue
            scores = [0.1 + 0.2 * i for i in range(n_buf)]
            values = []
            for s in scores:
                values += [s, -99.0]          # elem[1] no debe leerse como score
            r = subprocess.run(
                [sys.executable, "-c", _CHILD, backend, path, str(nb_n), str(n_buf),
                 str(t), json.dumps(values)],
                capture_output=True, text=True, timeout=60)
            assert r.returncode == 0, (
                "max={} nb_n={} buffer={}: el proceso cayó (lectura fuera del buffer) "
                "rc={} {}".format(max_n, nb_n, n_buf, r.returncode, r.stderr[-300:]))
            out = json.loads(r.stdout)
            got = dict(zip(["cnt", "vote", "mx", "mn", "avg"], out["state"]))
            exp = _reference(scores, nb_n, max_n, t)
            for key in exp:
                assert got[key] == pytest.approx(exp[key], rel=1e-6), (
                    "max={} nb_n={}: {}={} esperado {}".format(
                        max_n, nb_n, key, got[key], exp[key]))
            assert out["verdict"] == (2 if exp["cnt"] > 0 else 1)
