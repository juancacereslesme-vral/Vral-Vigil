#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
diff_test_systematic_3d.py — diferencial sistemático contra la referencia
NumPy sobre el dominio VIGIL 3D validado (examples/motor_health.vral, los
mismos parámetros calibrados que usan bench_cwru_3d.c y soak_test.c).

A diferencia de diff_test_motor_cwru_3d.py (unos pocos escenarios curados
a mano), esto genera 1000 secuencias aleatorias independientes con semilla
global fija, cada una de SEQ_LEN ticks con distribución/deriva propia, y
exige:
  1. Veredicto nativo == veredicto de referencia, tick a tick, exacto.
  2. Estado final (CUSUM) nativo == referencia double-precision con
     rtol=1e-6.

Uso: python3 vigil/tests/diff_test_systematic_3d.py
"""
import ctypes, math, os, subprocess, sys
import numpy as np

HERE  = os.path.dirname(os.path.abspath(__file__))
ROOT  = os.path.join(HERE, "..", "..")
VRALC = os.path.join(ROOT, "vralc", "src", "compiler.py")
SRC   = os.path.join(ROOT, "examples", "motor_health.vral")
SO    = os.path.join(ROOT, "examples", "motor_health.so")

N_SEQUENCES = 1000
SEQ_LEN     = 50
GLOBAL_SEED = 20260705
RTOL_STATE  = 1e-6

# ── compilar el mismo artefacto que bench_cwru_3d.c y soak_test.c ──────────────

r = subprocess.run([sys.executable, VRALC, SRC, "--emit-lib", "-o", SO],
                    capture_output=True, text=True)
assert r.returncode == 0, "compilación falló:\n" + r.stdout + r.stderr

lib = ctypes.CDLL(os.path.abspath(SO))
lib.motorhealthcwru3d_transition.restype  = ctypes.c_int8
lib.motorhealthcwru3d_transition.argtypes = [
    ctypes.POINTER(ctypes.c_float),  # payload  [3]
    ctypes.POINTER(ctypes.c_float),  # mean     [3]
    ctypes.POINTER(ctypes.c_float),  # inv_cov  [9] row-major 3x3
    ctypes.c_float,                   # k
    ctypes.c_float,                   # h
    ctypes.c_float,                   # decay
    ctypes.POINTER(ctypes.c_float),  # state    [1]
]

def fptr(a):
    a = np.ascontiguousarray(np.asarray(a, dtype=np.float32))
    return a.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), a

# ── parámetros calibrados reales (1797 RPM, OAS rho=0.017, log(Kurt_DE)) ───────

mean    = np.array([0.072861, 0.083779, 1.014880], dtype=np.float32)
inv_cov = np.array([
    [30218.8087, -2450.6339,    53.6315],
    [-2450.6339, 26754.6965,    81.6566],
    [   53.6315,    81.6566,   219.0615],
], dtype=np.float32)
k     = 0.5908
h     = 26.7936
decay = 0.99

mp,  _m = fptr(mean)
icp, _i = fptr(inv_cov.flatten())

# ── referencia double-precision ────────────────────────────────────────────────

def ref_mahal(payload, mean_, inv_cov_):
    d = np.asarray(payload, np.float64) - np.asarray(mean_, np.float64)
    q = float(d @ inv_cov_.astype(np.float64) @ d)
    return math.sqrt(q) if q > 0 else 0.0

def ref_cusum(s, score, k_, h_, decay_):
    s_new = max(0.0, decay_ * s + score - k_)
    return s_new, s_new > h_

# ── generador de secuencias sintéticas variadas ────────────────────────────────
# Cada secuencia i tiene su propia escala de ruido y deriva, derivadas
# determinísticamente de GLOBAL_SEED + i, para cubrir un rango amplio de
# comportamiento (normal, deriva suave, deriva rápida, ruido alto) sin
# depender de datos reales de CWRU.

def make_sequence(seq_idx, rng):
    noise_scale = rng.uniform(0.005, 0.15, size=3).astype(np.float32)
    drift_rate  = rng.choice([0.0, 0.0, 0.0, 0.01, 0.05, 0.2]) * rng.standard_normal(3)
    payloads = np.empty((SEQ_LEN, 3), dtype=np.float32)
    for t in range(SEQ_LEN):
        drift = drift_rate * t
        payloads[t] = (rng.standard_normal(3).astype(np.float32) * noise_scale
                       + mean + drift.astype(np.float32))
    return payloads

# ── correr las 1000 secuencias ─────────────────────────────────────────────────

def run():
    master_rng = np.random.default_rng(GLOBAL_SEED)
    verdict_mismatches = []
    state_mismatches   = []
    n_alarms_total     = 0

    for seq_idx in range(N_SEQUENCES):
        seq_rng  = np.random.default_rng(master_rng.integers(0, 2**63 - 1))
        payloads = make_sequence(seq_idx, seq_rng)

        state = np.zeros(1, dtype=np.float32)
        sp    = state.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
        ref_s = 0.0

        for t in range(SEQ_LEN):
            pp, _p = fptr(payloads[t])
            v_native = int(lib.motorhealthcwru3d_transition(
                pp, mp, icp,
                ctypes.c_float(k), ctypes.c_float(h), ctypes.c_float(decay),
                sp))
            score = ref_mahal(payloads[t], mean, inv_cov)
            ref_s, alarm_ref = ref_cusum(ref_s, score, k, h, decay)
            v_ref = 2 if alarm_ref else 1
            if alarm_ref:
                n_alarms_total += 1

            if v_native != v_ref:
                verdict_mismatches.append(
                    f"seq={seq_idx} t={t} nativo={v_native} ref={v_ref}")

        s_native = float(state[0])
        tol = max(1e-9, RTOL_STATE * abs(ref_s))
        if abs(s_native - ref_s) > tol:
            state_mismatches.append(
                f"seq={seq_idx} estado_final: nativo={s_native:.8f} ref={ref_s:.8f} "
                f"diff_rel={abs(s_native-ref_s)/max(abs(ref_s),1e-12):.2e}")

    print("=" * 64)
    print("diff_test_systematic_3d — 1000 secuencias, semilla fija")
    print("=" * 64)
    print(f"Secuencias           : {N_SEQUENCES} x {SEQ_LEN} ticks "
          f"({N_SEQUENCES * SEQ_LEN} ticks totales)")
    print(f"Semilla global        : {GLOBAL_SEED}")
    print(f"Alarmas (referencia)  : {n_alarms_total}")
    print(f"Divergencias veredicto: {len(verdict_mismatches)}")
    print(f"Divergencias estado final (rtol={RTOL_STATE}): {len(state_mismatches)}")

    if verdict_mismatches:
        print("\nPrimeras divergencias de veredicto:")
        for m in verdict_mismatches[:10]:
            print(" ", m)
    if state_mismatches:
        print("\nPrimeras divergencias de estado final:")
        for m in state_mismatches[:10]:
            print(" ", m)

    ok = not verdict_mismatches and not state_mismatches
    print()
    print(">>> PASA: cero divergencias." if ok else ">>> FALLA: ver divergencias arriba.")
    return ok

if __name__ == "__main__":
    sys.exit(0 if run() else 1)
