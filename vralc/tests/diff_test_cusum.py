#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# -*- coding: utf-8 -*-
"""
Test diferencial vralc — CUSUM incremental con ESTADO threaded (Opción B-i).

Compila test_domain_example_cusum.vral a .so y verifica que
domainexamplecusum_transition:
  1. Computa el score Mahalanobis REAL (igual que el path A3).
  2. Acumula la CUSUM incremental con la fórmula EXACTA de referencia:
       s' = max(0, s + (score - ref - k))   ; ANOMALIA si s' > h
  3. THREADEA el estado: el float* de estado se re-escribe en cada llamada
     (write-through) y persiste entre eventos — sin global oculto, sin alloc.

Es la prueba de que el estado del lenguaje es fiel al CUSUM de referencia,
no una versión inventada. Firma C:
  int8_t domainexamplecusum_transition(float* payload, float* mean, float* inv_cov,
                                        float ref, float k, float h, float* state)
Veredictos: 1=NORMAL, 2=ANOMALIA.
"""
import ctypes, os, subprocess, sys
import numpy as np

HERE = os.path.dirname(__file__)
VRALC = os.path.join(HERE, "..", "src", "compiler.py")
SRC = os.path.join(HERE, "test_domain_example_cusum.vral")
SO = os.path.join(HERE, "test_domain_example_cusum.so")

r = subprocess.run([sys.executable, VRALC, SRC, "--emit-lib"],
                   capture_output=True, text=True)
assert r.returncode == 0, "compilacion fallo:\n" + r.stdout + r.stderr
lib = ctypes.CDLL(os.path.abspath(SO))
lib.domainexamplecusum_transition.restype = ctypes.c_int8
lib.domainexamplecusum_transition.argtypes = [
    ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float),
    ctypes.POINTER(ctypes.c_float), ctypes.c_float, ctypes.c_float,
    ctypes.c_float, ctypes.c_float, ctypes.POINTER(ctypes.c_float),
]

def fptr(a):
    a = np.ascontiguousarray(a, dtype=np.float32)
    return a.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), a

def ref_mahalanobis(payload, mean, inv_cov):
    d = (np.asarray(payload, np.float64) - np.asarray(mean, np.float64))
    quad = float(d @ inv_cov.astype(np.float64) @ d)
    return np.sqrt(quad) if quad > 0 else 0.0

# CUSUM incremental con factor de olvido (leaky). decay=1.0 recupera EXACTAMENTE
# la recurrencia probada de cusum_score:
#   s_pos = max(0, decay*s_pos + (score - score_referencia - drift_permitido))
# (x*1.0 == x exacto en IEEE-754, así que decay=1.0 es la referencia bit a bit.)
def ref_cusum_step(s, score, ref, k, decay):
    return max(0.0, decay * s + (score - ref - k))

print("=" * 64)
print("Test diferencial vralc — CUSUM incremental con estado threaded")
print("=" * 64)

mean = np.zeros(8, np.float32)
inv_cov = (2.0 * np.eye(8)).astype(np.float32)   # score = sqrt(2)*||payload||
ref = 1.0
k = 0.3
h = 5.0                                          # umbral CUSUM

mp, _m = fptr(mean)
ip, _i = fptr(inv_cov.reshape(-1))

def run_traj(decay):
    """Corre 300 pasos con un factor de olvido `decay` y verifica que el estado
    nativo y el veredicto siguen la recurrencia leaky de referencia. Devuelve
    (ok, thread_ok, n_anom)."""
    np.random.seed(11)
    state = np.zeros(1, dtype=np.float32)
    sp = state.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
    ok = True
    ref_s = 0.0
    n_anom = 0
    n_steps = 300
    for t in range(n_steps):
        drift = 0.0 if t < 150 else 1.2 * ((t - 150) / 150.0)
        payload = (np.random.randn(8).astype(np.float32) * 0.15) + drift
        pp, _p = fptr(payload)
        v_native = int(lib.domainexamplecusum_transition(
            pp, mp, ip, ctypes.c_float(ref), ctypes.c_float(k),
            ctypes.c_float(h), ctypes.c_float(decay), sp))
        s_native = float(state[0])   # estado DESPUÉS de la llamada (write-through)
        score = ref_mahalanobis(payload, mean, inv_cov)
        ref_s = ref_cusum_step(ref_s, score, ref, k, decay)
        v_ref = 2 if ref_s > h else 1
        if v_ref == 2:
            n_anom += 1
        if abs(s_native - ref_s) > 1e-3 * max(1.0, abs(ref_s)):
            ok = False
            print("  [decay={}] FALLO estado t={}: nativo={:.5f} ref={:.5f}".format(
                decay, t, s_native, ref_s))
            break
        if v_native != v_ref:
            ok = False
            print("  [decay={}] FALLO veredicto t={}: nativo={} ref={} (s={:.4f} h={})".format(
                decay, t, v_native, v_ref, ref_s, h))
            break
    # estado threadea: reset a 0 reinicia la CUSUM (decay no afecta el primer paso)
    state[0] = 0.0
    payload = np.full(8, 10.0, np.float32)
    pp, _p = fptr(payload)
    lib.domainexamplecusum_transition(pp, mp, ip, ctypes.c_float(ref), ctypes.c_float(k),
                              ctypes.c_float(h), ctypes.c_float(decay), sp)
    s_after_one = float(state[0])
    score1 = ref_mahalanobis(payload, mean, inv_cov)
    thread_ok = abs(s_after_one - ref_cusum_step(0.0, score1, ref, k, decay)) < 1e-2
    print("[decay={:.2f}] pasos:300 anomalías_ref:{} threading(reset→1):"
          " s_nativo={:.4f} esperado={:.4f}  {}".format(
              decay, n_anom, s_after_one, ref_cusum_step(0.0, score1, ref, k, decay),
              "OK" if thread_ok else "FALLO"))
    return ok, thread_ok, n_anom

# decay=1.0 reproduce EXACTAMENTE cusum_score probado (gate#2 intacto, x*1==x);
# decay=0.95 ejerce el factor de olvido leaky (== referencia leaky de numpy).
all_ok = True
for decay in (1.0, 0.95):
    ok, thread_ok, n_anom = run_traj(decay)
    if decay == 1.0:
        assert n_anom > 0, "trayectoria decay=1.0 no disparó — no ejerce el umbral"
    all_ok = all_ok and ok and thread_ok

print("=" * 64)
if all_ok:
    print(">>> PASA: CUSUM leaky nativa == referencia; decay=1.0 == recurrencia probada "
          "(gate#2 intacto), decay=0.95 leaky fiel, estado threaded.")
    sys.exit(0)
else:
    print(">>> FALLA")
    sys.exit(1)
