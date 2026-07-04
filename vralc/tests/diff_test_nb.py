#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
diff_test_nb.py — Verifica primitivas de vecindad contra referencias Python.

Dominios compilados:
  Consensus     (nb_count, nb_vote, neighborhood max 4)
  SensorFusion  (nb_max, nb_mean, neighborhood max 8)

Referencias:
  nb_count(neighbors)           = len(neighbors)
  nb_vote(neighbors, threshold) = sum(1 for s in neighbors if s >= threshold)
  nb_max(neighbors)             = max(neighbors) si len>0, else -inf
  nb_min(neighbors)             = min(neighbors) si len>0, else +inf
  nb_mean(neighbors)            = sum(neighbors)/len si len>0, else 0.0
"""
import ctypes, pathlib, sys, random, math

SO = pathlib.Path(__file__).parent / "test_nb.so"

def load_lib():
    lib = ctypes.CDLL(str(SO))
    # int8_t consensus_transition(float* payload, float threshold,
    #                              float quorum, float* nb, int32_t nb_n)
    lib.consensus_transition.restype  = ctypes.c_int8
    lib.consensus_transition.argtypes = [
        ctypes.POINTER(ctypes.c_float),
        ctypes.c_float, ctypes.c_float,
        ctypes.POINTER(ctypes.c_float), ctypes.c_int32,
    ]
    # int8_t sensorfusion_transition(float* payload, float lo, float hi,
    #                                float* nb, int32_t nb_n)
    lib.sensorfusion_transition.restype  = ctypes.c_int8
    lib.sensorfusion_transition.argtypes = [
        ctypes.POINTER(ctypes.c_float),
        ctypes.c_float, ctypes.c_float,
        ctypes.POINTER(ctypes.c_float), ctypes.c_int32,
    ]
    return lib

# ── Referencias Python ────────────────────────────────────────────────────────

def ref_consensus(scores, threshold, quorum):
    total = len(scores)
    if total == 0:
        return 1  # NORMAL
    vote = sum(1 for s in scores if s >= threshold)
    return 2 if (vote / total) >= quorum else 1  # 2=ANOMALIA

def ref_fusion(scores, lo, hi):
    if not scores:
        return 1  # NORMAL
    peak = max(scores)
    avg  = sum(scores) / len(scores)
    if peak >= hi:
        return 2  # DERIVA
    if avg >= lo:
        return 1  # NORMAL
    return 2  # DERIVA

# ── Llamadas al .so ───────────────────────────────────────────────────────────

def call_consensus(lib, scores, threshold, quorum):
    payload = (ctypes.c_float * 1)(0.0)
    nb_arr  = (ctypes.c_float * len(scores))(*scores)
    return int(lib.consensus_transition(
        payload, threshold, quorum, nb_arr, ctypes.c_int32(len(scores))))

def call_fusion(lib, scores, lo, hi):
    payload = (ctypes.c_float * 1)(0.0)
    nb_arr  = (ctypes.c_float * len(scores))(*scores)
    return int(lib.sensorfusion_transition(
        payload, lo, hi, nb_arr, ctypes.c_int32(len(scores))))

# ── Suite Consensus (nb_count + nb_vote, max_n=4) ────────────────────────────

CONSENSUS_CASES = [
    ([5.0, 3.0],        4.0, 0.5, "2 vecinos 1/2 >= 0.5 → ANOMALIA"),
    ([5.0, 5.0],        4.0, 0.5, "2 vecinos 2/2 → ANOMALIA"),
    ([1.0, 2.0],        4.0, 0.5, "2 vecinos 0/2 → NORMAL"),
    ([5.0, 1.0, 1.0],   4.0, 0.5, "3 vecinos 1/3 → NORMAL"),
    ([5.0, 5.0, 1.0],   4.0, 0.5, "3 vecinos 2/3 → ANOMALIA"),
    ([4.0],             4.0, 1.0, "1 vecino exacto al umbral → ANOMALIA"),
    ([3.9],             4.0, 1.0, "1 vecino bajo → NORMAL"),
    ([5.0]*3 + [1.0],   4.0, 0.5, "4 vecinos (max_n) 3/4 → ANOMALIA"),
    ([1.0]*4,           4.0, 0.5, "4 vecinos todos bajo → NORMAL"),
    ([9.0, 9.0],        4.0, 0.9, "2 vecinos 2/2 quorum=0.9 → ANOMALIA"),
    ([9.0],             4.0, 0.9, "1 vecino quorum=0.9 → ANOMALIA"),
]

# ── Suite SensorFusion (nb_max + nb_mean, max_n=8) ───────────────────────────

FUSION_CASES = [
    ([3.0, 4.0, 5.0],  2.0, 10.0, "avg=4 >=lo, peak=5 <hi → NORMAL"),
    ([3.0, 4.0, 12.0], 2.0, 10.0, "peak=12 >=hi → DERIVA"),
    ([1.0, 1.0, 1.0],  2.0, 10.0, "avg=1 <lo, peak=1 <hi → DERIVA"),
    ([2.0],            2.0, 10.0, "1 vecino avg=2 >=lo → NORMAL"),
    ([10.0],           2.0, 10.0, "peak=10 >=hi → DERIVA"),
    ([0.5]*8,          2.0, 10.0, "8 vecinos avg=0.5 <lo → DERIVA"),
    ([5.0]*8,          2.0, 10.0, "8 vecinos avg=5 >=lo → NORMAL"),
    ([9.9, 2.0, 2.0],  2.0, 10.0, "peak=9.9 <hi, avg=4.6 >=lo → NORMAL"),
]

def run_suite(name, cases, call_fn, ref_fn, lib):
    fail = 0
    for args in cases:
        scores, *params, desc = args
        expected = ref_fn(scores, *params)
        got      = call_fn(lib, scores, *params)
        status = "OK" if got == expected else "FALLO"
        print(f"  [{status}] {desc}")
        if got != expected:
            fail += 1
            print(f"         scores={scores} params={params}")
            print(f"         esperado={expected} obtenido={got}")
    return fail

def run_random_consensus(lib, n=200, seed=42):
    rng  = random.Random(seed)
    fail = 0
    for _ in range(n):
        k      = rng.randint(1, 4)   # max_n=4
        scores = [rng.uniform(0, 10) for _ in range(k)]
        thr    = rng.uniform(2, 8)
        q      = rng.choice([0.5, 0.6, 0.75, 1.0])
        exp    = ref_consensus(scores, thr, q)
        got    = call_consensus(lib, scores, thr, q)
        if got != exp:
            fail += 1
            print(f"  [FALLO] consenso aleatorio scores={[f'{s:.2f}' for s in scores]} "
                  f"thr={thr:.2f} q={q} exp={exp} got={got}")
    return fail

def run_random_fusion(lib, n=200, seed=42):
    rng  = random.Random(seed + 1)
    fail = 0
    for _ in range(n):
        k      = rng.randint(1, 8)   # max_n=8
        scores = [rng.uniform(0, 15) for _ in range(k)]
        lo     = rng.uniform(1, 5)
        hi     = rng.uniform(8, 14)
        exp    = ref_fusion(scores, lo, hi)
        got    = call_fusion(lib, scores, lo, hi)
        if got != exp:
            fail += 1
            print(f"  [FALLO] fusion aleatoria scores={[f'{s:.2f}' for s in scores]} "
                  f"lo={lo:.2f} hi={hi:.2f} exp={exp} got={got}")
    return fail

if __name__ == "__main__":
    if not SO.exists():
        print(f"ERROR: {SO} no encontrado — compilar primero con --emit-lib")
        sys.exit(1)
    lib  = load_lib()
    fail = 0

    print("=== Consensus (nb_count + nb_vote, max_n=4) ===")
    fail += run_suite("Consensus", CONSENSUS_CASES, call_consensus, ref_consensus, lib)
    print(f"  + 200 aleatorios (seed=42, k<=4)...")
    fail += run_random_consensus(lib)

    print()
    print("=== SensorFusion (nb_max + nb_mean, max_n=8) ===")
    fail += run_suite("SensorFusion", FUSION_CASES, call_fusion, ref_fusion, lib)
    print(f"  + 200 aleatorios (seed=43, k<=8)...")
    fail += run_random_fusion(lib)

    total = len(CONSENSUS_CASES) + len(FUSION_CASES) + 400
    print()
    print(f"Resultado: {total - fail}/{total} OK  ({fail} fallos)")
    sys.exit(0 if fail == 0 else 1)
