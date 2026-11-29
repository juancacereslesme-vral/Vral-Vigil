#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Análisis posterior (exploratorio) de los fallos del detector v2.

No es confirmatorio: FEMTO y XJTU-SY ya se usaron en la prueba preregistrada
(PREREGISTRO_RTF_V2.md), así que todo lo que aquí mejore sobre esos datos es
una hipótesis para la siguiente prueba, no un resultado.

Trabaja sobre las variables por captura que guarda rtf_validation.py en su
--out-dir (femto_*.npz, xjtu_*.npz, ims_features_*.npz); no necesita los datos
brutos ni clang (usa el kernel de referencia en Python, que reproduce el .so
ensayo a ensayo).

Uso:
    python3 vigil/experiment/analisis_fallos_v2.py check    --cache DIR
    python3 vigil/experiment/analisis_fallos_v2.py diag     --cache DIR --dataset femto
    python3 vigil/experiment/analisis_fallos_v2.py level    --cache DIR
    python3 vigil/experiment/analisis_fallos_v2.py bell     --cache DIR
    python3 vigil/experiment/analisis_fallos_v2.py alarm    --cache DIR
    python3 vigil/experiment/analisis_fallos_v2.py variants --cache DIR --dataset xjtu \
        --variants B1,base,uni,ratio2 [--n-ref 144] [--no-rebaseline]

