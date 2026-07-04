#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
calibrate.py — Calibración de modelo VRAL desde datos de operación normal.

_MAX_FEATURES: cota dura de columnas (previene OOM por covariance matrix O(p²)).

Uso:
    python3 vralc/src/calibrate.py datos.csv --output modelo.json
    python3 vralc/src/calibrate.py datos.csv --features RMS_DE RMS_FE logKurt --decay 0.99
    python3 vralc/src/calibrate.py datos.csv --cal-frac 0.6 --held-frac 0.3

El CSV debe tener una fila por tick y una columna por feature.
La primera fila puede ser header con nombres de features (se detecta auto).

Salida: modelo.json con mean, inv_cov, k, h, decay + diagnósticos + snippet C.
"""

import argparse, csv, json, math, sys, os, pathlib, datetime
import numpy as np
from scipy.stats import shapiro

_MAX_FEATURES = 64   # máx columnas: OAS calcula Σ⁻¹ que crece O(p²) en memoria
_MAX_ROWS = 100_000  # máx filas: previene OOM/DoS con CSVs enormes

# ── Carga de datos ────────────────────────────────────────────────────────────

def _detect_header(path: pathlib.Path) -> bool:
    """Devuelve True si la primera fila parece un header (contiene texto no-numérico)."""
    with open(path, newline="") as f:
        row = next(csv.reader(f), [])
    for cell in row:
        try:
            float(cell.strip())
        except ValueError:
            return True
    return False

def load_csv(path: pathlib.Path) -> tuple[np.ndarray, list[str]]:
    """Carga CSV → (array n_ticks x n_features, lista de nombres de feature)."""
    has_header = _detect_header(path)
    rows = []
    names = []
    with open(path, newline="") as f:
        reader = csv.reader(f)
        for i, row in enumerate(reader):
            if i == 0 and has_header:
                names = [c.strip() for c in row]
                continue
            try:
                rows.append([float(c.strip()) for c in row if c.strip()])
            except ValueError as e:
                print("calibrate: fila {}: {}".format(i + 1, e), file=sys.stderr)
                sys.exit(1)
    if not rows:
        print("calibrate: CSV vacío o sin datos numéricos", file=sys.stderr)
        sys.exit(1)
    data = np.array(rows, dtype=np.float64)
    if data.shape[0] > _MAX_ROWS:
        print("calibrate: demasiadas filas ({}) — máx {}".format(
            data.shape[0], _MAX_ROWS), file=sys.stderr)
        sys.exit(1)
    if data.shape[1] > _MAX_FEATURES:
        print("calibrate: demasiadas columnas ({}) — máx {}".format(
            data.shape[1], _MAX_FEATURES), file=sys.stderr)
        sys.exit(1)
    if not np.isfinite(data).all():
        print("calibrate: CSV contiene NaN o Inf — verificar el preprocesado", file=sys.stderr)
        sys.exit(1)
    if not names:
        names = ["feat_{}".format(i) for i in range(data.shape[1])]
    return data, names

# ── Estadística de calibración ────────────────────────────────────────────────

def _oas_cov(X: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """Oracle Approximating Shrinkage para estimación robusta de Σ⁻¹."""
    n, p = X.shape
    Xc   = X - X.mean(axis=0)
    S    = (Xc.T @ Xc) / (n - 1)
    trS  = np.trace(S)
    trS2 = np.trace(S @ S)
    denom = (n + 1 - 2/p) * (trS2 - trS**2 / p)
    if denom < 1e-15:
        return S, np.linalg.inv(S), 0.0
    rho = float(np.clip(((1 - 2/p) * trS2 + trS**2) / denom, 0.0, 1.0))
    Ss  = (1 - rho) * S + rho * (trS / p) * np.eye(p)
    return Ss, np.linalg.inv(Ss), rho

def _mahal(x: np.ndarray, mean: np.ndarray, inv_cov: np.ndarray) -> float:
    d = x - mean
    return math.sqrt(max(0.0, float(d @ inv_cov @ d)))

def _shapiro(data: np.ndarray, names: list[str]) -> list[dict]:
    results = []
    for i, name in enumerate(names):
        col = data[:, i]
        n   = len(col)
        if n > 5000:
            rng = np.random.default_rng(0)
            col = rng.choice(col, size=5000, replace=False)
        _, p = shapiro(col)
        results.append({"feature": name, "p": round(float(p), 4), "ok": bool(p >= 0.05)})
    return results

def _calibrate_cusum(scores: np.ndarray, decay: float) -> tuple[float, float, float, float]:
    k    = float(scores.mean() / 2.0)
    S, vals = 0.0, []
    for s in scores:
        S = max(0.0, decay * S + s - k)
        vals.append(S)
    h = max(float(np.percentile(vals, 99.9)), 1e-6)
    rng  = np.random.default_rng(0)
    bs   = [float(np.percentile(rng.choice(vals, size=len(vals), replace=True), 99.9))
            for _ in range(2000)]
    return k, h, float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))

def _eval_fpr(data: np.ndarray, mean: np.ndarray, inv_cov: np.ndarray,
              k: float, h: float, decay: float) -> tuple[int, int]:
    S, fp = 0.0, 0
    for x in data:
        score = _mahal(x, mean, inv_cov)
        S     = max(0.0, decay * S + score - k)
        if S > h:
            fp += 1
            S   = 0.0   # reset post-alarma (como en el .so)
    return fp, len(data)

# ── Snippet C ────────────────────────────────────────────────────────────────

def _c_array(vals: list, name: str, decimals: int = 6) -> str:
    fmt   = "{{:.{}f}}f".format(decimals)
    inner = ", ".join(fmt.format(v) for v in vals)
    return "float {}[] = {{{}}};".format(name, inner)

def _make_snippet(domain_name: str, model: dict, n: int) -> str:
    dname = domain_name.lower()
    lines = [
        "/* --- Ejemplo de uso en C (incluir {}.h) --- */".format(dname),
        _c_array(model["mean"],    "mean",    6),
        _c_array(model["inv_cov"], "inv_cov", 4),
        "float k     = {:.6f}f;".format(model["k"]),
        "float h     = {:.6f}f;".format(model["h"]),
        "float decay = {:.4f}f;".format(model["decay"]),
        "float state = 0.0f;  /* inicializar una vez; reutilizar entre ticks */",
        "",
        "/* En el loop de muestreo: */",
        "float payload[{}] = {{ /* tus features aqui */ }};".format(n),
        "int8_t verdict = {}_transition(payload, mean, inv_cov, k, h, decay, &state);".format(dname),
        "/* verdict == 1 → {}  |  verdict == 2 → {} */".format(
            model.get("verdict_1", "NORMAL"), model.get("verdict_2", "ALERTA")),
    ]
    return "\n".join(lines)

# ── Runner principal ──────────────────────────────────────────────────────────

def calibrate(args):
    path = pathlib.Path(args.data)
    if not path.exists():
        print("calibrate: archivo no encontrado: {}".format(path), file=sys.stderr)
        sys.exit(1)

    data, names = load_csv(path)
    n_ticks, n_feat = data.shape

    # Sobreescribir nombres si el usuario los pasó explícitamente
    if args.features:
        if len(args.features) != n_feat:
            print("calibrate: --features da {} nombres pero el CSV tiene {} columnas".format(
                len(args.features), n_feat), file=sys.stderr)
            sys.exit(1)
        names = args.features

    print("Datos: {} ticks × {} features  ({})".format(n_ticks, n_feat, path.name))

    if n_ticks < 30:
        print("calibrate: advertencia — solo {} ticks; se recomiendan ≥200 para calibración robusta".format(n_ticks))
    if n_feat < 2:
        print("calibrate: error — se requieren ≥2 features", file=sys.stderr)
        sys.exit(1)

    # Split cal / held / fpr-test
    n_cal  = max(10, int(n_ticks * args.cal_frac))
    n_held = max(5,  int(n_ticks * args.held_frac))
    if n_cal + n_held > n_ticks:
        n_held = max(5, n_ticks - n_cal)
    cal      = data[:n_cal]
    held     = data[n_cal:n_cal + n_held]
    fpr_data = data[n_cal + n_held:]

    print("  cal={} held={} fpr_test={}".format(len(cal), len(held), len(fpr_data)))

    # Normalidad (Shapiro-Wilk)
    sw = _shapiro(cal, names)
    print("Normalidad (Shapiro-Wilk sobre cal):")
    for r in sw:
        tag = "ok" if r["ok"] else "WARNING marginal (p={})".format(r["p"])
        print("  {} p={:.4f} [{}]".format(r["feature"], r["p"], tag))

    # Covarianza: OAS (default) o MCD robusto
    robust = getattr(args, "robust", False)
    if robust:
        try:
            from sklearn.covariance import MinCovDet
        except ImportError:
            print("calibrate: --robust requiere scikit-learn (pip install scikit-learn)", file=sys.stderr)
            sys.exit(1)
        if len(cal) < 3 * n_feat:
            print("calibrate: advertencia — MCD requiere ≥3*n_feat muestras en cal; usando OAS", file=sys.stderr)
            robust = False
    if robust:
        mcd = MinCovDet(random_state=0).fit(cal)
        mean    = mcd.location_
        inv_cov = np.linalg.inv(mcd.covariance_)
        rho     = float("nan")
        estimator = "MCD"
        print("MCD robusto  support_fraction={:.3f}".format(mcd.support_.mean()))
    else:
        _, inv_cov, rho = _oas_cov(cal)
        mean = cal.mean(axis=0)
        estimator = "OAS"
        print("OAS shrinkage rho={:.4f}".format(rho))

    # Calibrar CUSUM (k, h) sobre held
    scores = np.array([_mahal(x, mean, inv_cov) for x in held])
    k, h, h_lo, h_hi = _calibrate_cusum(scores, args.decay)
    print("k={:.4f}  h={:.4f} [95%CI {:.4f},{:.4f}]  decay={}".format(
        k, h, h_lo, h_hi, args.decay))

    # FPR test (si hay datos)
    fpr_result = None
    if len(fpr_data) > 0:
        fp, n_fpr = _eval_fpr(fpr_data, mean, inv_cov, k, h, args.decay)
        fpr = fp / n_fpr
        tag = "PASA" if fpr < 0.05 else "FALLA"
        fpr_result = {"false_alarms": fp, "n_ticks": n_fpr, "fpr": round(fpr, 4)}
        print("FPR test: {}/{} ({:.2f}%)  [{}]".format(fp, n_fpr, fpr * 100, tag))
    else:
        print("FPR test: sin datos suficientes (aumentar el dataset)")

    # Ensamblar modelo
    model = {
        "mean":     [round(float(v), 8) for v in mean],
        "inv_cov":  [round(float(v), 4) for v in inv_cov.flatten()],
        "k":        round(float(k), 6),
        "h":        round(float(h), 6),
        "decay":    args.decay,
        "verdict_1": args.verdict1,
        "verdict_2": args.verdict2,
    }

    out = {
        "domain":      args.domain,
        "source_data": str(path.resolve()),
        "calibrated_at": datetime.datetime.utcnow().isoformat() + "Z",
        "n_features":  n_feat,
        "feature_names": names,
        "split": {"n_cal": len(cal), "n_held": len(held), "n_fpr_test": len(fpr_data)},
        "model": model,
        "diagnostics": {
            "estimator":   estimator,
            "oas_rho":     round(rho, 4) if not math.isnan(rho) else None,
            "shapiro_wilk": sw,
            "h_ci_95":     [round(h_lo, 4), round(h_hi, 4)],
            "fpr_test":    fpr_result,
        },
        "c_snippet": _make_snippet(args.domain, model, n_feat),
    }

    out_path = pathlib.Path(args.output)
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False))
    print("\nModelo → {}".format(out_path))
    print("\nSnippet C:")
    print(out["c_snippet"])
    return 0

# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(
        description="Calibra un modelo VRAL desde datos de operación normal.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Ejemplos:
  python3 calibrate.py sensores.csv --output modelo.json
  python3 calibrate.py vibr.csv --features RMS_X RMS_Y Kurt --domain MotorSalud
  python3 calibrate.py datos.csv --cal-frac 0.7 --held-frac 0.2 --decay 0.95
        """)
    p.add_argument("data",          help="CSV con una fila por tick, una columna por feature")
    p.add_argument("--output",  "-o", default="modelo.json", help="Archivo JSON de salida (default: modelo.json)")
    p.add_argument("--domain",        default="MiDominio",   help="Nombre del dominio VRAL (default: MiDominio)")
    p.add_argument("--features", nargs="+",                  help="Nombres de features (override del header CSV)")
    p.add_argument("--decay",    type=float, default=0.99,   help="Factor de olvido CUSUM (default: 0.99)")
    p.add_argument("--cal-frac", type=float, default=0.60,   help="Fracción para calibración (default: 0.60)")
    p.add_argument("--held-frac",type=float, default=0.25,   help="Fracción para held-out CUSUM (default: 0.25)")
    p.add_argument("--verdict1",       default="NORMAL",     help="Nombre del veredicto 1 (default: NORMAL)")
    p.add_argument("--verdict2",       default="ALERTA",     help="Nombre del veredicto 2 (default: ALERTA)")
    p.add_argument("--robust", action="store_true",          help="Usar MCD en vez de OAS (tolera ~30%% datos contaminados; requiere scikit-learn)")
    args = p.parse_args()

    if not 0.1 <= args.cal_frac <= 0.8:
        print("calibrate: --cal-frac debe estar en [0.1, 0.8]", file=sys.stderr)
        sys.exit(1)
    if not 0.05 <= args.held_frac <= 0.5:
        print("calibrate: --held-frac debe estar en [0.05, 0.5]", file=sys.stderr)
        sys.exit(1)
    if not 0.5 <= args.decay < 1.0:
        print("calibrate: --decay debe estar en [0.5, 1.0)", file=sys.stderr)
        sys.exit(1)

    sys.exit(calibrate(args))

if __name__ == "__main__":
    main()
