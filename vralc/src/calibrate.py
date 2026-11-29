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

import argparse, csv, json, math, sys, os, pathlib, datetime, re
import numpy as np
from scipy.stats import shapiro

_MAX_FEATURES = 64   # máx columnas: OAS calcula Σ⁻¹ que crece O(p²) en memoria
_MAX_ROWS = 100_000  # máx filas: previene OOM/DoS con CSVs enormes

# ── Carga de datos ────────────────────────────────────────────────────────────

def _detect_header(path: pathlib.Path) -> bool:
    """Devuelve True si la primera fila parece un header (contiene texto no-numérico)."""
    with open(path, newline="", encoding="utf-8-sig") as f:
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
    with open(path, newline="", encoding="utf-8-sig") as f:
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

# ── Calibración CUSUM por ARL0 objetivo ─────────────────────────────────────
#
# Regla anterior (eliminada): k = media/2 y h = percentil 99.9 de la trayectoria
# CUSUM sobre el held-out, arrancando en S=0. Dos defectos:
#   1) k = media/2 aplica la fórmula estandarizada (k = δ/2 con μ0 = 0) a scores
#      de Mahalanobis, cuya media en control es ≈ √p > 0. El incremento s - k tiene
#      deriva POSITIVA en control y S converge a ≈ (μ0 - k)/(1 - decay), por encima
#      de cualquier h tomado de un tramo corto que arranca en 0.
#   2) h ≈ máximo de esa trayectoria transitoria → ARL0 ≈ longitud del held-out
#      (medido: ARL0 = 64 ticks en CWRU 3D, ~5.5 s a 85 ms/tick).
#
# Regla nueva:
#   k = μ0 + k_sigma·σ0  (μ0, σ0: media y desvío de los scores held-out, fuera de la
#       muestra usada para estimar mean/inv_cov). Deriva negativa en control.
#   h = el menor umbral cuyo ARL0 simulado ≥ objetivo, bajo DOS modelos del score
#       en control, y se toma el mayor (conservador):
#       - empírico: block bootstrap de los scores held-out (conserva autocorrelación)
#       - gaussiano: T² de Hotelling con error de estimación,
#         d² ~ (n+1)(n-1)p / (n(n-p)) · F(p, n-p), con n = n_cal.
#   ARL0 = ticks totales / alarmas sobre cadenas paralelas que se reinician en 0
#   tras cada alarma (estimador de renovación; igual que el reset post-alarma).

_ARL_EVENTS    = 40           # alarmas esperadas por estimación → error relativo ≈ 16 %
_ARL_MAX_DRAWS = 8_000_000    # techo de memoria: matriz float32 de ≤ 32 MB por modelo
_ARL_MIN_STEPS = 2_000        # pasos por cadena: acota el sesgo del arranque en S=0
_ARL_CHAINS    = 4_096
_ARL_SEED      = 2026