DIR contiene subcarpetas femto/, xjtu/ e ims/ con las salidas de cada --out-dir.
En IMS, --dataset ims (modo común aditivo, como v2), ims_raw (sin modo común) o
ims_rel (RMS / mediana del eje).
"""
import argparse, json, math, pathlib, sys, time

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "vralc" / "src"))
sys.path.insert(0, str(HERE))
import rtf_validation as R   # noqa: E402
import supervisor as SV      # noqa: E402
import calibrate as C        # noqa: E402


# ── Datos ────────────────────────────────────────────────────────────────────

def load_runs(cache: pathlib.Path, ds: str):
    """Mismos ensayos que rtf_validation (FEMTO, XJTU-SY: todos llegan al fallo)."""
    if ds.startswith("ims"):
        # ims: modo común aditivo (como v2); ims_raw: sin modo común;
        # ims_rel: RMS dividido por la mediana del eje (modo común multiplicativo)
        import ims_validation as M
        runs = []
        for test, cfg in M.TESTS.items():
            z = np.load(cache / "ims" / "ims_features_{}.npz".format(test))
            t, x = z["t"], z["x"].copy()
            if ds == "ims":
                x = SV.common_mode(x)
            elif ds == "ims_rel":
                x[:, :, 0] = x[:, :, 0] / np.median(x[:, :, 0], axis=1, keepdims=True)
            for j, b in enumerate(range(1, 5)):
                runs.append({"name": "IMS-E{}-R{}".format(test, b), "t": t, "X": x[:, j, :],
                             "failed": b in cfg["failed"], "group": None})
        return runs
    runs = []
    for f in sorted((cache / ds).glob(ds + "_*.npz")):
        z = np.load(f)
        name = f.stem.split("_", 1)[1]
        runs.append({"name": ("FEMTO-" if ds == "femto" else "XJTU-") + name, "t": z["t"],
                     "X": z["X"], "failed": True, "group": None})
    return runs


def rms_cols(d):
    return list(range(0, d, 2))      # [RMS, log-curtosis] por canal


# ── Detectores ───────────────────────────────────────────────────────────────

def vral_v2():
    """El detector v2 tal como se preregistró (kernel de referencia en Python)."""
    return SV.VralDetector(SV.python_kernel, R.TARGET_S, k_sigma=R.K_SIGMA,
                           adapt_tau_s=R.ADAPT_TAU_S)


class Cusum(SV.Detector):
    """Distancia + CUSUM leaky con el calibrador de vralc, con variantes:
    cols (subconjunto de variables), one_sided (solo cuentan las subidas),
    diag (sin correlaciones: euclídea estandarizada), per_channel (un CUSUM
    unilateral por variable; Bonferroni en el ARL0)."""

    def __init__(self, cols=None, one_sided=False, diag=False, k_sigma=0.5, decay=0.99,
                 per_channel=False):
        self.cols, self.one, self.diag = cols, one_sided, diag
        self.ks, self.decay, self.pc = k_sigma, decay, per_channel

    def _score(self, x):
        d = np.asarray(x, float)[self.c] - self.mean
        if self.one:
            d = np.maximum(d, 0.0)
        if self.pc:
            return d / self.sd
        if self.diag:
            return math.sqrt(float(np.sum((d / self.sd) ** 2)))
        return math.sqrt(max(float(d @ self.IC @ d), 0.0))

    def fit(self, ref, tick_s):
        self.c = list(range(ref.shape[1])) if self.cols is None else self.cols
        half = len(ref) // 2
        cal, held = ref[:half][:, self.c], ref[half:]
        self.mean = cal.mean(0)
        self.sd = cal.std(0, ddof=1) + 1e-12
        if not (self.diag or self.pc):
            _, self.IC, _ = C._oas_cov(cal)
        arl0, _, _ = C.resolve_arl0(false_alarm_every_s=R.TARGET_S, tick_period=tick_s)
        p = len(self.c)
        hs = np.array([self._score(v) for v in held])
        if self.pc:
            cs = [C._calibrate_cusum(hs[:, j], self.decay, len(cal), 1, min(arl0 * p, C.ARL0_MAX),
                                     self.ks) for j in range(p)]
            self.k = np.array([c["k"] for c in cs]); self.h = np.array([c["h"] for c in cs])
            self.S = np.zeros(p)
        else:
            cs = C._calibrate_cusum(hs, self.decay, len(cal), p, arl0, self.ks)
            self.k, self.h, self.S = cs["k"], cs["h"], 0.0
        self.alpha = min(1.0, tick_s / R.ADAPT_TAU_S) if R.ADAPT_TAU_S else 0.0

    def step(self, x):
        self.S = np.maximum(0.0, self.decay * self.S + self._score(x) - self.k)
        return bool(np.any(self.S > self.h))

    def reset(self):
        self.S = self.S * 0.0

    def adapt(self, x):
        if self.alpha:
            self.mean = self.mean + self.alpha * (np.asarray(x, float)[self.c] - self.mean)


class Ratio(SV.Detector):
    """Alarma si algún RMS supera m veces su línea base (m = 2: +6 dB). Sin memoria.
    Es la regla de band_4d.vral con lim = m · media de la referencia."""

    def __init__(self, m):
        self.m = m

    def fit(self, ref, tick_s):
        self.idx = rms_cols(ref.shape[1])
        self.base = ref[:, self.idx].mean(0)

    def step(self, x):
        return bool(np.any(np.asarray(x)[self.idx] > self.m * self.base))


class LogCusum(SV.Detector):
    """CUSUM unilateral por canal sobre ln(RMS/base), con un cambio de diseño
    físico: ignora subidas < 25 % (k) y alarma al acumular una duplicación (h)."""

    def __init__(self, k=math.log(1.25), h=math.log(2.0), decay=0.99):
        self.k, self.h, self.decay = k, h, decay

    def fit(self, ref, tick_s):
        self.idx = rms_cols(ref.shape[1])
        self.base = ref[:, self.idx].mean(0)
        self.S = np.zeros(len(self.idx))

    def step(self, x):
        y = np.log(np.maximum(np.asarray(x, float)[self.idx], 1e-12) / self.base)
        self.S = np.maximum(0.0, self.decay * self.S + y - self.k)
        return bool(np.any(self.S > self.h))

    def reset(self):
        self.S[:] = 0.0


def factories(d):
    rc = rms_cols(d)
    return {
        "v2":            vral_v2,
        "B1":            R.RmsSigma,
        "base":          lambda: Cusum(),
        "rms":           lambda: Cusum(cols=rc),
        "uni":           lambda: Cusum(one_sided=True),
        "diag":          lambda: Cusum(diag=True),
        "rms_uni":       lambda: Cusum(cols=rc, one_sided=True),
        "rms_uni_diag":  lambda: Cusum(cols=rc, one_sided=True, diag=True),
        "k1.5":          lambda: Cusum(k_sigma=1.5),
        "rms_uni_pc":    lambda: Cusum(cols=rc, one_sided=True, per_channel=True),
        "rms_uni_pc_k1": lambda: Cusum(cols=rc, one_sided=True, per_channel=True, k_sigma=1.0),
        "ratio1.5":      lambda: Ratio(1.5),
        "ratio2":        lambda: Ratio(2.0),
        "lcusum":        LogCusum,
    }


def summarize(res):
    ev = [r for r in res if r["evaluable"]]
    fl = [r for r in ev if r["failed"]]
    leads = sorted(r["lead_h"] for r in fl if r["detected"])
    eps = sum(r["false_episodes"] for r in ev)
    days = sum(r["healthy_monitored_days"] for r in ev)
    return {"detected": sum(r["detected"] for r in fl), "n_failed": len(fl),
            "runs_with_fa": sum(r["false_episodes"] > 0 for r in ev), "n_runs": len(ev),
            "lead_median_h": leads[len(leads) // 2] if leads else None,
            "fa_episodes_per_day": eps / days if days else None}


# ── Subcomandos ──────────────────────────────────────────────────────────────

def cmd_check(a):
    """El kernel de referencia reproduce, ensayo a ensayo, la salida del .so en la VM."""
    keys = ["false_episodes", "detected", "first_false_h", "first_detection_h", "raw_alarms",
            "evaluable"]
    bad = 0
    for ds in ("femto", "xjtu"):
        ref = [r for r in json.loads((a.cache / ds / "rtf_{}.json".format(ds)).read_text(
            encoding="utf-8")) if r["method"] == "VRAL"]
        for run, rr in zip(load_runs(a.cache, ds), ref):
            res = R.evaluate(run, vral_v2)
            for k in keys:
                x, y = res[k], rr[k]
                if not (x == y or (isinstance(x, float) and y is not None and abs(x - y) < 1e-9)):
                    bad += 1
                    print("DIFERENCIA", ds, rr["run"], k, x, y)
        print(ds, "ensayos:", len(ref))
    print("idéntico al .so" if bad == 0 else "{} diferencias".format(bad))


class _Instrumented(SV.VralDetector):
    def fit(self, ref, tick_s):
        super().fit(ref, tick_s)
        half = len(ref) // 2
        n = len(self.mean)
        self._IC = self.inv_cov.reshape(n, n).astype(float)
        self._sd = ref[:half].std(0, ddof=1)
        self.mu_held = float(np.mean([math.sqrt(max(float((v - self.mean) @ self._IC @ (v - self.mean)), 0))
                                      for v in ref[half:]]))
        self.log = []

    def step(self, x):
        d = np.asarray(x, float) - self.mean.astype(float)
        sc = math.sqrt(max(float(d @ self._IC @ d), 0.0))
        self.log.append((sc, d / self._sd, d * (self._IC @ d)))
        return super().step(x)


def cmd_diag(a):
    """Qué dispara la primera alarma del detector v2 en cada ensayo."""
    rows = []
    for run in load_runs(a.cache, a.dataset):
        t, X = run["t"], run["X"]
        tick = float(np.median(np.diff(t)))
        holder = {}

        def mk():
            holder["d"] = _Instrumented(SV.python_kernel, R.TARGET_S, k_sigma=R.K_SIGMA,
                                        adapt_tau_s=R.ADAPT_TAU_S)
            return holder["d"]
        sup = SV.Supervisor(mk, n_ref=R.N_REF, gap_factor=R.GAP_FACTOR,
                            latch_clear_s=R.LATCH_TICKS * tick, gap_min_s=R.GAP_MIN_S)
        outs = [sup.step(ti, xi) for ti, xi in zip(t, X)]
        det = holder.get("d")
        if det is None:
            continue
        life = t[-1] - t[0]
        t_half = t[0] + 0.5 * life
        mon = [i for i, o in enumerate(outs) if o["mode"] == "monitor"]
        eps = [i for i, o in enumerate(outs) if o["new_episode"]]
        first = eps[0] if eps else None
        r = {"run": run["name"], "life_h": life / 3600, "ref_min": R.N_REF * tick / 60,
             "evaluable": bool(sup.calibrations[0]["t"] < t_half), "k": det.k, "h": det.h,
             "episodes": len(eps),
             "first_episode_frac": None if first is None else float((t[first] - t[0]) / life)}
        pre = [det.log[j][0] for j, i in enumerate(mon) if t[i] <= t_half and (first is None or i < first)]
        r["score_ratio_pre_alarm"] = float(np.mean(pre) / det.mu_held) if pre else None
        if first is not None:
            j = mon.index(first)
            w = range(max(0, j - 30), j + 1)
            Z = np.array([det.log[q][1] for q in w]).mean(0)
            CT = np.array([det.log[q][2] for q in w]).sum(0)
            share = CT / max(CT.sum(), 1e-12)
            r["z_at_alarm"] = [round(float(v), 2) for v in Z]          # en σ de la referencia
            r["kurtosis_share"] = float(sum(share[1::2]))              # parte de la distancia
        rows.append(r)
        print(json.dumps(r, ensure_ascii=False))
    if a.out:
        pathlib.Path(a.out).write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")


def cmd_level(a):
    """Nivel y dispersión de la parte sana frente a la referencia; tasa de falsas
    alarmas observada frente a la objetivo; qué les pasa a las que le quedan a ratio2."""
    n = R.N_REF
    for ds in ("femto", "xjtu"):
        sd_ratio, drift, cv, halves = [], [], [], []
        for run in load_runs(a.cache, ds):
            X = run["X"]
            h = len(X) // 2
            if len(X) < 2 * n + 10:
                continue
            idx = rms_cols(X.shape[1])
            ref, mid = X[:n][:, idx], X[n:h][:, idx]
            s = ref.std(0, ddof=1)
            sd_ratio.append(np.median(mid.std(0, ddof=1) / s))
            drift.append(np.max(np.abs(mid.mean(0) - ref.mean(0)) / s))
            cv.append(np.median(s / ref.mean(0)))
            cal, held = ref[: n // 2], ref[n // 2:]
            halves.append(np.max(np.abs(held.mean(0) - cal.mean(0)) / cal.std(0, ddof=1)))
        print("{}: {} ensayos con media vida > 2 referencias".format(ds, len(sd_ratio)))
        print("  σ(sana tras ref)/σ(ref), mediana {:.2f} [{:.2f}–{:.2f}]".format(
            np.median(sd_ratio), min(sd_ratio), max(sd_ratio)))
        print("  desplazamiento de la media en σ de la ref (máx. por canal), mediana {:.1f}".format(
            np.median(drift)))
        print("  coeficiente de variación del RMS en la ref, mediana {:.1%}".format(np.median(cv)))
        print("  diferencia entre las dos mitades de la ref en σ, mediana {:.1f}; < 1.5σ en {}/{}".format(
            np.median(halves), sum(v < 1.5 for v in halves), len(halves)))
        res = json.loads((a.cache / ds / "rtf_{}.json".format(ds)).read_text(encoding="utf-8"))
        for m in ("VRAL", "B1 media+3σ RMS"):
            rr = [r for r in res if r["method"] == m and r["evaluable"]]
            days = sum(r["healthy_monitored_days"] for r in rr)
            eps = sum(r["false_episodes"] for r in rr)
            exp = days * 86400 / R.TARGET_S
            print("  {}: {} episodios de falsa alarma, {:.3f} esperados ({:.0f}x)".format(
                m.split()[0], eps, exp, eps / exp))
        for run in load_runs(a.cache, ds):
            r = R.evaluate(run, lambda: Ratio(2.0))
            if not (r["evaluable"] and r["false_episodes"]):
                continue
            X = run["X"]; idx = rms_cols(X.shape[1]); h = len(X) // 2
            q = (X[:, idx] / X[:n][:, idx].mean(0)).max(1)
            print("  ratio2 FA {}: primera al {:.0%} de la vida; > 2x en el {:.1%} de la 1.ª mitad; "
                  "máx. {:.1f}x".format(run["name"], r["first_false_h"] / r["life_h"],
                                        float(np.mean(q[n:h] > 2)), float(q[n:h].max())))


class Bell(SV.Detector):
    """Campana de Gauss ajustada entre corridas: alarma si ln(RMS/base) supera
    centro + z·ancho de la distribución sana de las otras corridas."""

    def __init__(self, center, width, z=3.0):
        self.c, self.w, self.z = center, width, z

    def fit(self, ref, tick_s):
        self.idx = rms_cols(ref.shape[1])
        self.base = ref[:, self.idx].mean(0)

    def step(self, x):
        y = np.log(np.maximum(np.asarray(x, float)[self.idx], 1e-12) / self.base)
        return bool(np.any(y > self.c + self.z * self.w))


class Smooth(SV.Detector):
    """Suavizado gaussiano causal del RMS (pesos de media campana sobre las últimas
    W capturas, σ = s capturas) antes de la regla de m veces la línea base."""

    def __init__(self, m=2.0, W=7, s=2.0):
        self.m, self.W = m, W
        w = np.exp(-0.5 * (np.arange(W)[::-1] / s) ** 2)
        self.wts = w / w.sum()

    def fit(self, ref, tick_s):
        self.idx = rms_cols(ref.shape[1])
        self.base = ref[:, self.idx].mean(0)
        self.buf = []

    def step(self, x):
        self.buf = (self.buf + [np.asarray(x, float)[self.idx]])[-self.W:]
        B = np.array(self.buf)
        w = self.wts[-len(B):] / self.wts[-len(B):].sum()
        return bool(np.any((w[:, None] * B).sum(0) > self.m * self.base))


def _condition(name):
    import re
    return re.search(r"Bearing(\d)_", name).group(1)


def _healthy_logratio(run, frac):
    X = run["X"]
    idx = rms_cols(X.shape[1])
    h = int(len(X) * frac)
    if h <= R.N_REF + 5:
        return None
    return np.log(X[R.N_REF:h][:, idx] / X[:R.N_REF][:, idx].mean(0))


def cmd_bell(a):
    """Campana de Gauss como filtro de las variaciones de corrida (exploratorio)."""
    from scipy.stats import kurtosis
    for ds in ("femto", "xjtu"):
        runs = load_runs(a.cache, ds)
        Y = np.concatenate([p.ravel() for p in (_healthy_logratio(r, 0.5) for r in runs)
                            if p is not None])
        m, s = Y.mean(), Y.std(ddof=1)
        print("{}: ln(RMS/base) sano, n={}; exceso de curtosis {:.1f}; sobre μ+3σ el {:.2%} "
              "(gaussiana: 0.13 %); μ+3σ = {:.2f}x; cuantil 99.9 % = {:.2f}x".format(
                  ds, len(Y), kurtosis(Y), float(np.mean(Y > m + 3 * s)), math.exp(m + 3 * s),
                  math.exp(np.quantile(Y, 0.999))))
        for robust in (False, True):
            for frac in (0.5, 0.3):
                res, factors = [], {}
                for r in runs:
                    same = [_healthy_logratio(o, frac) for o in runs
                            if o is not r and _condition(o["name"]) == _condition(r["name"])]
                    pool = [p for p in same if p is not None] or [
                        p for p in (_healthy_logratio(o, frac) for o in runs if o is not r)
                        if p is not None]
                    Yo = np.concatenate([p.ravel() for p in pool])
                    if robust:
                        c = float(np.median(Yo)); w = 1.4826 * float(np.median(np.abs(Yo - c)))
                    else:
                        c, w = float(Yo.mean()), float(Yo.std(ddof=1))
                    factors.setdefault(_condition(r["name"]), []).append(math.exp(c + 3 * w))
                    res.append(R.evaluate(r, lambda c=c, w=w: Bell(c, w)))
                print("  campana entre corridas ({}, sano = primer {:.0%}): {}; factor por "
                      "condición {}".format("mediana/MAD" if robust else "media/σ", frac,
                                            json.dumps(summarize(res)),
                                            {k: round(float(np.median(v)), 2)
                                             for k, v in sorted(factors.items())}))
        for name, fac in (("ratio2", lambda: Ratio(2.0)), ("suavizado gaussiano + 2x", Smooth)):
            print("  {}: {}".format(name, json.dumps(summarize([R.evaluate(r, fac) for r in runs]))))


class AlarmBlock(SV.Detector):
    """El bloque `alarm` (docs/ALARM.md) con su semántica de referencia; la línea
    base de cada RMS es la media de la referencia del tramo."""

    def __init__(self, rule_text):
        self.rule_text = rule_text

    def fit(self, ref, tick_s):
        import alarm as AL
        self.idx = rms_cols(ref.shape[1])
        names = ["s{}".format(i) for i in range(len(self.idx))]
        text = "alarm Prueba\n    signals {}\n    tick {} s\n{}\nend\n".format(
            " ".join(names), tick_s, self.rule_text)
        spec = AL.parse_alarm(text)
        base = ref[:, self.idx].mean(0)
        self.ref = AL.Reference(spec, {"base_{}_0".format(n): float(b) for n, b in zip(names, base)})

    def step(self, x):
        return self.ref.step(np.asarray(x)[self.idx]) in ("ALERTA", "PELIGRO")


ALARM_RULES = {
    "2x inmediato (= ratio2)": "alert when any > 2 x baseline\nclear when all < 2 x baseline",
    "2x durante 1 min, despeje < 1.5x durante 10 min":
        "alert when any > 2 x baseline for 1 min\nclear when all < 1.5 x baseline for 10 min",
    "2x durante 5 min, despeje < 1.5x durante 10 min":
        "alert when any > 2 x baseline for 5 min\nclear when all < 1.5 x baseline for 10 min",
}


def cmd_alarm(a):
    """Reglas del bloque alarm sobre los mismos ensayos (exploratorio)."""
    for ds in ("femto", "xjtu", "ims_raw"):
        runs = load_runs(a.cache, ds)
        for name, rule in ALARM_RULES.items():
            res = [R.evaluate(r, lambda rule=rule: AlarmBlock(rule)) for r in runs]
            print("{} | {}: {}".format(ds, name, json.dumps(summarize(res))))


def cmd_variants(a):
    R.N_REF = R.LATCH_TICKS = a.n_ref
    if a.no_rebaseline:          # la línea base del primer tramo se mantiene tras las paradas
        R.GAP_FACTOR = float("inf")
    runs = load_runs(a.cache, a.dataset)
    out = {}
    for name in a.variants.split(","):
        t0 = time.time()
        res = []
        for run in runs:
            res.append(R.evaluate(run, factories(run["X"].shape[1])[name]))
        out[name] = {"summary": summarize(res), "runs": res}
        print(a.dataset, a.n_ref, name, json.dumps(out[name]["summary"]),
              "{:.0f} s".format(time.time() - t0), flush=True)
    if a.out:
        pathlib.Path(a.out).write_text(json.dumps(out, indent=1, ensure_ascii=False, default=float),
                                       encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["check", "diag", "level", "bell", "alarm", "variants"])
    ap.add_argument("--cache", required=True, type=pathlib.Path)
    ap.add_argument("--dataset", choices=["femto", "xjtu", "ims", "ims_raw", "ims_rel"],
                    default="femto")
    ap.add_argument("--variants", default="B1,v2")
    ap.add_argument("--n-ref", type=int, default=R.N_REF)
    ap.add_argument("--no-rebaseline", action="store_true",
                    help="no abrir referencia nueva tras una parada (IMS)")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    {"check": cmd_check, "diag": cmd_diag, "level": cmd_level, "bell": cmd_bell, "alarm": cmd_alarm, "variants": cmd_variants}[a.cmd](a)


if __name__ == "__main__":
    main()
