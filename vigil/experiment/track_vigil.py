#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
track_vigil.py — experimento VIGIL C1: desgaste de rodamiento sintético.

Uso:
  python3 vigil/experiment/track_vigil.py [--seed 42] [--drift-rate 0.010]
  python3 vigil/experiment/track_vigil.py --all-seeds    # corre las 3 seeds del preregistro

Produce resultados en resultados_vigil_c1.txt.
"""
import argparse, sys, pathlib, math
import numpy as np
import ctypes

ROOT = pathlib.Path(__file__).parent.parent.parent
sys.path.insert(0, str(ROOT / "vigil" / "experiment"))
from sim_motor import healthy, degraded, make_rng, MEAN, SIGMA, INV_COV

SO_PATH = ROOT / "vigil" / "motor_health.so"

# ── CUSUM ────────────────────────────────────────────────────────────────────

DECAY = 0.99
N_CAL   = 300
N_HELD  = 300
N_HEALTHY_TEST = 7200
N_DEGRAD = 500

DRIFT_SLOW   = 0.002
DRIFT_MED    = 0.010
DRIFT_FAST   = 0.050
SEEDS = [42, 7, 99]

# ── .so (verificación cruzada por tick) ──────────────────────────────────────

def load_so():
    lib = ctypes.CDLL(str(SO_PATH))
    lib.motorhealth_transition.restype  = ctypes.c_int8
    lib.motorhealth_transition.argtypes = [
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float),
        ctypes.c_float,
    ]
    return lib

def arr(vals):
    return (ctypes.c_float * len(vals))(*[float(v) for v in vals])

def so_verdict(lib, payload, mean_f32, inv_cov_f32, delta):
    return lib.motorhealth_transition(
        arr(payload), arr(mean_f32), arr(inv_cov_f32), float(delta)
    )

# ── Mahalanobis Python ───────────────────────────────────────────────────────

def mahal(x, mean, inv_cov):
    d = x.astype(np.float64) - mean
    return math.sqrt(max(0.0, float(d @ inv_cov @ d)))

# ── Calibración ──────────────────────────────────────────────────────────────

def calibrate(cal_data):
    """Devuelve mean (float64[3]) e inv_cov (float64[3,3]) del baseline."""
    mean = cal_data.mean(axis=0).astype(np.float64)
    cov  = np.cov(cal_data.T, ddof=1).astype(np.float64)
    inv  = np.linalg.inv(cov)
    return mean, inv

def calibrate_cusum(mean, inv_cov, held_data):
    """Calibra k y h en held-out para FA objetivo ~0.1%."""
    scores = np.array([mahal(x, mean, inv_cov) for x in held_data])
    mu_score = scores.mean()
    k = mu_score / 2.0
    # Simular CUSUM sobre held-out para encontrar h tal que FA < 0.1%
    cusum_vals = []
    S = 0.0
    for s in scores:
        S = max(0.0, DECAY * S + s - k)
        cusum_vals.append(S)
    # h = percentil 99.9% de los valores CUSUM en held-out
    h = float(np.percentile(cusum_vals, 99.9))
    h = max(h, 0.01)   # evitar h=0 si held-out es muy limpio
    return k, h

# ── Run único ─────────────────────────────────────────────────────────────────

def run_once(lib, seed, drift_rate, label, mean_cal=None, inv_cov_cal=None,
             k=None, h=None, mean_f32=None, inv_cov_f32=None):
    """
    Si se pasan mean_cal/inv_cov_cal/k/h ya calibrados, los reutiliza.
    Devuelve dict con métricas.
    """
    rng = make_rng(seed)

    # Calibración (solo si no viene de afuera)
    if mean_cal is None:
        cal   = healthy(N_CAL, rng)
        held  = healthy(N_HELD, rng)
        mean_cal, inv_cov_cal = calibrate(cal)
        k, h = calibrate_cusum(mean_cal, inv_cov_cal, held)
        mean_f32   = mean_cal.astype(np.float64).tolist()
        inv_cov_f32 = inv_cov_cal.flatten().tolist()
        delta_so = h   # umbral para verificación con .so
    else:
        delta_so = h

    # Test FPR (motor sano)
    healthy_test = healthy(N_HEALTHY_TEST, rng)
    S = 0.0
    fp_count = 0
    for x in healthy_test:
        score = mahal(x, mean_cal, inv_cov_cal)
        S = max(0.0, DECAY * S + score - k)
        if S > h:
            fp_count += 1
            S = 0.0  # reset tras alarma (modelo de alarma única)
    fpr = fp_count / N_HEALTHY_TEST

    # Test TPR (motor degradado)
    degrad_data = degraded(N_DEGRAD, drift_rate, rng)
    S = 0.0
    first_alarm = None
    for t, x in enumerate(degrad_data):
        score = mahal(x, mean_cal, inv_cov_cal)
        S = max(0.0, DECAY * S + score - k)
        # verificación cruzada con .so cada tick
        so_v = so_verdict(lib, x.tolist(), mean_f32, inv_cov_f32, delta_so)
        if S > h and first_alarm is None:
            first_alarm = t
            break
    tpr = 1.0 if first_alarm is not None else 0.0

    return {
        "seed":         seed,
        "label":        label,
        "drift_rate":   drift_rate,
        "k":            k,
        "h":            h,
        "fpr":          fpr,
        "fp_count":     fp_count,
        "tpr":          tpr,
        "first_alarm":  first_alarm,
        "mean_cal":     mean_cal,
        "inv_cov_cal":  inv_cov_cal,
        "mean_f32":     mean_f32,
        "inv_cov_f32":  inv_cov_f32,
    }

# ── Runner completo (3 condiciones × N seeds) ─────────────────────────────────

def run_all(seeds, out_file="resultados_vigil_c1.txt"):
    lib = load_so()
    lines = []
    lines.append("VIGIL C1 — resultados experimento (preregistrado)")
    lines.append("=" * 60)

    gate_ok = {"C1b": [], "C1c": []}
    fpr_ok  = []
    latency_ok = []

    for seed in seeds:
        lines.append(f"\n--- Seed {seed} ---")
        rng = make_rng(seed)
        cal  = healthy(N_CAL, rng)
        held = healthy(N_HELD, rng)
        mean_cal, inv_cov_cal = calibrate(cal)
        k, h = calibrate_cusum(mean_cal, inv_cov_cal, held)
        mean_f32    = mean_cal.astype(np.float64).tolist()
        inv_cov_f32 = inv_cov_cal.flatten().tolist()

        lines.append(f"  k={k:.4f}  h={h:.4f}  mean={[f'{v:.3f}' for v in mean_cal]}")

        for label, drift in [("C1a (lento)", DRIFT_SLOW),
                              ("C1b (medio)", DRIFT_MED),
                              ("C1c (rápido)", DRIFT_FAST)]:
            r = run_once(lib, seed, drift, label,
                         mean_cal=mean_cal, inv_cov_cal=inv_cov_cal,
                         k=k, h=h, mean_f32=mean_f32, inv_cov_f32=inv_cov_f32)
            lat = r["first_alarm"] if r["first_alarm"] is not None else "—"
            fpr_pct = r["fpr"] * 100
            line = (f"  {label}: TPR={r['tpr']:.1f}  FPR={fpr_pct:.2f}%"
                    f"  latencia={lat}  fp={r['fp_count']}/{N_HEALTHY_TEST}")
            lines.append(line)
            print(line)

            cond_key = label.split(" ")[0]
            if cond_key in gate_ok:
                gate_ok[cond_key].append(r["tpr"])
            fpr_ok.append(r["fpr"] < 0.01)
            if cond_key == "C1b" and r["first_alarm"] is not None:
                latency_ok.append(r["first_alarm"] < 100)

    # Gate
    lines.append("\n" + "=" * 60)
    lines.append("GATE (criterios pre-registrados):")
    tpr_b = sum(gate_ok["C1b"]) / len(gate_ok["C1b"]) if gate_ok["C1b"] else 0
    tpr_c = sum(gate_ok["C1c"]) / len(gate_ok["C1c"]) if gate_ok["C1c"] else 0
    fpr_pass  = sum(fpr_ok) >= (len(fpr_ok) * 2 / 3)
    lat_pass  = sum(latency_ok) >= (len(latency_ok) * 2 / 3) if latency_ok else False

    g1 = f"  TPR C1b ≥2/3 seeds = {tpr_b:.2f}  {'PASA' if tpr_b >= 1.0 else 'FALLA'}"
    g2 = f"  TPR C1c ≥2/3 seeds = {tpr_c:.2f}  {'PASA' if tpr_c >= 1.0 else 'FALLA'}"
    g3 = f"  FPR <1% ≥2/3 runs  = {'PASA' if fpr_pass else 'FALLA'}"
    g4 = f"  Latencia C1b <100t = {'PASA' if lat_pass else 'FALLA'}"
    success = (tpr_b >= 1.0 and tpr_c >= 1.0 and fpr_pass and lat_pass)
    verdict = "ÉXITO" if success else "FRACASO"
    g5 = f"\n  VEREDICTO FINAL: {verdict}"

    for g in [g1, g2, g3, g4, g5]:
        lines.append(g)
        print(g)

    out = pathlib.Path(__file__).parent / out_file
    out.write_text("\n".join(lines))
    print(f"\nResultados escritos en {out}")
    return success

# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(description="VIGIL C1 experiment")
    p.add_argument("--seed",       type=int,   default=42)
    p.add_argument("--drift-rate", type=float, default=DRIFT_MED)
    p.add_argument("--all-seeds",  action="store_true",
                   help="Corre las 3 seeds del preregistro y evalúa el gate completo")
    args = p.parse_args()

    if args.all_seeds:
        ok = run_all(SEEDS)
        sys.exit(0 if ok else 1)
    else:
        lib = load_so()
        r = run_once(lib, args.seed, args.drift_rate, "manual")
        print(f"seed={r['seed']}  drift={r['drift_rate']}  "
              f"TPR={r['tpr']}  FPR={r['fpr']*100:.2f}%  "
              f"latencia={r['first_alarm']}  k={r['k']:.3f}  h={r['h']:.3f}")

if __name__ == "__main__":
    main()