class _EmpiricalScores:
    """Block bootstrap de scores observados (conserva la autocorrelación local)."""

    name = "empirical_block_bootstrap"

    def __init__(self, scores: np.ndarray, shift: float = 0.0):
        self.scores = np.asarray(scores, dtype=np.float32) + np.float32(shift)
        n = len(self.scores)
        self.block = max(1, min(n, int(round(n ** (1.0 / 3.0)))))

    def matrix(self, rng, n_steps: int, n_chains: int) -> np.ndarray:
        n, b = len(self.scores), self.block
        n_blocks = -(-n_steps // b)
        starts = rng.integers(0, n - b + 1, size=(n_chains, n_blocks))
        idx = (starts[:, :, None] + np.arange(b)).reshape(n_chains, n_blocks * b)
        return np.ascontiguousarray(self.scores[idx[:, :n_steps]].T)   # (n_steps, n_chains)


class _GaussianScores:
    """Score de Mahalanobis de un punto nuevo bajo normalidad, con error de estimación:
    d² ~ (n+1)(n-1)p / (n(n-p)) · F(p, n-p)  (T² de Hotelling, n = n_cal)."""

    name = "gaussian_hotelling_t2"

    def __init__(self, n_cal: int, p: int):
        self.n, self.p = n_cal, p
        self.c = (n_cal + 1) * (n_cal - 1) * p / (n_cal * (n_cal - p))

    def matrix(self, rng, n_steps: int, n_chains: int) -> np.ndarray:
        f = rng.f(self.p, self.n - self.p, size=(n_steps, n_chains))
        return np.sqrt(self.c * f).astype(np.float32)

    def moments(self, n_samples: int = 200_000) -> tuple[float, float]:
        s = self.matrix(np.random.default_rng(_ARL_SEED), n_samples, 1)
        return float(s.mean()), float(s.std())


def _arl_budget(arl_target: float) -> tuple[int, int]:
    draws    = int(min(_ARL_MAX_DRAWS, max(_ARL_EVENTS * arl_target, _ARL_MIN_STEPS * 64)))
    n_steps  = max(_ARL_MIN_STEPS, -(-draws // _ARL_CHAINS))
    n_chains = max(64, -(-draws // n_steps))
    return n_steps, n_chains


def _scores(sampler, arl_target: float) -> np.ndarray:
    """Matriz fija de scores (n_steps × n_chains): la misma para todo h probado
    (números aleatorios comunes → la búsqueda de h es estable)."""
    n_steps, n_chains = _arl_budget(arl_target)
    return sampler.matrix(np.random.default_rng(_ARL_SEED), n_steps, n_chains)


def _simulate_arl(M: np.ndarray, k: float, h: float, decay: float) -> float:
    """ARL por renovación: ticks totales / alarmas, con reset a 0 tras cada alarma
    (cada cadena arranca en S=0, igual que tras un reset)."""
    n_steps, n_chains = M.shape
    S = np.zeros(n_chains)
    alarms = 0
    for row in M:
        S *= decay
        S += row
        S -= k
        np.maximum(S, 0.0, out=S)
        hit = S > h
        n_hit = int(np.count_nonzero(hit))
        if n_hit:
            alarms += n_hit
            S[hit] = 0.0
    return float("inf") if alarms == 0 else n_steps * n_chains / alarms


def _h_for_arl0(M: np.ndarray, k: float, decay: float, arl_target: float,
                h_start: float) -> tuple[float, float]:
    """Menor h (al ~1 %) con ARL0 simulado ≥ objetivo. Devuelve (h, ARL0 estimado)."""
    lo, hi = 0.0, max(h_start, 1e-6)
    arl_hi = _simulate_arl(M, k, hi, decay)
    for _ in range(60):                      # duplicar hasta cumplir el objetivo
        if arl_hi >= arl_target:
            break
        lo, hi = hi, hi * 2.0
        arl_hi = _simulate_arl(M, k, hi, decay)
    else:
        raise RuntimeError("no se alcanza ARL0={:g}: el CUSUM no es estable en control "
                           "(revisar k_sigma/decay)".format(arl_target))
    while hi - lo > 0.01 * hi:               # bisección hasta ~1 % de h
        mid = 0.5 * (lo + hi)
        arl_mid = _simulate_arl(M, k, mid, decay)
        if arl_mid >= arl_target:
            hi, arl_hi = mid, arl_mid
        else:
            lo = mid
    return hi, arl_hi


# ── Objetivo de falsas alarmas en tiempo ─────────────────────────────────────
# El ARL0 se mide en ticks, pero lo que importa en planta es cada cuánto tiempo
# salta una falsa alarma. Con --tick-period el objetivo se fija en tiempo
# (default: una por semana). Tope 1e6 ticks: con el presupuesto de simulación
# (_ARL_MAX_DRAWS) ya solo se esperan ~8 alarmas simuladas (error ≈ 35 %); más
# allá el h no sería fiable. Para espaciar más las falsas alarmas hay que
# decidir sobre ticks más largos (ventanas más espaciadas).

ARL0_MIN, ARL0_MAX = 100.0, 1e6
DEFAULT_ARL0_TICKS = 1e5
DEFAULT_FALSE_ALARM_EVERY_S = 7 * 86400.0


def parse_duration(text: str) -> float:
    """'7d', '24h', '90m', '45s' o segundos a secas → segundos."""
    m = re.fullmatch(r"\s*([0-9]*\.?[0-9]+)\s*([smhdw]?)\s*", str(text).lower())
    if not m:
        raise ValueError("duración inválida: '{}' (ej: 7d, 24h, 90m, 3600)".format(text))
    mult = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}[m.group(2)]
    return float(m.group(1)) * mult


def _fmt_duration(seconds: float) -> str:
    for unit, size in (("días", 86400), ("h", 3600), ("min", 60)):
        if seconds >= size:
            return "{:.3g} {}".format(seconds / size, unit)
    return "{:.3g} s".format(seconds)


def resolve_arl0(arl0=None, false_alarm_every_s=None, tick_period=None):
    """(arl0_ticks, fuente, nota). Fuentes: 'arl0' (explícito),
    'false_alarm_every' (tiempo explícito), 'default_interval' (una por semana,
    con tick_period) y 'default_ticks' (1e5 ticks, sin tick_period).
    ValueError si el pedido explícito no se puede calibrar."""
    if arl0 is not None and false_alarm_every_s is not None:
        raise ValueError("indica el ARL0 en ticks o el intervalo entre falsas alarmas, no ambos")
    if arl0 is not None:
        if not ARL0_MIN <= arl0 <= ARL0_MAX:
            raise ValueError("arl0 debe estar en [100, 1e6] ticks")
        return float(arl0), "arl0", None
    if false_alarm_every_s is not None:
        if not tick_period:
            raise ValueError("el intervalo entre falsas alarmas requiere tick_period (segundos por tick)")
        a = false_alarm_every_s / tick_period
        if a < ARL0_MIN:
            raise ValueError("una falsa alarma cada {} son {:.3g} ticks: el mínimo es 100".format(
                _fmt_duration(false_alarm_every_s), a))
        if a > ARL0_MAX:
            raise ValueError(
                "una falsa alarma cada {} con ticks de {:g} s son {:.3g} ticks; se puede calibrar "
                "hasta 1e6 ticks (una cada {}). Decide sobre ticks más largos o pide un intervalo "
                "menor".format(_fmt_duration(false_alarm_every_s), tick_period, a,
                               _fmt_duration(ARL0_MAX * tick_period)))
        return a, "false_alarm_every", None
    if tick_period:
        a = DEFAULT_FALSE_ALARM_EVERY_S / tick_period
        if a > ARL0_MAX:
            return ARL0_MAX, "default_interval", (
                "el objetivo por defecto (una falsa alarma por semana) son {:.3g} ticks de {:g} s; "
                "se usa el máximo calibrable, 1e6 ticks: una cada {}. Para espaciarlas más, decide "
                "sobre ticks más largos".format(a, tick_period, _fmt_duration(ARL0_MAX * tick_period)))
        return max(a, ARL0_MIN), "default_interval", None
    return DEFAULT_ARL0_TICKS, "default_ticks", (
        "objetivo en ticks (1e5) porque no se indicó tick_period; con tick_period se fija en "
        "tiempo (por defecto, una falsa alarma por semana)")


def _round_arl(v: float):
    """ARL para JSON: inf no es JSON válido → None (= ninguna alarma en la simulación)."""
    return None if math.isinf(v) else round(float(v), 1)


def _calibrate_cusum(held_scores: np.ndarray, decay: float, n_cal: int, p: int,
                     arl0_target: float, k_sigma: float) -> dict:
    """k y h para un ARL0 objetivo. Ver el comentario de cabecera de esta sección."""
    mu0, sd0 = float(held_scores.mean()), float(held_scores.std(ddof=1))
    samplers = [_EmpiricalScores(held_scores)]
    k = mu0 + k_sigma * sd0
    if n_cal > p + 1:
        gauss = _GaussianScores(n_cal, p)
        g_mu, g_sd = gauss.moments()
        k = max(k, g_mu + k_sigma * g_sd)    # deriva negativa bajo ambos modelos
        samplers.append(gauss)
    k = max(k, 1e-6)

    per_model = {}
    for smp in samplers:
        M = _scores(smp, arl0_target)
        h_m, arl_m = _h_for_arl0(M, k, decay, arl0_target, h_start=max(sd0, 1e-3))
        per_model[smp.name] = {"h": h_m, "arl0": arl_m, "_M": M}
    h = max(v["h"] for v in per_model.values())
    # ARL0 de cada modelo con el h final (el modelo que no fijó h queda por encima)
    for v in per_model.values():
        v["arl0_at_h"] = _simulate_arl(v.pop("_M"), k, h, decay)

    # ARL1 orientativo: score medio desplazado δ = 2·k_sigma·σ0 (el cambio de diseño de k)
    delta = 2.0 * k_sigma * sd0
    M1 = _EmpiricalScores(held_scores, shift=delta).matrix(
        np.random.default_rng(_ARL_SEED + 1), _ARL_MIN_STEPS, 256)
    arl1 = _simulate_arl(M1, k, h, decay)

    n_steps, n_chains = _arl_budget(arl0_target)
    expected_events = n_steps * n_chains / arl0_target

    return {
        "k": k, "h": h,
        "in_control_score": {"mean": mu0, "std": sd0},
        "block_length": samplers[0].block,
        "per_model": per_model,
        "arl1_design_shift": {"delta": delta, "arl1": arl1},
        "arl0_rel_error": 1.0 / math.sqrt(max(expected_events, 1.0)),
    }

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

    # Calibrar CUSUM (k, h) sobre held: h para un ARL0 objetivo
    k_sigma     = float(getattr(args, "k_sigma", 0.5))
    tick_period = getattr(args, "tick_period", None)
    try:
        arl0_target, arl0_source, arl0_note = resolve_arl0(
            getattr(args, "arl0", None), getattr(args, "false_alarm_every_s", None), tick_period)
    except ValueError as e:
        print("calibrate: {}".format(e), file=sys.stderr)
        return 1
    if arl0_note:
        print("calibrate: nota — {}".format(arl0_note))
    if len(held) < 50:
        print("calibrate: advertencia — held-out de {} ticks; el ARL0 empírico se apoya "
              "en pocos datos (se recomiendan ≥50)".format(len(held)))
    scores = np.array([_mahal(x, mean, inv_cov) for x in held])
    try:
        cus = _calibrate_cusum(scores, args.decay, len(cal), n_feat, arl0_target, k_sigma)
    except RuntimeError as e:
        print("calibrate: {}".format(e), file=sys.stderr)
        sys.exit(1)
    k, h = cus["k"], cus["h"]
    print("k={:.4f}  h={:.4f}  decay={}  (ARL0 objetivo={:g} ticks)".format(
        k, h, args.decay, arl0_target))
    for name, v in cus["per_model"].items():
        print("  ARL0[{}] con h final ~ {:.4g} ticks".format(name, v["arl0_at_h"]))
    print("  ARL1 (score medio +{:.3g}) ~ {:.3g} ticks".format(
        cus["arl1_design_shift"]["delta"], cus["arl1_design_shift"]["arl1"]))
    if tick_period:
        print("  Objetivo: una falsa alarma cada ~{} en operación normal (~{:.3g} por día)".format(
            _fmt_duration(arl0_target * tick_period), 86400.0 / (arl0_target * tick_period)))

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
            "cusum": {
                "method":       "arl0_target",
                "k_sigma":      k_sigma,
                "in_control_score": {kk: round(vv, 6) for kk, vv in cus["in_control_score"].items()},
                "arl0_target":  arl0_target,
                "arl0_source":  arl0_source,
                "arl0_note":    arl0_note,
                "arl0_estimate": {name: _round_arl(v["arl0_at_h"])
                                  for name, v in cus["per_model"].items()},
                "h_by_model":   {name: round(v["h"], 6) for name, v in cus["per_model"].items()},
                "arl0_rel_error": round(cus["arl0_rel_error"], 3),
                "block_length": cus["block_length"],
                "arl1_design_shift": {
                    "delta": round(cus["arl1_design_shift"]["delta"], 6),
                    "arl1":  _round_arl(cus["arl1_design_shift"]["arl1"]),
                },
                "mean_hours_between_false_alarms": (
                    round(arl0_target * tick_period / 3600.0, 3) if tick_period else None),
                "false_alarms_per_day": (
                    round(86400.0 / (arl0_target * tick_period), 4) if tick_period else None),
            },
            "fpr_test":    fpr_result,
        },
        "c_snippet": _make_snippet(args.domain, model, n_feat),
    }

    out_path = pathlib.Path(args.output)
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\nModelo → {}".format(out_path))
    print("\nSnippet C:")
    print(out["c_snippet"])
    return 0

# ── CLI ───────────────────────────────────────────────────────────────────────

def _safe_stdio():
    """Consolas Windows (cp1252): un carácter no representable, como '→', hacía
    fallar el print con UnicodeEncodeError. Se reemplaza en vez de fallar."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

def main():
    _safe_stdio()
    p = argparse.ArgumentParser(
        description="Calibra un modelo VRAL desde datos de operación normal.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Ejemplos:
  python3 calibrate.py sensores.csv --output modelo.json
  python3 calibrate.py vibr.csv --features RMS_X RMS_Y Kurt --domain MotorSalud
  python3 calibrate.py datos.csv --cal-frac 0.7 --held-frac 0.2 --decay 0.95
  python3 calibrate.py vibr.csv --tick-period 10 --false-alarm-every 30d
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
    p.add_argument("--tick-period", type=float, default=None,
                   help="Segundos por tick. Con él, el objetivo de falsas alarmas se fija en tiempo "
                        "(por defecto, una por semana)")
    p.add_argument("--false-alarm-every", default=None, metavar="DURACIÓN",
                   help="Una falsa alarma cada DURACIÓN en operación normal (ej: 7d, 24h, 90m; "
                        "requiere --tick-period)")
    p.add_argument("--arl0",     type=float, default=None,
                   help="Alternativa en ticks: ARL0 objetivo en [100, 1e6] (default sin "
                        "--tick-period: 1e5)")
    p.add_argument("--k-sigma",  type=float, default=0.5,    help="k = media + k_sigma·desvío del score en control (default: 0.5)")
    args = p.parse_args()

    if not 0.0 <= args.k_sigma <= 5.0:
        print("calibrate: --k-sigma debe estar en [0, 5]", file=sys.stderr)
        sys.exit(1)
    if args.tick_period is not None and not args.tick_period > 0:
        print("calibrate: --tick-period debe ser > 0", file=sys.stderr)
        sys.exit(1)
    try:
        args.false_alarm_every_s = (parse_duration(args.false_alarm_every)
                                    if args.false_alarm_every is not None else None)
        resolve_arl0(args.arl0, args.false_alarm_every_s, args.tick_period)
    except ValueError as e:
        print("calibrate: {}".format(e), file=sys.stderr)
        sys.exit(1)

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
