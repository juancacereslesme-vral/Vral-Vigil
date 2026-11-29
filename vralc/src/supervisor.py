# SPDX-License-Identifier: AGPL-3.0-only
"""Supervisión de un detector desplegado: la capa alrededor del kernel.

El kernel de VRAL decide tick a tick. En planta hacen falta, además, tres
cosas que la validación en NASA IMS mostró imprescindibles
(vigil/experiment/resultados_ims.md):

  1. Referencia por tramo. La línea base se calibra con las primeras
     `n_ref` capturas de cada tramo continuo, y un hueco en las marcas de
     tiempo mayor que `gap_factor` × el tick nominal (una parada, un
     mantenimiento) abre un tramo nuevo: el detector queda en espera hasta
     recalibrar. Tras una parada, el nivel de vibración de todos los
     rodamientos puede cambiar.
  2. Alarma enclavada. Una alarma abre un episodio y queda enclavada; el
     episodio se cierra solo cuando el detector pasa `latch_clear_s`
     segundos sin alarmar (en planta, o cuando el operador la reconoce).
     Un cambio de nivel persistente es un suceso, no cientos de alarmas.
  3. Objetivo en tiempo. El umbral se fija para una falsa alarma cada
     `false_alarm_every_s` segundos, con el tick real del tramo.

`common_mode` resta, captura a captura, la mediana de un grupo de activos
que comparten entorno (rodamientos de un mismo eje): lo que les pasa a
todos a la vez (carga, temperatura, una parada) no es un fallo de uno.

El detector es intercambiable (`Detector`): `VralDetector` usa el kernel
compilado (o una referencia en Python) con el calibrador de vralc; los
métodos de comparación de los experimentos implementan la misma interfaz,
así que todos pasan por la misma supervisión.
"""
import math
import sys
import os

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import calibrate as _cal   # noqa: E402


# ── Detectores ───────────────────────────────────────────────────────────────

class Detector:
    """Interfaz: fit() con la referencia de un tramo, step() por captura."""

    def fit(self, ref: np.ndarray, tick_s: float) -> None:
        raise NotImplementedError

    def step(self, x: np.ndarray) -> bool:
        raise NotImplementedError

    def reset(self) -> None:
        """Llamado al abrir un episodio de alarma (el llamador reinicia el estado)."""

    def adapt(self, x: np.ndarray) -> None:
        """Llamado con cada captura normal mientras no hay episodio abierto."""


def python_kernel(payload, mean, inv_cov, k, h, decay, state):
    """Referencia en Python del kernel 2D/ND (misma aritmética, en float32)."""
    f = np.float32
    d = np.asarray(payload, dtype=f) - np.asarray(mean, dtype=f)
    n = len(d)
    q = f(d @ np.asarray(inv_cov, dtype=f).reshape(n, n) @ d)
    score = f(math.sqrt(max(float(q), 0.0)))
    s = max(f(0.0), f(f(decay) * f(state[0]) + score - f(k)))
    state[0] = s
    return 2 if s > f(h) else 1


class VralDetector(Detector):
    """Mahalanobis + CUSUM leaky con el calibrador de vralc.

    kernel(payload, mean, inv_cov, k, h, decay, state) -> 1/2, con la misma
    firma que <dominio>_transition (ver `ctypes_kernel`)."""

    def __init__(self, kernel=python_kernel, false_alarm_every_s=30 * 86400.0,
                 decay=0.99, k_sigma=0.5, adapt_tau_s=None):
        self.kernel, self.target = kernel, false_alarm_every_s
        self.decay, self.k_sigma = decay, k_sigma
        # Referencia que sigue la deriva lenta: la media se mueve hacia cada
        # captura normal con constante de tiempo adapt_tau_s (None = fija).
        # El supervisor solo llama a adapt() sin episodio abierto, así que un
        # fallo en curso no se "aprende".
        self.adapt_tau_s = adapt_tau_s
        self.state = [0.0]
        self.info = {}

    def fit(self, ref, tick_s):
        half = len(ref) // 2
        cal, held = ref[:half], ref[half:]
        _, inv_cov, rho = _cal._oas_cov(cal)
        mean = cal.mean(axis=0)
        scores = np.array([_cal._mahal(v, mean, inv_cov) for v in held])
        arl0, _, _ = _cal.resolve_arl0(false_alarm_every_s=self.target, tick_period=tick_s)
        cus = _cal._calibrate_cusum(scores, self.decay, len(cal), ref.shape[1], arl0, self.k_sigma)
        self.mean = mean.astype(np.float32)
        self.inv_cov = inv_cov.astype(np.float32).flatten()
        self.k, self.h = cus["k"], cus["h"]
        self.state = self._new_state()
        self.alpha = (min(1.0, tick_s / self.adapt_tau_s) if self.adapt_tau_s else 0.0)
        self.info = {"k": self.k, "h": self.h, "arl0": arl0, "oas_rho": float(rho)}

    def _new_state(self):
        return [0.0]

    def step(self, x):
        return self.kernel(x, self.mean, self.inv_cov, self.k, self.h, self.decay, self.state) == 2

    def reset(self):
        self.state[0] = 0.0

    def adapt(self, x):
        if self.alpha:
            self.mean += np.float32(self.alpha) * (np.asarray(x, dtype=np.float32) - self.mean)


