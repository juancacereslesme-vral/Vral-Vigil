# SPDX-License-Identifier: AGPL-3.0-only
"""
sim_motor.py — generador de datos sintéticos para VIGIL C1.

Modelo físico:
  Motor sano: Gaussiana multivariada estacionaria.
  Degradación (desgaste de rodamiento): drift lineal correlacionado.
    vibración  sube primero (fricción mecánica)
    temperatura sube con lag ~20 ticks (disipación térmica)
    corriente   sube con lag ~10 ticks (mayor carga mecánica)

Features (Float32[3]):
  [0] vibración RMS  (g)  — μ=0.50, σ=0.05
  [1] corriente RMS  (A)  — μ=10.0, σ=0.30
  [2] temperatura    (°C) — μ=65.0, σ=2.00

Correlaciones en baseline sano:
  corr(vib, cur) = 0.40
  corr(vib, tmp) = 0.30
  corr(cur, tmp) = 0.50
"""
import numpy as np

# Parámetros del motor sano
MEAN = np.array([0.50, 10.0, 65.0], dtype=np.float64)

SIGMA = np.array([
    [0.0025, 0.006,  0.030],   # var_vib=0.05², cov(v,c)=0.4*0.05*0.3, cov(v,t)=0.3*0.05*2
    [0.006,  0.090,  0.300],   # cov(c,v), var_cur=0.3², cov(c,t)=0.5*0.3*2
    [0.030,  0.300,  4.000],   # cov(t,v), cov(t,c), var_tmp=2²
], dtype=np.float64)

INV_COV = np.linalg.inv(SIGMA)


def healthy(n_ticks: int, rng: np.random.Generator) -> np.ndarray:
    """n_ticks filas de motor sano (shape: n_ticks × 3)."""
    return rng.multivariate_normal(MEAN, SIGMA, size=n_ticks).astype(np.float32)


def degraded(n_ticks: int, drift_rate: float, rng: np.random.Generator) -> np.ndarray:
    """
    n_ticks filas con desgaste de rodamiento progresivo.

    drift_rate: incremento de vibración por tick (g/tick).
    Temperatura y corriente siguen con lag físico y correlación reducida.

    Modo correlacionado (Opción 2 del diseño):
      vib_extra(t)  = drift_rate * t
      cur_extra(t)  = 0.40 * vib_extra(t - lag_cur)   lag_cur = 10 ticks
      tmp_extra(t)  = 0.60 * vib_extra(t - lag_tmp)   lag_tmp = 20 ticks
    """
    LAG_CUR = 10
    LAG_TMP = 20
    COR_CUR = 0.40
    COR_TMP = 0.60

    data = healthy(n_ticks, rng)
    for t in range(n_ticks):
        vib_drift = drift_rate * t
        cur_drift = COR_CUR * drift_rate * max(0, t - LAG_CUR)
        tmp_drift = COR_TMP * drift_rate * max(0, t - LAG_TMP)
        data[t, 0] += vib_drift
        data[t, 1] += cur_drift
        data[t, 2] += tmp_drift
    return data


def make_rng(seed: int) -> np.random.Generator:
    return np.random.default_rng(seed)
