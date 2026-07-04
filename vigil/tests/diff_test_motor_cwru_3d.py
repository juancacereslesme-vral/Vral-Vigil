#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
diff_test_motor_cwru_3d.py — Verifica que el dominio CWRU 3D (RMS_DE, RMS_FE, Kurt_DE)
produce la misma secuencia que la referencia NumPy double-precision.

Tests:
  1. Score Mahalanobis 3D nativo == referencia (±1e-4 rel)
  2. Estado CUSUM nativo == recurrencia leaky de referencia (±1e-3 rel)
  3. Veredicto nativo == veredicto de referencia (exacto)
  4. Threading: reset explícito relanza CUSUM desde cero
  5. Coherence: next[0] > 0.0 (mismo predicado que 2D)
"""
import ctypes, os, subprocess, sys, math
import numpy as np

HERE  = os.path.dirname(os.path.abspath(__file__))
ROOT  = os.path.join(HERE, "..", "..")
VRALC = os.path.join(ROOT, "vralc", "src", "compiler.py")
SRC   = os.path.join(ROOT, "vigil", "motor_health_cwru_3d.vral")
SO    = os.path.join(ROOT, "vigil", "motor_health_cwru_3d.so")

r = subprocess.run([sys.executable, VRALC, SRC, "--emit-lib"],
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
lib.motorhealthcwru3d_coherence.restype  = ctypes.c_int32
lib.motorhealthcwru3d_coherence.argtypes = [
    ctypes.POINTER(ctypes.c_float),  # prev [3]
    ctypes.POINTER(ctypes.c_float),  # next [3]
]

def fptr(a):
    a = np.ascontiguousarray(np.asarray(a, dtype=np.float32))
    return a.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), a

# ── referencia ───────────────────────────────────────────────────────────────

def ref_mahal(payload, mean, inv_cov):
    d   = np.asarray(payload, np.float64) - np.asarray(mean, np.float64)
    q   = float(d @ inv_cov.astype(np.float64) @ d)
    return math.sqrt(q) if q > 0 else 0.0

def ref_cusum(s, score, k, h, decay):
    s_new = max(0.0, decay * s + score - k)
    return s_new, s_new > h

# ── parámetros de prueba 3D ──────────────────────────────────────────────────

np.random.seed(42)
mean    = np.array([0.05, 0.03, 3.1], dtype=np.float32)   # RMS_DE, RMS_FE, Kurt_DE
# inv_cov 3x3 diagonal bien condicionada
inv_cov = np.diag([20.0, 15.0, 5.0]).astype(np.float32)
k       = 0.5
h       = 4.0
decay   = 0.99

mp,  _m = fptr(mean)
icp, _i = fptr(inv_cov.flatten())

def run_scenario(n_ticks, drift_start, drift_rate, decay_val, seed, label):
    np.random.seed(seed)
    state = np.zeros(1, dtype=np.float32)
    sp = state.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
    ref_s   = 0.0
    failures = []
    n_alarm  = 0

    for t in range(n_ticks):
        drift = 0.0 if t < drift_start else drift_rate * (t - drift_start)
        payload = (np.random.randn(3).astype(np.float32) * np.array([0.05, 0.04, 0.3], np.float32)
                   + mean + np.float32(drift))
        pp, _p = fptr(payload)

        v_native = int(lib.motorhealthcwru3d_transition(
            pp, mp, icp,
            ctypes.c_float(k), ctypes.c_float(h), ctypes.c_float(decay_val),
            sp))
        s_native = float(state[0])

        score = ref_mahal(payload, mean, inv_cov)
        ref_s, alarm_ref = ref_cusum(ref_s, score, k, h, decay_val)
        v_ref = 2 if alarm_ref else 1

        if alarm_ref:
            n_alarm += 1

        tol = max(1e-5, 1e-3 * abs(ref_s))
        if abs(s_native - ref_s) > tol:
            failures.append(f"  t={t} estado: nativo={s_native:.5f} ref={ref_s:.5f}")

        if v_native != v_ref:
            failures.append(f"  t={t} veredicto: nativo={v_native} ref={v_ref}")

        if alarm_ref:
            state[0] = 0.0
            ref_s    = 0.0

    ok = len(failures) == 0
    print(f"  {label}: {n_ticks} ticks, {n_alarm} alarmas — {'OK' if ok else f'FALLO ({len(failures)} errores)'}")
    if failures:
        for f in failures[:3]:
            print(f)
    return ok

# ── score Mahalanobis 3D ─────────────────────────────────────────────────────

def test_score_accuracy():
    state = np.zeros(1, dtype=np.float32)
    sp = state.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
    np.random.seed(99)
    failures = []
    for _ in range(50):
        payload = np.random.randn(3).astype(np.float32) * np.array([0.1, 0.08, 0.5], np.float32) + mean
        pp, _p = fptr(payload)
        state[0] = 0.0
        lib.motorhealthcwru3d_transition(pp, mp, icp,
            ctypes.c_float(0.0), ctypes.c_float(1e9), ctypes.c_float(0.0), sp)
        s_native  = float(state[0])
        score_ref = ref_mahal(payload, mean, inv_cov)
        tol = max(1e-5, 1e-4 * score_ref)
        if abs(s_native - score_ref) > tol:
            failures.append(f"nativo={s_native:.6f} ref={score_ref:.6f}")
    ok = len(failures) == 0
    print(f"  score Mahalanobis 3D (50 payloads): {'OK' if ok else f'FALLO ({len(failures)} errores)'}")
    if failures:
        for f in failures[:3]:
            print(f"    {f}")
    return ok

# ── threading ────────────────────────────────────────────────────────────────

def test_threading():
    state = np.zeros(1, dtype=np.float32)
    sp = state.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
    payload_big = np.array([5.0, 5.0, 20.0], dtype=np.float32)
    pp, _p = fptr(payload_big)
    lib.motorhealthcwru3d_transition(pp, mp, icp,
        ctypes.c_float(k), ctypes.c_float(h), ctypes.c_float(decay), sp)
    s_after_big = float(state[0])
    state[0] = 0.0
    payload_norm = np.array([0.05, 0.03, 3.1], dtype=np.float32)
    pp2, _p2 = fptr(payload_norm)
    lib.motorhealthcwru3d_transition(pp2, mp, icp,
        ctypes.c_float(k), ctypes.c_float(h), ctypes.c_float(decay), sp)
    s_after_reset = float(state[0])
    score_norm = ref_mahal(payload_norm, mean, inv_cov)
    s_expected, _ = ref_cusum(0.0, score_norm, k, h, decay)
    ok = abs(s_after_reset - s_expected) < 1e-4
    print(f"  threading reset: s_big={s_after_big:.3f} → reset → s={s_after_reset:.5f} "
          f"esperado={s_expected:.5f} {'OK' if ok else 'FALLO'}")
    return ok

# ── coherence ────────────────────────────────────────────────────────────────

def test_coherence():
    cases = [
        ([0.05, 0.03, 3.1], [0.07, 0.04, 3.2],  1, "normal → normal (ok)"),
        ([0.05, 0.03, 3.1], [0.0,  0.04, 3.2],  0, "next[0]=0.0 → sensor cero (falla)"),
        ([0.05, 0.03, 3.1], [-0.01, 0.04, 3.2], 0, "next[0]<0   → imposible para RMS (falla)"),
        ([0.0,  0.0,  0.0], [0.07, 0.04, 3.1],  1, "prev=0, next>0 (prev no importa)"),
        ([0.05, 0.03, 3.1], [1e-7, 0.04, 3.1],  1, "next[0] muy pequeño pero >0 (ok)"),
    ]
    failures = []
    for prev, nxt, expected, desc in cases:
        pp, _p = fptr(prev)
        np_, _n = fptr(nxt)
        got = int(lib.motorhealthcwru3d_coherence(pp, np_))
        if got != expected:
            failures.append(f"  {desc}: esperado={expected} nativo={got}")
    ok = len(failures) == 0
    print(f"  coherence (5 casos): {'OK' if ok else f'FALLO ({len(failures)} errores)'}")
    for f in failures:
        print(f)
    return ok

# ── ejecutar ─────────────────────────────────────────────────────────────────

print("=" * 64)
print("diff_test_motor_cwru_3d — Mahalanobis 3D + CUSUM stateful")
print("=" * 64)
print("Escenarios:")

results = [
    run_scenario(200, 999, 0.0,  decay, 7,   "sin deriva  (decay=0.99)"),
    run_scenario(200, 100, 0.05, decay, 13,  "deriva suave (decay=0.99)"),
    run_scenario(200, 80,  0.10, decay, 21,  "deriva media (decay=0.99)"),
    run_scenario(200, 60,  0.15, 1.00,  37,  "deriva rápida (decay=1.0) "),
]
print()
ok_score     = test_score_accuracy()
ok_thread    = test_threading()
ok_coherence = test_coherence()

all_ok = all(results) and ok_score and ok_thread and ok_coherence
print()
print("=" * 64)
if all_ok:
    print(">>> PASA: Mahalanobis 3D + CUSUM stateful + coherence == referencia.")
    sys.exit(0)
else:
    print(">>> FALLA")
    sys.exit(1)
