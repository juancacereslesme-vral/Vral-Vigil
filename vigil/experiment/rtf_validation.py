#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Validación v2 en rodamientos llevados hasta el fallo (IMS, FEMTO, XJTU-SY).

Método v2 (ver PREREGISTRO_RTF_V2.md): el kernel de VRAL envuelto en
vralc/src/supervisor.py (referencia por tramo, recalibración tras huecos,
alarma enclavada, objetivo de falsas alarmas en tiempo), y rechazo del modo
común cuando hay varios rodamientos en el mismo eje. Las comparaciones
(media+3σ sobre RMS, T² de Hotelling, Isolation Forest) pasan por la misma
supervisión.

Uso (Linux, con clang):
    python3 vigil/experiment/rtf_validation.py --dataset ims   --data DIR --out-dir OUT
    python3 vigil/experiment/rtf_validation.py --dataset femto --data DIR --out-dir OUT
    python3 vigil/experiment/rtf_validation.py --dataset xjtu  --data DIR --out-dir OUT
"""
import argparse, ctypes, json, math, os, pathlib, re, subprocess, sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "vralc" / "src"))
sys.path.insert(0, str(HERE))
import supervisor as SV   # noqa: E402

# ── Parámetros del método v2 (fijos; ver el preregistro) ────────────────────
N_REF        = 144            # capturas de referencia por tramo
GAP_FACTOR   = 6.0            # hueco > 6 ticks nominales …
GAP_MIN_S    = 0.0            # … y de al menos esto = parada → tramo nuevo
K_SIGMA      = 0.5            # k = media + K_SIGMA·σ del score en control
ADAPT_TAU_S  = 3 * 86400.0    # referencia que sigue la deriva lenta (τ = 3 días)
TARGET_S     = 30 * 86400.0   # una falsa alarma cada 30 días por rodamiento
LATCH_TICKS  = N_REF          # el episodio se cierra tras N_REF ticks sin alarmar
HEALTHY_FRAC = 0.5            # evaluación: la primera mitad de la vida se da por sana


# ── Variables ────────────────────────────────────────────────────────────────

def rms_logkurt(sig: np.ndarray):
    x = sig - sig.mean()
    m2 = float(np.mean(x ** 2)); m4 = float(np.mean(x ** 4))
    k = m4 / (m2 ** 2) if m2 > 1e-30 else 3.0
    return math.sqrt(float(np.mean(sig ** 2))), math.log(max(k, 1.0))


def _csv_features(args):
    path, cols, sep, skip = args
    import pandas as pd
    a = pd.read_csv(path, sep=sep, header=None, skiprows=skip, engine="python" if sep is None else "c",
                    usecols=cols, dtype=np.float64).to_numpy()
    out = []
    for j in range(a.shape[1]):
        out.extend(rms_logkurt(a[:, j]))
    return out


def _parallel(fn, jobs):
    with ProcessPoolExecutor(max_workers=os.cpu_count()) as ex:
        return list(ex.map(fn, jobs, chunksize=16))


# ── Datasets ─────────────────────────────────────────────────────────────────
# Cada run: name, t (s), X (n, d), failed (bool), group (o None).

def load_ims(data: pathlib.Path, out: pathlib.Path):
    import ims_validation as M
    dirs = M._find_test_dirs(data)
    runs = []
    for test, cfg in M.TESTS.items():
        t, x = M.load_features(test, dirs[test], out / "ims_features_{}.npz".format(test))
        for j, bearing in enumerate(range(1, 5)):
            runs.append({"name": "IMS-E{}-R{}".format(test, bearing), "t": t, "X": x[:, j, :],
                         "failed": bearing in cfg["failed"], "group": "IMS-E" + test, "slot": j})
    return runs


def _femto_runs(data: pathlib.Path):
    """Learning_set (6) + Full_Test_Set (11): carpetas BearingX_Y con acc_*.csv cada 10 s.
    Test_Set trae los mismos ensayos de prueba truncados (eran la parte a pronosticar
    del reto PHM 2012): se descarta; se usa la versión completa de Full_Test_Set."""
    found = {}
    for d in data.rglob("Bearing*_*"):
        if not (d.is_dir() and any(d.glob("acc_*.csv"))):
            continue
        parts = [p.lower() for p in d.parts]
        if any(p.startswith("learning") for p in parts) or any(p.startswith("full_test") for p in parts):
            found[d.name] = d
    return found


def load_femto(data: pathlib.Path, out: pathlib.Path):
    runs = []
    for name, d in sorted(_femto_runs(data).items()):
        cache = out / "femto_{}.npz".format(name)
        if cache.exists():
            z = np.load(cache); t, X = z["t"], z["X"]
        else:
            files = sorted(d.glob("acc_*.csv"))
            first = files[0].read_text(errors="replace").splitlines()[0]
            sep = ";" if ";" in first else ","
            X = np.array(_parallel(_csv_features, [(str(f), [4, 5], sep, 0) for f in files]))
            t = np.arange(len(files)) * 10.0
            np.savez_compressed(cache, t=t, X=X)
        runs.append({"name": "FEMTO-" + name, "t": t, "X": X, "failed": True, "group": None})
    return runs


def load_xjtu(data: pathlib.Path, out: pathlib.Path):
    runs = []
    dirs = sorted(d for d in data.rglob("Bearing*_*") if d.is_dir() and any(d.glob("*.csv")))
    for d in dirs:
        cache = out / "xjtu_{}.npz".format(d.name)
        if cache.exists():
            z = np.load(cache); t, X = z["t"], z["X"]
        else:
            files = sorted(d.glob("*.csv"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 0))
            X = np.array(_parallel(_csv_features, [(str(f), [0, 1], ",", 1) for f in files]))
            t = np.arange(len(files)) * 60.0
            np.savez_compressed(cache, t=t, X=X)
        runs.append({"name": "XJTU-" + d.parent.name + "-" + d.name, "t": t, "X": X,
                     "failed": True, "group": None})
    return runs


# ── Detectores ───────────────────────────────────────────────────────────────

class RmsSigma(SV.Detector):
    """B1: alarma si alguna variable RMS supera media + 3σ de la referencia."""
    def fit(self, ref, tick_s):
        self.idx = list(range(0, ref.shape[1], 2))
        self.lim = ref[:, self.idx].mean(0) + 3 * ref[:, self.idx].std(0, ddof=1)

    def step(self, x):
        return bool(np.any(x[self.idx] > self.lim))


class Hotelling(SV.Detector):
    """B2: T² sin memoria, covarianza muestral de la primera mitad, límite F con el ARL0 objetivo."""
    def fit(self, ref, tick_s):
        from scipy.stats import f as fdist
        cal = ref[: len(ref) // 2]
        n, p = cal.shape
        self.mean = cal.mean(0)
        self.inv = np.linalg.pinv(np.cov(cal, rowvar=False, ddof=1))
        arl0 = TARGET_S / tick_s
        self.lim = p * (n + 1) * (n - 1) / (n * (n - p)) * fdist.ppf(1 - 1 / arl0, p, n - p)

    def step(self, x):
        d = x - self.mean
        return float(d @ self.inv @ d) > self.lim


class IForest(SV.Detector):
    """B3: Isolation Forest (100 árboles, semilla 0) en la primera mitad; umbral = máximo en la referencia."""
    def fit(self, ref, tick_s):
        from sklearn.ensemble import IsolationForest
        self.m = IsolationForest(n_estimators=100, random_state=0).fit(ref[: len(ref) // 2])
        self.thr = float((-self.m.score_samples(ref)).max())

    def step(self, x):
        return float(-self.m.score_samples(x[None, :])[0]) > self.thr


def compile_kernel(out: pathlib.Path, dim: int):
    spec = ROOT / "vigil" / ("motor_health_cwru.vral" if dim == 2 else "rtf_4d.vral")
    sym = "motorhealthcwru_transition" if dim == 2 else "runtofailure4d_transition"
    so = out / "vral_{}d.so".format(dim)
    r = subprocess.run([sys.executable, str(ROOT / "vralc" / "src" / "compiler.py"), str(spec),
                        "--emit-lib", "-o", str(so)], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("vralc: " + r.stdout + r.stderr)
    fn = getattr(ctypes.CDLL(str(so)), sym)
    fn.restype = ctypes.c_int8
    fn.argtypes = [ctypes.POINTER(ctypes.c_float)] * 3 + [ctypes.c_float] * 3 + [ctypes.POINTER(ctypes.c_float)]
    return fn


# ── Evaluación ───────────────────────────────────────────────────────────────

def evaluate(run, make_detector):
    t, X = run["t"], run["X"]
    tick = float(np.median(np.diff(t)))
    sup = SV.Supervisor(make_detector, n_ref=N_REF, gap_factor=GAP_FACTOR,
                        latch_clear_s=LATCH_TICKS * tick, gap_min_s=GAP_MIN_S)
    outs = [sup.step(ti, xi) for ti, xi in zip(t, X)]
    life = t[-1] - t[0]
    t_healthy_end = t[0] + HEALTHY_FRAC * life
    ep_t = np.array([ti for ti, o in zip(t, outs) if o["new_episode"]])
    raw = int(sum(o["raw_alarm"] for o in outs))
    monitored = np.array([o["mode"] == "monitor" for o in outs])
    if run["failed"]:
        fa = ep_t[ep_t <= t_healthy_end]
        det = ep_t[ep_t > t_healthy_end]
        healthy_days = float(np.sum(monitored & (t <= t_healthy_end)) * tick / 86400)
    else:
        fa, det = ep_t, np.array([])
        healthy_days = float(monitored.sum() * tick / 86400)
    # Evaluable: la primera referencia termina antes del final de la zona sana
    ref_end = sup.calibrations[0]["t"] if sup.calibrations else None
    evaluable = ref_end is not None and ref_end < t_healthy_end
    return {"run": run["name"], "failed": run["failed"], "life_h": life / 3600, "tick_s": tick,
            "evaluable": bool(evaluable),
            "segments": sup.segments, "raw_alarms": raw,
            "false_episodes": int(len(fa)), "healthy_monitored_days": healthy_days,
            "first_false_h": None if len(fa) == 0 else float((fa[0] - t[0]) / 3600),
            "detected": bool(len(det)),
            "first_detection_h": None if len(det) == 0 else float((det[0] - t[0]) / 3600),
            "lead_h": None if len(det) == 0 else float((t[-1] - det[0]) / 3600),
            "lead_frac": None if len(det) == 0 else float((t[-1] - det[0]) / life)}


def run_dataset(runs, kernels, common=False, only_vral=False):
    if common:                                   # rechazo del modo común por grupo (eje)
        groups = {}
        for r in runs:
            if r["group"]:
                groups.setdefault(r["group"], []).append(r)
        for g, members in groups.items():
            members.sort(key=lambda r: r["slot"])
            Xg = SV.common_mode(np.stack([m["X"] for m in members], axis=1))
            for j, m in enumerate(members):
                m["X"] = Xg[:, j, :]
    methods = {
        "VRAL": lambda d: (lambda: SV.VralDetector(SV.ctypes_kernel(kernels[d]), TARGET_S,
                                                   k_sigma=K_SIGMA, adapt_tau_s=ADAPT_TAU_S)),
        "B1 media+3σ RMS": lambda d: RmsSigma,
        "B2 T² Hotelling": lambda d: Hotelling,
        "B3 Isolation Forest": lambda d: IForest,
    }
    if only_vral:
        methods = {"VRAL": methods["VRAL"]}
    results = []
    for r in runs:
        d = r["X"].shape[1]
        for mname, factory in methods.items():
            res = evaluate(r, factory(d))
            res["method"] = mname
            results.append(res)
    return results


def report(results, title):
    lines = ["== {} ==".format(title)]
    not_eval = sorted({r["run"] for r in results if not r["evaluable"]})
    if not_eval:
        lines.append("no evaluables (referencia más larga que media vida): " + ", ".join(not_eval))
    results = [r for r in results if r["evaluable"]]
    methods = list(dict.fromkeys(r["method"] for r in results))
    failed = [r for r in results if r["failed"]]
    healthy = [r for r in results if not r["failed"]]
    lines.append("{:22s} {:>10s} {:>12s} {:>14s} {:>16s} {:>18s}".format(
        "método", "detectados", "antelación~", "runs con FA", "episodios FA", "FA/día-rodamiento"))
    for m in methods:
        fr = [r for r in failed if r["method"] == m]
        hr = [r for r in healthy if r["method"] == m]
        alln = [r for r in results if r["method"] == m]
        det = [r for r in fr if r["detected"]]
        leads = sorted(r["lead_h"] for r in det)
        med = leads[len(leads) // 2] if leads else float("nan")
        runs_fa = sum(1 for r in alln if r["false_episodes"] > 0)
        eps = sum(r["false_episodes"] for r in alln)
        days = sum(r["healthy_monitored_days"] for r in alln)
        lines.append("{:22s} {:>4d}/{:<5d} {:>10.1f} h {:>8d}/{:<5d} {:>16d} {:>18.3f}".format(
            m, len(det), len(fr), med, runs_fa, len(alln), eps, eps / days if days else float("nan")))
    lines.append("(antelación~ = mediana de horas entre la primera alarma en la segunda mitad de vida y el final)")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dataset", required=True, choices=["ims", "femto", "xjtu"])
    ap.add_argument("--data", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--no-common-mode", action="store_true",
                    help="IMS: sin rechazo del modo común (para comparar)")
    ap.add_argument("--dev", default=None, metavar="K_SIGMA,GAP_MIN_H[,TAU_D]",
                    help="solo desarrollo: sobrescribe k_sigma, la parada mínima y la adaptación")
    ap.add_argument("--only-vral", action="store_true", help="solo desarrollo: sin comparaciones")
    a = ap.parse_args()
    global K_SIGMA, GAP_MIN_S, ADAPT_TAU_S
    if a.dev:
        parts = a.dev.split(",")
        K_SIGMA, GAP_MIN_S = float(parts[0]), float(parts[1]) * 3600
        if len(parts) > 2:
            ADAPT_TAU_S = float(parts[2]) * 86400 if float(parts[2]) > 0 else None
    out = pathlib.Path(a.out_dir); out.mkdir(parents=True, exist_ok=True)
    loader = {"ims": load_ims, "femto": load_femto, "xjtu": load_xjtu}[a.dataset]
    runs = loader(pathlib.Path(a.data), out)
    if not runs:
        sys.exit("no se encontraron ensayos en " + a.data)
    dims = sorted({r["X"].shape[1] for r in runs})
    kernels = {d: compile_kernel(out, d) for d in dims}
    common = a.dataset == "ims" and not a.no_common_mode
    results = run_dataset(runs, kernels, common=common, only_vral=a.only_vral)
    tag = a.dataset + ("_cm" if common else "") + ("_dev{}".format(a.dev.replace(",", "_")) if a.dev else "")
    (out / "rtf_{}.json".format(tag)).write_text(json.dumps(results, indent=2, ensure_ascii=False),
                                                encoding="utf-8")
    text = report(results, "{} ({} runs{})".format(a.dataset.upper(), len(runs),
                                                    ", modo común" if common else ""))
    (out / "rtf_{}.txt".format(tag)).write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
