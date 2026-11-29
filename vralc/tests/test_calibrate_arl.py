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


# ── Objetivo en tiempo (--tick-period / --false-alarm-every) ─────────────────

import pytest  # noqa: E402


@pytest.mark.parametrize("text,seconds", [("7d", 604800), ("24h", 86400), ("90m", 5400),
                                          ("45s", 45), ("3600", 3600), ("1w", 604800),
                                          ("1.5h", 5400)])
def test_parse_duration(text, seconds):
    assert C.parse_duration(text) == seconds


def test_parse_duration_rejects_garbage():
    with pytest.raises(ValueError):
        C.parse_duration("una semana")


def test_resolve_default_without_tick_period_is_ticks():
    a, src, note = C.resolve_arl0()
    assert (a, src) == (1e5, "default_ticks") and note


def test_resolve_default_with_tick_period_is_one_per_week():
    a, src, note = C.resolve_arl0(tick_period=10.0)          # 604800 s / 10 s
    assert (a, src, note) == (60480.0, "default_interval", None)


def test_resolve_default_clamps_to_max_with_short_ticks():
    # CWRU: ticks de 85 ms → una por semana serían 7.1e6 ticks: no calibrable
    a, src, note = C.resolve_arl0(tick_period=0.085)
    assert (a, src) == (C.ARL0_MAX, "default_interval")
    assert "1e6" in note and "ticks más largos" in note


def test_resolve_explicit_interval():
    a, src, _ = C.resolve_arl0(false_alarm_every_s=86400, tick_period=1.0)
    assert (a, src) == (86400.0, "false_alarm_every")


@pytest.mark.parametrize("kwargs", [
    dict(false_alarm_every_s=86400),                              # sin tick_period
    dict(false_alarm_every_s=30 * 86400, tick_period=0.085),      # > 1e6 ticks
    dict(false_alarm_every_s=5, tick_period=1.0),                 # < 100 ticks
    dict(arl0=1e7),                                               # > 1e6
    dict(arl0=1000, false_alarm_every_s=3600, tick_period=1.0),   # ambos
])
def test_resolve_rejects_impossible_requests(kwargs):
    with pytest.raises(ValueError):
        C.resolve_arl0(**kwargs)


def test_cli_false_alarm_every():
    r, out = _run_cli(["--tick-period", "1", "--false-alarm-every", "20m"])
    assert r.returncode == 0, r.stdout + r.stderr
    cus = out["diagnostics"]["cusum"]
    assert cus["arl0_target"] == 1200 and cus["arl0_source"] == "false_alarm_every"
    assert cus["false_alarms_per_day"] == round(86400 / 1200, 4)


def test_cli_rejects_uncalibratable_interval():
    r, _ = _run_cli(["--tick-period", "0.085", "--false-alarm-every", "30d"])
    assert r.returncode != 0 and "1e6" in r.stderr
