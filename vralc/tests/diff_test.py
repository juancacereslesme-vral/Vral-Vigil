#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# -*- coding: utf-8 -*-
"""
Test diferencial vralc: compila test_domain_example.vral a .so y verifica que
domainexample_transition computa Mahalanobis REAL (sqrt(d^T inv_cov d)) y NO
euclidiana. Compara el veredicto del binario nativo contra una referencia
en numpy. Es la prueba de correctitud (no "genera IR" sino "genera IR
CORRECTO").

Firma C: int8_t domainexample_transition(float* payload, float* mean,
                                          float* inv_cov, float delta)
Veredictos: 1=NORMAL, 2=ANOMALIA.
"""
import ctypes, os, subprocess, sys
import numpy as np

HERE = os.path.dirname(__file__)
VRALC = os.path.join(HERE, "..", "src", "compiler.py")
SRC = os.path.join(HERE, "test_domain_example.vral")
SO = os.path.join(HERE, "test_domain_example.so")

# Recompilar la .so desde la fuente
r = subprocess.run([sys.executable, VRALC, SRC, "--emit-lib"],
                   capture_output=True, text=True)
assert r.returncode == 0, "compilacion fallo:\n" + r.stdout + r.stderr
lib = ctypes.CDLL(os.path.abspath(SO))
lib.domainexample_transition.restype = ctypes.c_int8
lib.domainexample_transition.argtypes = [
    ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float),
    ctypes.POINTER(ctypes.c_float), ctypes.c_float,
]

def fptr(a):
    a = np.ascontiguousarray(a, dtype=np.float32)
    return a.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), a

def native_verdict(payload, mean, inv_cov, delta):
    pp, _ = fptr(payload); mp, _ = fptr(mean)
    ip, _ = fptr(inv_cov.reshape(-1))
    return int(lib.domainexample_transition(pp, mp, ip, ctypes.c_float(delta)))

def ref_mahalanobis(payload, mean, inv_cov):
    d = (np.asarray(payload, np.float64) - np.asarray(mean, np.float64))
    quad = float(d @ inv_cov.astype(np.float64) @ d)
    return np.sqrt(quad) if quad > 0 else 0.0

def ref_euclid(payload, mean):
    d = np.asarray(payload, np.float64) - np.asarray(mean, np.float64)
    return float(np.sqrt(d @ d))

np.random.seed(7)
print("=" * 64)
print("Test diferencial vralc — Mahalanobis nativo vs referencia numpy")
print("=" * 64)

# inv_cov = 2*I  -> mahalanobis = sqrt(2)*euclidiana (claramente != euclidiana)
mean = np.zeros(8, np.float32)
inv_cov = (2.0 * np.eye(8)).astype(np.float32)

ok = True
ncase = 0
for _ in range(200):
    payload = np.random.randn(8).astype(np.float32) * np.random.uniform(0.2, 2.0)
    m_score = ref_mahalanobis(payload, mean, inv_cov)
    e_score = ref_euclid(payload, mean)
    if m_score < 1e-3:
        continue
    ncase += 1
    # 1) el veredicto nativo debe seguir el score de MAHALANOBIS:
    v_below = native_verdict(payload, mean, inv_cov, m_score * 0.99)  # score>=delta -> ANOMALIA(2)
    v_above = native_verdict(payload, mean, inv_cov, m_score * 1.01)  # score<delta  -> NORMAL(1)
    if not (v_below == 2 and v_above == 1):
        ok = False
        print("  FALLO mahalanobis: m_score={:.4f} v_below={} v_above={}".format(
            m_score, v_below, v_above))
        break
    # 2) prueba de que NO es euclidiana: con delta entre e_score y m_score,
    #    euclidiana diria NORMAL pero mahalanobis (mayor) dice ANOMALIA.
    if m_score - e_score > 0.05:
        delta_mid = (e_score + m_score) / 2.0
        v = native_verdict(payload, mean, inv_cov, delta_mid)
        if v != 2:  # mahalanobis>delta_mid -> ANOMALIA; si fuera euclidiana daria NORMAL(1)
            ok = False
            print("  FALLO (parece euclidiana): e={:.3f} m={:.3f} delta={:.3f} v={}".format(
                e_score, m_score, delta_mid, v))
            break

print("Casos probados: {}".format(ncase))

# 3) Mahalanobis con correlacion (inv_cov no diagonal) — caso que euclidiana
#    no puede reproducir de ninguna forma.
inv_cov2 = np.array([[3.0 if i == j else (0.8 if abs(i-j) == 1 else 0.0)
                      for j in range(8)] for i in range(8)], np.float32)
payload = np.array([1, -1, 0.5, 0.2, 0, 0, 0, 0], np.float32)
m = ref_mahalanobis(payload, mean, inv_cov2)
v_below = native_verdict(payload, mean, inv_cov2, m * 0.99)
v_above = native_verdict(payload, mean, inv_cov2, m * 1.01)
corr_ok = (v_below == 2 and v_above == 1)
print("Mahalanobis con covarianza correlacionada: m_score={:.4f}  veredictos=({},{})  {}".format(
    m, v_below, v_above, "OK" if corr_ok else "FALLO"))

print("=" * 64)
if ok and corr_ok:
    print(">>> PASA: la .so computa Mahalanobis REAL (usa inv_cov), no euclidiana.")
    sys.exit(0)
else:
    print(">>> FALLA")
    sys.exit(1)
