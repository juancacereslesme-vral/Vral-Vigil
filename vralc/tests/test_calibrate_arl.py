# SPDX-License-Identifier: AGPL-3.0-only
"""Calibración CUSUM por ARL0 objetivo.

Regresión: la regla anterior (k = media/2, h = p99.9 de la trayectoria CUSUM del
held-out) daba ARL0 ≈ longitud del held-out, porque k quedaba por debajo de la
media del score en control (deriva positiva). En CWRU 3D: ARL0 = 64 ticks.
"""
import json, math, os, subprocess, sys, tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
SRC  = os.path.join(HERE, "..", "src")
CALIBRATE = os.path.join(SRC, "calibrate.py")
sys.path.insert(0, SRC)

import calibrate as C  # noqa: E402

P, DECAY = 3, 0.99


def _fit(rng, n_cal=360, n_held=150):
    X = rng.standard_normal((n_cal + n_held, P))
    cal, held = X[:n_cal], X[n_cal:]
    _, inv_cov, _ = C._oas_cov(cal)
    mean = cal.mean(axis=0)
    scores = np.array([C._mahal(x, mean, inv_cov) for x in held])
    return mean, inv_cov, scores, n_cal


def _fresh_arl0(rng, mean, inv_cov, k, h, chains=1000, steps=1000):
    """ARL0 medido sobre datos NUEVOS del mismo proceso (no remuestreados)."""
    S, alarms = np.zeros(chains), 0
    for _ in range(steps):
        d = rng.standard_normal((chains, P)) - mean
        s = np.sqrt(np.maximum(0.0, np.einsum("ij,jk,ik->i", d, inv_cov, d)))
        S = np.maximum(0.0, DECAY * S + s - k)
        hit = S > h
        alarms += int(hit.sum())
        S[hit] = 0.0
    return math.inf if alarms == 0 else chains * steps / alarms


def test_k_above_in_control_mean():
    _, _, scores, n_cal = _fit(np.random.default_rng(1))
    cus = C._calibrate_cusum(scores, DECAY, n_cal, P, arl0_target=1000, k_sigma=0.5)
    assert cus["k"] > scores.mean(), "k debe superar la media del score en control"


def test_arl0_on_fresh_data_meets_target():
    rng = np.random.default_rng(2026)
    mean, inv_cov, scores, n_cal = _fit(rng)
    target = 2000
    cus = C._calibrate_cusum(scores, DECAY, n_cal, P, arl0_target=target, k_sigma=0.5)
    arl0 = _fresh_arl0(rng, mean, inv_cov, cus["k"], cus["h"])
    # Margen 0.5×: error de estimación del ARL (~16 %) + variabilidad de un solo ajuste.
    assert arl0 >= 0.5 * target, "ARL0 real {:.0f} < objetivo/2 ({})".format(arl0, target)
    assert arl0 > 10 * len(scores), "ARL0 del orden del held-out: regla antigua"


def test_higher_target_gives_higher_h():
    _, _, scores, n_cal = _fit(np.random.default_rng(3))
    h_lo = C._calibrate_cusum(scores, DECAY, n_cal, P, 500, 0.5)["h"]
    h_hi = C._calibrate_cusum(scores, DECAY, n_cal, P, 20000, 0.5)["h"]
    assert h_hi > h_lo


def _run_cli(args, rows=400):
    rng = np.random.default_rng(4)
    X = rng.standard_normal((rows, P))
    with tempfile.TemporaryDirectory() as tmp:
        csv_path = os.path.join(tmp, "d.csv")
        out_path = os.path.join(tmp, "m.json")
        np.savetxt(csv_path, X, delimiter=",", fmt="%.6f")
        r = subprocess.run([sys.executable, CALIBRATE, csv_path, "-o", out_path] + args,
                           capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        out = None
        if r.returncode == 0:
            with open(out_path, encoding="utf-8") as f:
                out = json.load(f)   # falla si hay Infinity/NaN
        return r, out


def test_cli_reports_arl_diagnostics():
    r, out = _run_cli(["--arl0", "1000", "--tick-period", "0.1"])
    assert r.returncode == 0, r.stdout + r.stderr
    cus = out["diagnostics"]["cusum"]
    assert cus["method"] == "arl0_target"
    assert cus["arl0_target"] == 1000
    assert set(cus["arl0_estimate"]) == {"empirical_block_bootstrap", "gaussian_hotelling_t2"}
    assert all(v is None or v >= 1000 for v in cus["arl0_estimate"].values())
    assert out["model"]["h"] == max(cus["h_by_model"].values())
    assert cus["mean_hours_between_false_alarms"] == round(1000 * 0.1 / 3600, 3)
    assert "h_ci_95" not in out["diagnostics"]


def test_cli_rejects_bad_arl0():
    r, _ = _run_cli(["--arl0", "10"])
    assert r.returncode != 0