def ctypes_kernel(fn):
    """Adapta una función <dominio>_transition cargada con ctypes."""
    import ctypes
    P = ctypes.POINTER(ctypes.c_float)
    state = (ctypes.c_float * 1)(0.0)
    cache = {}

    def arr(a):
        a = np.ascontiguousarray(a, dtype=np.float32)
        return a.ctypes.data_as(P), a

    def kernel(payload, mean, inv_cov, k, h, decay, st):
        key = (id(mean), id(inv_cov))
        if key not in cache:
            cache.clear()
            cache[key] = (arr(mean), arr(inv_cov))
        (mp, _m), (ip, _i) = cache[key]
        pp, _p = arr(payload)
        state[0] = st[0]
        v = fn(pp, mp, ip, ctypes.c_float(k), ctypes.c_float(h), ctypes.c_float(decay), state)
        st[0] = state[0]
        return v
    return kernel


# ── Supervisión ──────────────────────────────────────────────────────────────

class Supervisor:
    """Envuelve un detector: tramos, referencia, recalibración y alarma enclavada.

    step(t, x) devuelve un dict con:
      mode         'baseline' (en espera, sin detectar) o 'monitor'
      raw_alarm    el detector alarmó en esta captura
      new_episode  abre un episodio de alarma (lo que vería un operador)
      latched      hay un episodio abierto
    """

    def __init__(self, make_detector, n_ref=144, gap_factor=6.0, latch_clear_s=86400.0,
                 gap_min_s=0.0):
        self.make_detector = make_detector
        self.n_ref, self.gap_factor, self.latch_clear_s = n_ref, gap_factor, latch_clear_s
        self.gap_min_s = gap_min_s      # un hueco además debe durar al menos esto (paradas largas)
        self.detector = None
        self.buf_t, self.buf_x = [], []
        self.t_prev = None
        self.tick_s = None
        self.latched = False
        self.last_raw_alarm_t = None
        self.segments = 0
        self.calibrations = []

    def _start_segment(self):
        self.detector = None
        self.buf_t, self.buf_x = [], []
        self.segments += 1

    def _is_gap(self, t):
        if self.t_prev is None:
            return False
        ref_tick = self.tick_s
        if ref_tick is None and len(self.buf_t) >= 3:
            ref_tick = float(np.median(np.diff(self.buf_t)))
        return ref_tick is not None and (t - self.t_prev) > max(self.gap_factor * ref_tick,
                                                                self.gap_min_s)

    def step(self, t, x):
        x = np.asarray(x, dtype=np.float64)
        if self.detector is None and not self.buf_t and self.segments == 0:
            self._start_segment()
        elif self._is_gap(t):
            self._start_segment()
        self.t_prev = t

        if self.detector is None:                       # recogiendo referencia
            self.buf_t.append(t); self.buf_x.append(x)
            if len(self.buf_x) >= self.n_ref:
                ref = np.array(self.buf_x)
                tick = float(np.median(np.diff(self.buf_t)))
                self.tick_s = tick if self.tick_s is None else self.tick_s
                det = self.make_detector()
                det.fit(ref, self.tick_s)
                self.detector = det
                self.calibrations.append({"t": t, "tick_s": self.tick_s,
                                          **getattr(det, "info", {})})
            return self._out("baseline", False, False)

        raw = bool(self.detector.step(x))
        new = False
        if raw:
            self.last_raw_alarm_t = t
            self.detector.reset()                        # el llamador reinicia el estado
            if not self.latched:
                self.latched, new = True, True
        elif self.latched and t - self.last_raw_alarm_t >= self.latch_clear_s:
            self.latched = False
        if not raw and not self.latched:
            self.detector.adapt(x)
        return self._out("monitor", raw, new)

    def _out(self, mode, raw, new):
        return {"mode": mode, "raw_alarm": raw, "new_episode": new, "latched": self.latched}


def common_mode(X: np.ndarray) -> np.ndarray:
    """X: (capturas, activos, variables) → X menos la mediana entre activos."""
    return X - np.median(X, axis=1, keepdims=True)
