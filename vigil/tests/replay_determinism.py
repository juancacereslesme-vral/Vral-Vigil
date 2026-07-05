#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
replay_determinism.py — misma semilla, dos corridas independientes del
mismo .so (examples/motor_health.vral, VIGIL CWRU 3D), hash SHA-256 de la
secuencia completa de veredictos + estado final. Los dos hashes deben
coincidir exactamente.

Esto valida en runtime la garantía documentada en ABI.md: "given identical
inputs, the compiled function always returns identical outputs" — no hay
estado oculto entre invocaciones (RNG interno, orden de iteración de un
dict, etc.) que pueda hacer que la misma secuencia de payloads produzca
resultados distintos en dos corridas del proceso.

Uso: python3 vigil/tests/replay_determinism.py [N_TICKS]
"""
import ctypes, hashlib, os, subprocess, struct, sys
import numpy as np

HERE  = os.path.dirname(os.path.abspath(__file__))
ROOT  = os.path.join(HERE, "..", "..")
VRALC = os.path.join(ROOT, "vralc", "src", "compiler.py")
SRC   = os.path.join(ROOT, "examples", "motor_health.vral")
SO    = os.path.join(ROOT, "examples", "motor_health.so")

SEED    = 777
N_TICKS = int(sys.argv[1]) if len(sys.argv) > 1 else 20000

mean    = np.array([0.072861, 0.083779, 1.014880], dtype=np.float32)
inv_cov = np.array([
    30218.8087, -2450.6339,    53.6315,
    -2450.6339, 26754.6965,    81.6566,
       53.6315,    81.6566,   219.0615,
], dtype=np.float32)
k, h, decay = 0.5908, 26.7936, 0.99


def fptr(a):
    a = np.ascontiguousarray(np.asarray(a, dtype=np.float32))
    return a.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), a


def load_lib():
    r = subprocess.run([sys.executable, VRALC, SRC, "--emit-lib", "-o", SO],
                        capture_output=True, text=True)
    assert r.returncode == 0, "compilación falló:\n" + r.stdout + r.stderr
    lib = ctypes.CDLL(os.path.abspath(SO))
    lib.motorhealthcwru3d_transition.restype  = ctypes.c_int8
    lib.motorhealthcwru3d_transition.argtypes = [
        ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float), ctypes.c_float, ctypes.c_float,
        ctypes.c_float, ctypes.POINTER(ctypes.c_float),
    ]
    return lib


def run_once():
    """Corrida completa e independiente: recarga la .so, resetea el RNG con
    la misma semilla, resetea el estado a cero, procesa N_TICKS ticks."""
    lib = load_lib()
    mp,  _m = fptr(mean)
    icp, _i = fptr(inv_cov)

    rng   = np.random.default_rng(SEED)
    state = np.zeros(1, dtype=np.float32)
    sp    = state.ctypes.data_as(ctypes.POINTER(ctypes.c_float))

    digest = hashlib.sha256()
    for t in range(N_TICKS):
        drift   = 0.05 * (t / N_TICKS)   # deriva lenta determinística
        payload = (rng.standard_normal(3).astype(np.float32) * 0.05
                   + mean + np.float32(drift))
        pp, _p = fptr(payload)
        verdict = lib.motorhealthcwru3d_transition(
            pp, mp, icp, ctypes.c_float(k), ctypes.c_float(h),
            ctypes.c_float(decay), sp)
        digest.update(struct.pack("b", verdict))

    digest.update(struct.pack("<f", float(state[0])))
    return digest.hexdigest(), float(state[0])


def main():
    print("=" * 64)
    print("replay_determinism — dos corridas independientes, misma semilla")
    print("=" * 64)
    print(f"Ticks por corrida: {N_TICKS}  |  semilla: {SEED}\n")

    hash_a, state_a = run_once()
    hash_b, state_b = run_once()

    print(f"Corrida A: hash={hash_a}  estado_final={state_a:.8f}")
    print(f"Corrida B: hash={hash_b}  estado_final={state_b:.8f}")

    ok = (hash_a == hash_b) and (state_a == state_b)
    print()
    print(">>> PASA: hashes idénticos, determinismo confirmado." if ok
          else ">>> FALLA: hashes distintos — bug de determinismo.")
    return ok


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
