# SPDX-License-Identifier: AGPL-3.0-only
"""Supervisión del detector: referencia por tramo, recalibración tras huecos,
alarma enclavada y rechazo del modo común."""
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import supervisor as S   # noqa: E402


class FakeDetector(S.Detector):
    """Alarma cuando la primera variable supera 'thr'; cuenta fits y resets."""
    fits = 0

    def __init__(self, thr=10.0):
        self.thr, self.resets = thr, 0

    def fit(self, ref, tick_s):
        FakeDetector.fits += 1
        self.tick_s, self.ref_len = tick_s, len(ref)

    def step(self, x):
        return x[0] > self.thr

    def reset(self):
        self.resets += 1


def _run(sup, ts, xs):
    return [sup.step(t, x) for t, x in zip(ts, xs)]


def test_baseline_then_monitor():
    FakeDetector.fits = 0
    sup = S.Supervisor(FakeDetector, n_ref=10, gap_factor=6, latch_clear_s=100)
    out = _run(sup, np.arange(20) * 10.0, np.zeros((20, 2)))
    assert [o["mode"] for o in out] == ["baseline"] * 10 + ["monitor"] * 10
    assert FakeDetector.fits == 1 and sup.detector.tick_s == 10.0


def test_gap_starts_new_segment_and_refits():
    FakeDetector.fits = 0
    sup = S.Supervisor(FakeDetector, n_ref=5, gap_factor=6, latch_clear_s=100)
    ts = list(np.arange(10) * 10.0) + list(1000 + np.arange(10) * 10.0)   # hueco de ~910 s
    out = _run(sup, ts, np.zeros((20, 2)))
    modes = [o["mode"] for o in out]
    assert modes[:5] == ["baseline"] * 5 and modes[5:10] == ["monitor"] * 5
    assert modes[10:15] == ["baseline"] * 5 and modes[15:] == ["monitor"] * 5
    assert FakeDetector.fits == 2 and sup.segments == 2


def test_persistent_shift_is_one_episode_until_quiet():
    sup = S.Supervisor(FakeDetector, n_ref=5, gap_factor=6, latch_clear_s=50)
    ts = np.arange(40) * 10.0
    x = np.zeros((40, 2))
    x[10:20, 0] = 20.0          # cambio persistente: 10 capturas alarmando
    x[30:32, 0] = 20.0          # tras 100 s tranquilos (> 50 s): episodio nuevo
    out = _run(sup, ts, x)
    raw = sum(o["raw_alarm"] for o in out)
    episodes = [i for i, o in enumerate(out) if o["new_episode"]]
    assert raw == 12 and episodes == [10, 30]
    assert sup.detector.resets == 12                  # el estado se reinicia en cada alarma
    assert out[25]["latched"] is False and out[19]["latched"] is True


def test_latch_does_not_clear_while_alarming():
    sup = S.Supervisor(FakeDetector, n_ref=5, gap_factor=6, latch_clear_s=20)
    ts = np.arange(30) * 10.0
    x = np.zeros((30, 2)); x[10:30:2, 0] = 20.0       # alarma cada 20 s: nunca 20 s tranquilos completos
    out = _run(sup, ts, x)
    assert sum(o["new_episode"] for o in out) == 1


def test_common_mode_removes_shared_shift():
    X = np.zeros((3, 4, 2))
    X[1] += 5.0                        # todos suben a la vez (parada, carga)
    X[2, 2] += 3.0                     # solo el activo 2 cambia
    Y = S.common_mode(X)
    assert np.allclose(Y[1], 0.0)
    assert Y[2, 2, 0] == pytest.approx(3.0) and np.allclose(Y[2, [0, 1, 3]], 0.0)


def test_vral_detector_end_to_end_on_gaussian_shift():
    rng = np.random.default_rng(1)
    ref = rng.standard_normal((200, 2))
    sup = S.Supervisor(lambda: S.VralDetector(false_alarm_every_s=86400.0 * 30),
                       n_ref=200, gap_factor=6, latch_clear_s=3600)
    ts = np.arange(1200) * 60.0                         # tick de 1 min → ARL0 = 43 200
    x = np.vstack([ref, rng.standard_normal((600, 2)), rng.standard_normal((400, 2)) + 3.0])
    out = _run(sup, ts, x)
    episodes = [i for i, o in enumerate(out) if o["new_episode"]]
    assert episodes and episodes[0] >= 800, episodes    # nada antes del cambio
    assert episodes[0] < 810                            # y lo detecta enseguida
    assert len(episodes) == 1                           # un solo episodio por el cambio persistente
    assert sup.calibrations[0]["arl0"] == pytest.approx(43200)
