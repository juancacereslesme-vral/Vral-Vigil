#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
diff_test_motor.py — verifica motor_health.so contra referencia Python.

Contrato: para todo payload/mean/inv_cov/delta, la .so computa el mismo
resultado que la referencia numpy (Mahalanobis real con inv_cov explícita).
Falla ruidosamente ante cualquier divergencia.
"""
import ctypes, pathlib, sys, random, math
import numpy as np

SO = pathlib.Path(__file__).parent.parent / "motor_health.so"

def load_lib():
    lib = ctypes.CDLL(str(SO))
    # int8_t motorhealth_transition(float* payload, float* mean, float* inv_cov, float delta)
    lib.motorhealth_transition.restype  = ctypes.c_int8
    lib.motorhealth_transition.argtypes = [
        ctypes.POINTER(ctypes.c_float),   # payload  [3]
        ctypes.POINTER(ctypes.c_float),   # mean     [3]
        ctypes.POINTER(ctypes.c_float),   # inv_cov  [9] fila-mayor 3x3
        ctypes.c_float,                    # delta
    ]
    return lib

def arr(vals):
    return (ctypes.c_float * len(vals))(*[float(v) for v in vals])

# Referencia Python: distancia Mahalanobis = sqrt((x-mu)^T inv_cov (x-mu))
def ref_mahal(payload, mean, inv_cov_flat):
    d = np.array(payload, dtype=np.float64) - np.array(mean, dtype=np.float64)
    M = np.array(inv_cov_flat, dtype=np.float64).reshape(3, 3)
    val = d @ M @ d
    return math.sqrt(max(0.0, val))

def ref_verdict(payload, mean, inv_cov_flat, delta):
    score = ref_mahal(payload, mean, inv_cov_flat)
    return 2 if score >= delta else 1   # 2=ALERTA, 1=NORMAL

def call_so(lib, payload, mean, inv_cov_flat, delta):
    return lib.motorhealth_transition(
        arr(payload), arr(mean), arr(inv_cov_flat), float(delta)
    )

def identity_inv_cov():
    M = [0.0] * 9
    M[0] = M[4] = M[8] = 1.0
    return M

def run_case(lib, label, payload, mean, inv_cov_flat, delta, expected=None):
    got = call_so(lib, payload, mean, inv_cov_flat, delta)
    ref = ref_verdict(payload, mean, inv_cov_flat, delta)
    if expected is not None:
        ok = (got == ref == expected)
    else:
        ok = (got == ref)
    status = "OK" if ok else "FAIL"
    if not ok:
        score = ref_mahal(payload, mean, inv_cov_flat)
        print(f"  [{status}] {label}: got={got} ref={ref} expected={expected} score={score:.4f} delta={delta}")
        return False
    return True

def main():
    lib = load_lib()
    failures = 0
    total = 0

    print("=== MotorHealth: casos deterministas ===")

    I = identity_inv_cov()

    # Casos con covarianza identidad (Mahalanobis = Euclidea)
    det_cases = [
        # (label, payload, mean, inv_cov, delta, expected)
        ("payload==mean → score=0 → NORMAL",
         [0.5, 10.0, 65.0], [0.5, 10.0, 65.0], I, 1.0, 1),
        ("payload=mean+[1,0,0], delta=1.0 → score=1 = delta → ALERTA",
         [1.5, 10.0, 65.0], [0.5, 10.0, 65.0], I, 1.0, 2),
        ("payload=mean+[0.5,0,0], delta=1.0 → score=0.5 < delta → NORMAL",
         [1.0, 10.0, 65.0], [0.5, 10.0, 65.0], I, 1.0, 1),
        ("payload=mean+[2,0,0], delta=1.0 → score=2 > delta → ALERTA",
         [2.5, 10.0, 65.0], [0.5, 10.0, 65.0], I, 1.0, 2),
        ("desviación en corriente, delta=0.5 → ALERTA",
         [0.5, 10.6, 65.0], [0.5, 10.0, 65.0], I, 0.5, 2),
        ("desviación en temperatura, delta=2.0 → NORMAL",
         [0.5, 10.0, 66.5], [0.5, 10.0, 65.0], I, 2.0, 1),
        ("desviación en temperatura, delta=1.0 → ALERTA",
         [0.5, 10.0, 66.5], [0.5, 10.0, 65.0], I, 1.0, 2),
        ("delta=0 → siempre ALERTA (score>=0)",
         [0.5, 10.0, 65.0], [0.5, 10.0, 65.0], I, 0.0, 2),
        ("delta muy grande → siempre NORMAL",
         [2.0, 15.0, 80.0], [0.5, 10.0, 65.0], I, 100.0, 1),
        ("desviación diagonal corr: todos los features suben",
         [0.6, 10.3, 66.2], [0.5, 10.0, 65.0], I, 0.5, 2),
    ]

    for label, payload, mean, inv_cov, delta, expected in det_cases:
        total += 1
        if not run_case(lib, label, payload, mean, inv_cov, delta, expected):
            failures += 1
        else:
            print(f"  [OK] {label}")

    # Casos con covarianza correlacionada realista (motor sano)
    # Σ = [[0.0025, 0.006, 0.06],[0.006, 0.09, 0.30],[0.06, 0.30, 4.0]]
    sigma = np.array([[0.0025, 0.006, 0.06],
                      [0.006,  0.09,  0.30],
                      [0.06,   0.30,  4.0 ]], dtype=np.float64)
    inv_s = np.linalg.inv(sigma)
    inv_s_flat = inv_s.flatten().tolist()
    mean_motor = [0.5, 10.0, 65.0]

    print("\n=== Covarianza correlacionada (motor realista) ===")
    corr_cases = [
        ("baseline sano → NORMAL",
         [0.5, 10.0, 65.0], 3.0, 1),
        ("vibración +2σ → ALERTA",
         [0.5 + 2*0.05, 10.0, 65.0], 2.0, 2),
        ("temperatura +1σ, corriente +0.5σ → score=1.25 < delta=2.5 → NORMAL",
         [0.5, 10.15, 67.0], 2.5, 1),
        ("pequeña desviación correlacionada → NORMAL",
         [0.51, 10.04, 65.1], 3.0, 1),
        ("degradación típica: vib+30%, tmp+3°C, cur+0.5A → score=3.1 < delta=4.0 → NORMAL",
         [0.65, 10.5, 68.0], 4.0, 1),
    ]
    for label, payload, delta, expected in corr_cases:
        total += 1
        if not run_case(lib, label, payload, mean_motor, inv_s_flat, delta, expected):
            failures += 1
        else:
            print(f"  [OK] {label}")

    # Aleatorios: 400 casos, 2 seeds
    print("\n=== Aleatorios (seed=42, seed=99) ===")
    for seed in [42, 99]:
        rng = random.Random(seed)
        count = 0
        for _ in range(200):
            mean = [rng.uniform(0.1, 2.0), rng.uniform(5.0, 20.0), rng.uniform(40.0, 90.0)]
            # inv_cov diagonal aleatoria (definida positiva garantizada)
            d0 = rng.uniform(50.0, 500.0)
            d1 = rng.uniform(5.0,  50.0)
            d2 = rng.uniform(0.05, 2.0)
            inv_c = [d0,0,0, 0,d1,0, 0,0,d2]
            payload = [mean[i] + rng.gauss(0, 1.0) for i in range(3)]
            delta = rng.uniform(0.1, 10.0)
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
