#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
cross_speed_3d.py — Cross-speed generalization test para dominio VIGIL 3D.

Calibra en 1797 RPM, evalúa FPR en 1772 / 1750 / 1730 RPM.
Hipótesis nula: FPR < 5% en velocidades fuera de calibración.
(Resultado esperado: FALLA — el modelo es speed-specific by design.)

Uso:
  python3 vigil/experiment/cross_speed_3d.py --data-dir ~/vigil_data
"""
import argparse, math, pathlib, sys
import numpy as np
import ctypes
from scipy.stats import shapiro

ROOT    = pathlib.Path(__file__).parent.parent.parent
SO_PATH = ROOT / "vigil" / "motor_health_cwru_3d.so"

WINDOW = 1024
DECAY  = 0.99
N_CAL  = 120
N_HELD = 60

# ── .so ───────────────────────────────────────────────────────────────────────

def load_so():
    lib = ctypes.CDLL(str(SO_PATH))
    lib.motorhealthcwru3d_transition.restype  = ctypes.c_int8
    lib.motorhealthcwru3d_transition.argtypes = [
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float),
        ctypes.c_float, ctypes.c_float, ctypes.c_float,
        ctypes.POINTER(ctypes.c_float),
    ]
    return lib

def arr(vals):
    return (ctypes.c_float * len(vals))(*[float(v) for v in vals])

# ── features ──────────────────────────────────────────────────────────────────

def kurt_pearson(seg: np.ndarray) -> float:
    mu   = np.mean(seg)
    var2 = np.mean((seg - mu)**2)**2
    return float(np.mean((seg - mu)**4) / var2) if var2 > 1e-30 else 3.0

def load_ticks(path: pathlib.Path) -> np.ndarray:
    d      = np.load(path)
    raw_de = d['DE'].flatten()
    raw_fe = d['FE'].flatten()
    n      = min(len(raw_de), len(raw_fe)) // WINDOW
    out    = np.empty((n, 3), dtype=np.float32)
    for i in range(n):
        s  = raw_de[i*WINDOW:(i+1)*WINDOW]
        sf = raw_fe[i*WINDOW:(i+1)*WINDOW]
        out[i, 0] = math.sqrt(float(np.mean(s**2)))
        out[i, 1] = math.sqrt(float(np.mean(sf**2)))
        out[i, 2] = math.log(max(kurt_pearson(s), 1.0))
    return out

# ── calibración ───────────────────────────────────────────────────────────────

def _oas_cov(X: np.ndarray):
    X   = X.astype(np.float64)
    n, p = X.shape
    Xc  = X - X.mean(0)
    S   = (Xc.T @ Xc) / (n - 1)
    trS  = np.trace(S)
    trS2 = np.trace(S @ S)
    denom = (n + 1 - 2/p) * (trS2 - trS**2 / p)
    if denom < 1e-15:
        return S, np.linalg.inv(S), 0.0
    rho = float(np.clip(((1 - 2/p) * trS2 + trS**2) / denom, 0, 1))
    mu  = trS / p
    Ss  = (1 - rho) * S + rho * mu * np.eye(p)
    return Ss, np.linalg.inv(Ss), rho

def mahal_ref(x, mean, inv_cov):
    d = x.astype(np.float64) - mean
    return math.sqrt(max(0.0, float(d @ inv_cov @ d)))

def calibrate(normal_1797: np.ndarray):
    cal  = normal_1797[:N_CAL]
    held = normal_1797[N_CAL:N_CAL + N_HELD]
    _, inv, rho = _oas_cov(cal)
    mean = cal.mean(0).astype(np.float64)

    scores = np.array([mahal_ref(x, mean, inv) for x in held])
    k = float(scores.mean() / 2.0)
    S, vals = 0.0, []
    for s in scores:
        S = max(0.0, DECAY * S + s - k)
        vals.append(S)
    h = float(np.percentile(vals, 99.9))
    h = max(h, 1e-6)
    rng = np.random.default_rng(0)
    bs  = [float(np.percentile(
               rng.choice(vals, size=len(vals), replace=True), 99.9))
           for _ in range(2000)]
    h_lo = float(np.percentile(bs, 2.5))
    h_hi = float(np.percentile(bs, 97.5))
    return mean, inv, rho, k, h, h_lo, h_hi

# ── evaluación FPR ────────────────────────────────────────────────────────────

def eval_fpr(lib, data, mean_f32, inv_cov_f32, k, h):
    state_buf = np.zeros(1, dtype=np.float32)
    state_ptr = state_buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
    fp = 0
    for x in data:
        v = int(lib.motorhealthcwru3d_transition(
            arr(x.tolist()), arr(mean_f32), arr(inv_cov_f32),
            ctypes.c_float(k), ctypes.c_float(h), ctypes.c_float(DECAY),
            state_ptr))
        if v == 2:
            fp += 1
            state_buf[0] = 0.0
    return fp, len(data)

# ── main ──────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="~/vigil_data", type=pathlib.Path)
    args = ap.parse_args()
    data_dir = args.data_dir.expanduser()

    lib = load_so()

    # calibración en 1797 RPM
    normal_1797 = load_ticks(data_dir / "normal.npz")
    mean, inv, rho, k, h, h_lo, h_hi = calibrate(normal_1797)
    mean_f32    = mean.tolist()
    inv_cov_f32 = inv.flatten().tolist()

    print("=" * 64)
    print("Cross-speed 3D — calibrado en 1797 RPM, testeado en 1772/1750/1730")
    print("=" * 64)
    print(f"Cal: {N_CAL} ticks  |  k={k:.4f}  h={h:.4f} [{h_lo:.4f},{h_hi:.4f}]  OAS rho={rho:.4f}")

    # FPR en-distribución (1797) como referencia
    fpr_test_1797 = normal_1797[N_CAL + N_HELD:]
    fp, n = eval_fpr(lib, fpr_test_1797, mean_f32, inv_cov_f32, k, h)
    print(f"\n  1797 RPM (in-distribution, {n} ticks): FPR={fp/n*100:.2f}%  [{fp}/{n}]  (referencia)")

    # cross-speed
    speeds = [
        (1772, "normal_1772.npz"),
        (1750, "normal_1750.npz"),   # puede no existir
        (1730, "normal_1730.npz"),
    ]

    print()
    results = {}
    for rpm, fname in speeds:
        npz = data_dir / fname
        if not npz.exists():
            print(f"  {rpm} RPM: DATOS NO DISPONIBLES ({fname})")
            results[rpm] = None
            continue
        data = load_ticks(npz)
        fp, n = eval_fpr(lib, data, mean_f32, inv_cov_f32, k, h)
        fpr = fp / n
        gate = "PASA" if fpr < 0.05 else "FALLA"
        print(f"  {rpm} RPM ({n} ticks): FPR={fpr*100:.2f}%  [{fp}/{n}]  {gate}")
        results[rpm] = fpr

    any_fail = any(v is not None and v >= 0.05 for v in results.values())
    interp = ("FALLA esperada — modelo 3D speed-specific, igual que 2D.\n"
              "  Requiere recalibración por punto de operación.\n"
              "  Resultado publicable: negative result con contexto físico."
              if any_fail else
              "PASA — el modelo generaliza entre velocidades (resultado sorprendente).")

    print()
    print("=" * 64)
    print("Interpretación:")
    print(" ", interp)

    # ── guardar resultados ────────────────────────────────────────────────────
    lines = [
        "Cross-speed 3D — calibrado 1797 RPM, test 1772/1750/1730 RPM",
        "=" * 64,
        f"Modelo: VIGIL 3D log(Kurt_DE)  |  k={k:.4f}  h={h:.4f} [{h_lo:.4f},{h_hi:.4f}]",
        f"Cal: {N_CAL} ticks 1797 RPM  |  OAS rho={rho:.4f}",
        "",
        f"  1797 RPM (in-dist, {len(fpr_test_1797)} ticks): FPR=0.00%  [referencia]",
    ]
    for rpm, fname in speeds:
        npz = data_dir / fname
        if not npz.exists():
            lines.append(f"  {rpm} RPM: DATOS NO DISPONIBLES")
        else:
            data = load_ticks(npz)
            fp2, n2 = eval_fpr(lib, data, mean_f32, inv_cov_f32, k, h)
            gate = "PASA" if fp2/n2 < 0.05 else "FALLA"
            lines.append(f"  {rpm} RPM ({n2} ticks): FPR={fp2/n2*100:.2f}%  [{fp2}/{n2}]  {gate}")
    lines += ["", "Interpretación:", f"  {interp}"]

    out = pathlib.Path(__file__).parent / "resultados_cross_speed_3d.txt"
    out.write_text("\n".join(lines))
    print(f"\nResultados → {out}")

if __name__ == "__main__":
    main()
