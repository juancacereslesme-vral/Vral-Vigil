#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
print_calib_params.py — Imprime parámetros calibrados de VIGIL CWRU.

Uso:
  python3 vigil/experiment/print_calib_params.py --data-dir ~/vigil_data
  python3 vigil/experiment/print_calib_params.py --data-dir ~/vigil_data --download
"""
import argparse, math, pathlib, sys, urllib.request
import numpy as np
from scipy.io import loadmat
from scipy.stats import shapiro

WINDOW = 1024
DECAY  = 0.99
N_CAL  = 120
N_HELD = 60
FS     = 12000

CWRU_BASE    = "https://engineering.case.edu/sites/default/files/{n}.mat"
NORMAL_FNUM  = 97
NORMAL_KEY   = "X097"

# ── descarga ──────────────────────────────────────────────────────────────────

def download_mat(file_num: int, dest: pathlib.Path) -> bool:
    url = CWRU_BASE.format(n=file_num)
    for attempt in range(1, 4):
        try:
            print(f"  descargando {url} (intento {attempt})...", end=" ", flush=True)
            urllib.request.urlretrieve(url, dest)
            size = dest.stat().st_size
            if size < 50_000:
                print(f"INCOMPLETO ({size}B)")
                dest.unlink(missing_ok=True)
                continue
            print(f"OK ({size//1024}KB)")
            return True
        except Exception as e:
            print(f"FALLO: {e}")
            dest.unlink(missing_ok=True)
    return False

def ensure_normal_npz(data_dir: pathlib.Path, download: bool) -> pathlib.Path:
    npz = data_dir / "normal.npz"
    if npz.exists():
        return npz
    if not download:
        sys.exit(f"ERROR: {npz} no existe. Pasá --download para descargar.")
    data_dir.mkdir(parents=True, exist_ok=True)
    mat_path = data_dir / f"{NORMAL_FNUM}.mat"
    if not mat_path.exists():
        if not download_mat(NORMAL_FNUM, mat_path):
            sys.exit("ERROR: descarga fallida.")
    mat = loadmat(mat_path)
    de_key = f"{NORMAL_KEY}_DE_time"
    fe_key = f"{NORMAL_KEY}_FE_time"
    if de_key not in mat:
        candidates = [k for k in mat if "DE_time" in k]
        if not candidates:
            sys.exit(f"No DE_time en mat. Claves: {list(mat.keys())}")
        de_key = candidates[0]
    if fe_key not in mat:
        candidates = [k for k in mat if "FE_time" in k]
        fe_key = candidates[0] if candidates else None
    de = mat[de_key].flatten().astype(np.float64).reshape(-1, 1)
    fe = (mat[fe_key].flatten().astype(np.float64).reshape(-1, 1)
          if fe_key and fe_key in mat else de.copy())
    np.savez(npz, DE=de, FE=fe)
    print(f"  guardado {npz}")
    return npz

# ── features ──────────────────────────────────────────────────────────────────

def load_ticks(npz: pathlib.Path) -> np.ndarray:
    d   = np.load(npz)
    de  = d["DE"].flatten()
    fe  = d["FE"].flatten()
    n   = min(len(de), len(fe))
    nt  = n // WINDOW
    de  = de[:nt*WINDOW].reshape(nt, WINDOW)
    fe  = fe[:nt*WINDOW].reshape(nt, WINDOW)
    return np.stack([np.sqrt((de**2).mean(axis=1)),
                     np.sqrt((fe**2).mean(axis=1))], axis=1)

# ── calibración ───────────────────────────────────────────────────────────────

def _oas_cov(X: np.ndarray):
    X   = X.astype(np.float64)
    n, p = X.shape
    Xc  = X - X.mean(axis=0)
    S   = (Xc.T @ Xc) / (n - 1)
    trS  = np.trace(S)
    trS2 = np.trace(S @ S)
    denom = (n + 1 - 2/p) * (trS2 - trS**2 / p)
    if denom < 1e-15:
        return S, np.linalg.inv(S), 0.0
    rho = float(np.clip(((1 - 2/p) * trS2 + trS**2) / denom, 0.0, 1.0))
    mu  = trS / p
    Ss  = (1 - rho) * S + rho * mu * np.eye(p)
    return Ss, np.linalg.inv(Ss), rho

def mahal(x, mean, inv_cov):
    d = x.astype(np.float64) - mean
    return math.sqrt(max(0.0, float(d @ inv_cov @ d)))

def calibrate_cusum(mean, inv_cov, held: np.ndarray):
    scores = np.array([mahal(x, mean, inv_cov) for x in held])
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
    return k, h, float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))

# ── main ──────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="~/vigil_data", type=pathlib.Path)
    ap.add_argument("--download", action="store_true",
                    help="Descarga datos CWRU si no existen")
    args = ap.parse_args()
    data_dir = args.data_dir.expanduser()

    npz = ensure_normal_npz(data_dir, args.download)
    ticks = load_ticks(npz)
    print(f"Normal: {len(ticks)} ticks totales")

    cal  = ticks[:N_CAL]
    held = ticks[N_CAL:N_CAL + N_HELD]
    fpr  = ticks[N_CAL + N_HELD:]
    print(f"  cal={len(cal)}  held={len(held)}  fpr_test={len(fpr)}")

    # normalidad
    for i in range(cal.shape[1]):
        _, p = shapiro(cal[:, i])
        tag  = "WARNING" if p < 0.05 else "ok"
        print(f"  Shapiro-Wilk feature[{i}]: p={p:.4f}  [{tag}]")

    # calibración
    _, inv_cov, rho = _oas_cov(cal)
    mean = cal.mean(axis=0)
    print(f"  OAS rho={rho:.6f}")

    k, h, h_lo, h_hi = calibrate_cusum(mean, inv_cov, held)

    # ── salida formateada ─────────────────────────────────────────────────────
    m0, m1       = float(mean[0]), float(mean[1])
    ic = inv_cov.flatten()
    ic00, ic01, ic10, ic11 = float(ic[0]), float(ic[1]), float(ic[2]), float(ic[3])

    sep = "─" * 62
    print()
    print(sep)
    print("PARÁMETROS CALIBRADOS  VIGIL-CWRU  1797 RPM  W=1024")
    print(sep)
    print(f"  mean      = [{m0:.6f}, {m1:.6f}]")
    print(f"  inv_cov   = [[{ic00:.4f}, {ic01:.4f}],")
    print(f"               [{ic10:.4f}, {ic11:.4f}]]   (row-major: {ic00:.4f} {ic01:.4f} {ic10:.4f} {ic11:.4f})")
    print(f"  k         = {k:.6f}")
    print(f"  h         = {h:.6f}  [95%CI {h_lo:.4f}, {h_hi:.4f}]")
    print(f"  decay     = {DECAY}")
    print(f"  OAS rho   = {rho:.6f}")
    print(sep)

    print()
    print("── C initializer (para bench_cwru.c) ──")
    print(f"  float mean[2]    = {{ {m0:.6f}f, {m1:.6f}f }};")
    print(f"  float inv_cov[4] = {{ {ic00:.4f}f, {ic01:.4f}f, {ic10:.4f}f, {ic11:.4f}f }};")
    print(f"  float k          = {k:.6f}f;")
    print(f"  float h          = {h:.6f}f;")
    print(f"  float decay      = {DECAY}f;")

    print()
    print("── Python dict ──")
    print(f"  mean    = np.array([{m0:.6f}, {m1:.6f}])")
    print(f"  inv_cov = np.array([[{ic00:.4f}, {ic01:.4f}], [{ic10:.4f}, {ic11:.4f}]])")
    print(f"  k, h, decay = {k:.6f}, {h:.6f}, {DECAY}")

    print()
    print("── LaTeX (paper tabla) ──")
    print(f"  k={k:.3f}, h={h:.2f} [95\\%CI {h_lo:.2f},\\,{h_hi:.2f}], OAS $\\rho$={rho:.3f}")

if __name__ == "__main__":
    main()
