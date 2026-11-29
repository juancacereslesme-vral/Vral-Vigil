#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Validación preregistrada en NASA IMS (degradación hasta el fallo).

Protocolo: vigil/experiment/PREREGISTRO_IMS.md (congelado antes de ver los
datos). Este script lo implementa sin parámetros libres.

Uso (Linux, con clang para compilar el kernel):
    python3 vigil/experiment/ims_validation.py --data DIR_IMS --out-dir DIR

DIR_IMS contiene las carpetas de los tres ensayos (archivos con nombre
AAAA.MM.DD.hh.mm.ss). La extracción de variables se cachea en
<out-dir>/ims_features_<ensayo>.npz.
"""
import argparse, ctypes, datetime, json, math, os, pathlib, re, subprocess, sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "vralc" / "src"))
import calibrate as vcal   # noqa: E402

SPEC        = ROOT / "vigil" / "motor_health_cwru.vral"   # kernel 2D (mismo binario que CWRU)
TICK_S      = 600.0                                     # una captura cada 10 min
TARGET_S    = 30 * 86400.0                              # una falsa alarma cada 30 días
REF_HOURS   = 24.0
DECAY, K_SIGMA = 0.99, 0.5
B2_ARL0     = TARGET_S / TICK_S                          # 4320 ticks

# Ensayo → canales usados (0-based, uno por rodamiento) y rodamientos que fallan
TESTS = {
    "1": {"channels": [0, 2, 4, 6], "n_channels": 8,
          "failed": {3: "pista interior", 4: "elemento rodante"}},
    "2": {"channels": [0, 1, 2, 3], "n_channels": 4, "failed": {1: "pista exterior"}},
    "3": {"channels": [0, 1, 2, 3], "n_channels": 4, "failed": {3: "pista exterior"}},
}
_NAME = re.compile(r"^(\d{4})\.(\d{2})\.(\d{2})\.(\d{2})\.(\d{2})\.(\d{2})$")


# ── Datos y variables ─────────────────────────────────────────────────────────

def _find_test_dirs(data: pathlib.Path) -> dict:
    """Ensayo → carpeta, reconocida por el año/mes del primer archivo (la
    carpeta del ensayo 3 se llama '4th_test/txt' en la distribución de NASA)."""
    starts = {"1": "2003.10", "2": "2004.02", "3": "2004.03"}
    found = {}
    for d in [p for p in data.rglob("*") if p.is_dir()] + [data]:
        names = sorted(f.name for f in d.iterdir() if f.is_file() and _NAME.match(f.name))
        if len(names) < 100:
            continue
        for test, prefix in starts.items():
            if names[0].startswith(prefix):
                found[test] = d
    return found


def _ts(name: str) -> float:
    y, mo, d, h, mi, s = map(int, _NAME.match(name).groups())
    return datetime.datetime(y, mo, d, h, mi, s, tzinfo=datetime.timezone.utc).timestamp()


def _features_of(args):
    path, channels, n_channels = args
    import pandas as pd
    a = pd.read_csv(path, sep=r"\s+", header=None, engine="c", dtype=np.float64).to_numpy()
    if a.shape[1] != n_channels:
        raise ValueError("{}: {} columnas, se esperaban {}".format(path, a.shape[1], n_channels))
    out = np.empty((len(channels), 2))
    for j, c in enumerate(channels):
        x = a[:, c] - a[:, c].mean()
        m2 = float(np.mean(x ** 2)); m4 = float(np.mean(x ** 4))
        rms = math.sqrt(float(np.mean(a[:, c] ** 2)))
        kurt = m4 / (m2 ** 2) if m2 > 1e-30 else 3.0
        out[j] = (rms, math.log(max(kurt, 1.0)))
    return out


def load_features(test: str, folder: pathlib.Path, cache: pathlib.Path):
    if cache.exists():
        z = np.load(cache)
        return z["t"], z["x"]
    cfg = TESTS[test]
    files = sorted(f for f in folder.iterdir() if f.is_file() and _NAME.match(f.name))
    t = np.array([_ts(f.name) for f in files])
    with ProcessPoolExecutor(max_workers=os.cpu_count()) as ex:
        x = np.stack(list(ex.map(_features_of,
                                 [(str(f), cfg["channels"], cfg["n_channels"]) for f in files],
                                 chunksize=16)))
    np.savez_compressed(cache, t=t, x=x)
    return t, x


# ── Kernel VRAL (.so compilado por vralc) ────────────────────────────────────

def load_kernel(out_dir: pathlib.Path):
    so = out_dir / "vral_2d.so"
    r = subprocess.run([sys.executable, str(ROOT / "vralc" / "src" / "compiler.py"), str(SPEC),
                        "--emit-lib", "-o", str(so)], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("vralc: " + r.stdout + r.stderr)
    fn = ctypes.CDLL(str(so)).motorhealthcwru_transition
    fn.restype = ctypes.c_int8
    fn.argtypes = [ctypes.POINTER(ctypes.c_float)] * 3 + [ctypes.c_float] * 3 + [ctypes.POINTER(ctypes.c_float)]
    return fn


def _f32(a):
    a = np.ascontiguousarray(a, dtype=np.float32)
    return a.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), a


def run_vral(fn, x_eval, mean, inv_cov, k, h):
    """Alarma por tick con el kernel compilado; el llamador reinicia tras alarma."""
    mp, _m = _f32(mean); ip, _i = _f32(inv_cov.flatten())
    state = (ctypes.c_float * 1)(0.0)
    alarms = np.zeros(len(x_eval), dtype=bool)
    for i, xi in enumerate(x_eval):
        pp, _p = _f32(xi)
        if fn(pp, mp, ip, ctypes.c_float(k), ctypes.c_float(h), ctypes.c_float(DECAY), state) == 2:
            alarms[i] = True
            state[0] = 0.0
    return alarms


# ── Métodos ──────────────────────────────────────────────────────────────────

def evaluate_bearing(fn, t, x):
    ref = t < t[0] + REF_HOURS * 3600
    xr, xe, te = x[ref], x[~ref], t[~ref]
    half = len(xr) // 2
    cal, held = xr[:half], xr[half:]

    # VRAL: calibrador de vralc, objetivo una falsa alarma cada 30 días
    _, inv_oas, rho = vcal._oas_cov(cal)
    mean = cal.mean(axis=0)
    scores = np.array([vcal._mahal(v, mean, inv_oas) for v in held])
    arl0, _, _ = vcal.resolve_arl0(false_alarm_every_s=TARGET_S, tick_period=TICK_S)
    cus = vcal._calibrate_cusum(scores, DECAY, len(cal), x.shape[1], arl0, K_SIGMA)
    al = {"VRAL": run_vral(fn, xe, mean, inv_oas, cus["k"], cus["h"])}

    # B1: media + 3σ sobre RMS (toda la ventana de referencia)
    al["B1 media+3σ RMS"] = xe[:, 0] > xr[:, 0].mean() + 3 * xr[:, 0].std(ddof=1)

    # B2: T² de Hotelling sin memoria, covarianza muestral de la primera mitad,
    # umbral F para una observación nueva con ARL0 nominal = 4320
    from scipy.stats import f as fdist
    n, p = cal.shape
    inv_s = np.linalg.inv(np.cov(cal, rowvar=False, ddof=1))
    d = xe - mean
    t2 = np.einsum("ij,jk,ik->i", d, inv_s, d)
    lim = p * (n + 1) * (n - 1) / (n * (n - p)) * fdist.ppf(1 - 1 / B2_ARL0, p, n - p)
    al["B2 T² Hotelling"] = t2 > lim

    # B3: Isolation Forest entrenado en la primera mitad, umbral = máximo en la referencia
    from sklearn.ensemble import IsolationForest
    iso = IsolationForest(n_estimators=100, random_state=0).fit(cal)
    thr = float((-iso.score_samples(xr)).max())
    al["B3 Isolation Forest"] = -iso.score_samples(xe) > thr

    info = {"n_ref": int(ref.sum()), "n_cal": int(half), "n_eval": int(len(xe)),
            "k": cus["k"], "h": cus["h"], "oas_rho": float(rho),
            "arl0_estimate": {m: (None if math.isinf(v["arl0_at_h"]) else v["arl0_at_h"])
                              for m, v in cus["per_model"].items()},
            "t_ref_end": float(t[ref][-1]), "t_last": float(t[-1])}
    return info, te, al


def summarize(te, alarms, t_last, t_start):
    idx = np.flatnonzero(alarms)
    first = None if len(idx) == 0 else float(te[idx[0]])
    days = (t_last - te[0]) / 86400.0 if len(te) else 0.0
    return {"first_alarm_h": None if first is None else (first - t_start) / 3600.0,
            "lead_h": None if first is None else (t_last - first) / 3600.0,
            "n_alarms": int(len(idx)), "days": days,
            "alarms_per_day": (len(idx) / days) if days > 0 else None}


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", required=True, help="carpeta con los tres ensayos de IMS")
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    out = pathlib.Path(args.out_dir); out.mkdir(parents=True, exist_ok=True)
    dirs = _find_test_dirs(pathlib.Path(args.data))
    missing = [k for k in TESTS if k not in dirs]
    if missing:
        sys.exit("no se encontraron los ensayos {} en {}".format(missing, args.data))
    fn = load_kernel(out)

    rows = []
    for test, cfg in TESTS.items():
        t, x = load_features(test, dirs[test], out / "ims_features_{}.npz".format(test))
        print("Ensayo {}: {} capturas, {:.1f} días, carpeta {}".format(
            test, len(t), (t[-1] - t[0]) / 86400, dirs[test]))
        for j, bearing in enumerate(range(1, 5)):
            info, te, al = evaluate_bearing(fn, t, x[:, j, :])
            status = cfg["failed"].get(bearing)
            for method, a in al.items():
                s = summarize(te, a, t[-1], t[0])
                rows.append({"test": test, "bearing": bearing, "failed": status,
                             "method": method, **s, **({"calibration": info} if method == "VRAL" else {})})
    (out / "resultados_ims.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False),
                                             encoding="utf-8")
    print_report(rows)


def print_report(rows):
    methods = []
    for r in rows:
        if r["method"] not in methods:
            methods.append(r["method"])
    print("\n== Rodamientos que fallan: primera alarma (h desde el inicio) / antelación (h) ==")
    for r in rows:
        if r["failed"] and r["method"] == methods[0]:
            line = "E{}-R{} ({})".format(r["test"], r["bearing"], r["failed"])
            for m in methods:
                s = next(x for x in rows if x["test"] == r["test"] and x["bearing"] == r["bearing"]
                         and x["method"] == m)
                line += " | {}: {}".format(m, "sin alarma" if s["first_alarm_h"] is None else
                                           "{:.1f} / {:.1f}".format(s["first_alarm_h"], s["lead_h"]))
            print(line)
    print("\n== Rodamientos sanos: alarmas (alarmas/día) ==")
    healthy_days = sum(r["days"] for r in rows if not r["failed"] and r["method"] == methods[0])
    for m in methods:
        tot = sum(r["n_alarms"] for r in rows if not r["failed"] and r["method"] == m)
        print("{:22s} {:5d} alarmas en {:.1f} días-rodamiento ({:.3f}/día)".format(
            m, tot, healthy_days, tot / healthy_days))
    print("Esperadas con el objetivo de VRAL (1 cada 30 días): {:.1f}".format(healthy_days / 30))


if __name__ == "__main__":
    main()
