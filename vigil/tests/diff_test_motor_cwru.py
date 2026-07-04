#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
diff_test_motor_cwru.py — verifica motor_health_cwru.so (2D) contra referencia Python.

Contrato: para todo payload/mean/inv_cov/delta, la .so computa el mismo resultado
que la referencia numpy (Mahalanobis 2D con inv_cov 2x2 explícita).
"""
import ctypes, pathlib, sys, random, math
import numpy as np

SO = pathlib.Path(__file__).parent.parent / "motor_health_cwru.so"

def load_lib():
    lib = ctypes.CDLL(str(SO))
    lib.motorhealthcwru_transition.restype  = ctypes.c_int8
    lib.motorhealthcwru_transition.argtypes = [
        ctypes.POINTER(ctypes.c_float),   # payload  [2]
        ctypes.POINTER(ctypes.c_float),   # mean     [2]
        ctypes.POINTER(ctypes.c_float),   # inv_cov  [4] fila-mayor 2x2
        ctypes.c_float,                    # delta
    ]
    return lib

def arr(vals):
    return (ctypes.c_float * len(vals))(*[float(v) for v in vals])

def ref_mahal(payload, mean, inv_cov_flat):
    d = np.array(payload, dtype=np.float64) - np.array(mean, dtype=np.float64)
    M = np.array(inv_cov_flat, dtype=np.float64).reshape(2, 2)
    return math.sqrt(max(0.0, float(d @ M @ d)))

def ref_verdict(payload, mean, inv_cov_flat, delta):
    return 2 if ref_mahal(payload, mean, inv_cov_flat) >= delta else 1

def call_so(lib, payload, mean, inv_cov_flat, delta):
    return lib.motorhealthcwru_transition(
        arr(payload), arr(mean), arr(inv_cov_flat), float(delta)
    )

def run_case(lib, label, payload, mean, inv_cov_flat, delta, expected=None):
    got = call_so(lib, payload, mean, inv_cov_flat, delta)
    ref = ref_verdict(payload, mean, inv_cov_flat, delta)
    ok  = (got == ref == expected) if expected is not None else (got == ref)
    if not ok:
        score = ref_mahal(payload, mean, inv_cov_flat)
        print(f"  [FAIL] {label}: got={got} ref={ref} exp={expected} score={score:.4f} delta={delta}")
        return False
    return True

def main():
    lib = load_lib()
    failures = 0
    total = 0

    I2 = [1.0, 0.0, 0.0, 1.0]   # identidad 2x2

    print("=== MotorHealthCWRU: casos deterministas (identidad) ===")
    det_cases = [
        ("payload==mean → NORMAL",
         [0.07, 0.08], [0.07, 0.08], I2, 1.0, 1),
        ("payload+[1,0], delta=1.0 → score=1 = delta → ALERTA",
         [1.07, 0.08], [0.07, 0.08], I2, 1.0, 2),
        ("payload+[0.5,0], delta=1.0 → score=0.5 < delta → NORMAL",
         [0.57, 0.08], [0.07, 0.08], I2, 1.0, 1),
        ("payload+[0,1], delta=0.5 → score=1 > delta → ALERTA",
         [0.07, 1.08], [0.07, 0.08], I2, 0.5, 2),
        ("delta=0 → siempre ALERTA",
         [0.07, 0.08], [0.07, 0.08], I2, 0.0, 2),
        ("delta grande → siempre NORMAL",
         [5.0, 5.0], [0.07, 0.08], I2, 1000.0, 1),
    ]
    for label, payload, mean, inv_cov, delta, expected in det_cases:
        total += 1
        if not run_case(lib, label, payload, mean, inv_cov, delta, expected):
            failures += 1
        else:
            print(f"  [OK] {label}")

    # Covarianza correlacionada 2x2 (de calibración CWRU real)
    print("\n=== Covarianza correlacionada 2x2 (CWRU-like) ===")
    # Varianzas pequeñas típicas de RMS de rodamiento sano
    sigma2 = np.array([[1e-4, 6e-5], [6e-5, 8e-5]], dtype=np.float64)
    inv2   = np.linalg.inv(sigma2).flatten().tolist()
    mean2  = [0.073, 0.084]
    corr_cases = [
        ("sano → NORMAL",
         [0.073, 0.084], 3.0, 1),
        ("vibración ligeramente alta → según score",
         [0.09, 0.084], 5.0, None),   # expected=None: solo chequea .so==ref
        ("fallo IR grande (10x vib) → ALERTA",
         [0.73, 0.84], 2.0, 2),
    ]
    for tup in corr_cases:
        label, payload, delta, expected = tup
        total += 1
        if not run_case(lib, label, payload, mean2, inv2, delta, expected):
            failures += 1
        else:
            print(f"  [OK] {label}")

    # Aleatorios
    print("\n=== Aleatorios (seed=42, seed=99) ===")
    for seed in [42, 99]:
        rng = random.Random(seed)
        count = 0
        for _ in range(200):
            mean = [rng.uniform(0.01, 0.5), rng.uniform(0.01, 0.5)]
            d0   = rng.uniform(10.0, 1000.0)
            d1   = rng.uniform(10.0, 1000.0)
            inv_c = [d0, 0.0, 0.0, d1]
            payload = [mean[i] + rng.gauss(0, 0.1) for i in range(2)]
            delta   = rng.uniform(0.1, 20.0)
            total += 1
            if not run_case(lib, f"rand seed={seed}", payload, mean, inv_c, delta):
                failures += 1
            else:
                count += 1
        print(f"  seed={seed}: {count}/200 OK")

    print(f"\nResultado: {total - failures}/{total} OK  ({failures} fallos)")
    sys.exit(0 if failures == 0 else 1)

if __name__ == "__main__":
    main()
