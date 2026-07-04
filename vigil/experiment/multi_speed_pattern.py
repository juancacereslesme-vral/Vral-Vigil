#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
multi_speed_pattern.py — Patrón de orquestación multi-velocidad para VIGIL.

Problema: el modelo CUSUM-Mahalanobis es específico al punto de operación.
Un modelo calibrado a 1797 RPM genera FPR > 5% cuando la máquina corre a
1772 RPM, porque la amplitud RMS escala con la velocidad.

Solución: calibrar un modelo por banda de velocidad y que el orquestador
seleccione el modelo activo en función del RPM medido. El .so y el .vral
NO cambian — solo cambian los parámetros que se le pasan.

Esto convierte la limitación de cross-speed en una feature de despliegue:
el dominio expresa la lógica de detección, el orquestador gestiona el contexto.

Uso:
    python3 vigil/experiment/multi_speed_pattern.py --data-dir /ruta/datos
"""

import ctypes, math, pathlib
import numpy as np
from scipy.stats import shapiro

ROOT    = pathlib.Path(__file__).parent.parent.parent
SO_PATH = ROOT / "vigil" / "motor_health_cwru_3d.so"

WINDOW = 1024
DECAY  = 0.99
N_CAL  = 120
N_HELD = 60

# ── Banda de velocidad → modelo calibrado ────────────────────────────────────

class SpeedModel:
    """Parámetros calibrados para una banda de RPM."""
    def __init__(self, rpm: int, mean, inv_cov, k: float, h: float):
        self.rpm     = rpm
        self.mean    = list(mean)
        self.inv_cov = list(inv_cov.flatten())
        self.k       = k
        self.h       = h

# ── Cargador del .so ─────────────────────────────────────────────────────────

def load_so():
    lib = ctypes.CDLL(str(SO_PATH))
    lib.motorhealthcwru3d_transition.restype  = ctypes.c_int8
    lib.motorhealthcwru3d_transition.argtypes = [
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float),
        ctypes.c_float, ctypes.c_float, ctypes.c_float,
        ctypes.POINTER(ctypes.c_float),
    ]
    return lib

def arr(vals):
    return (ctypes.c_float * len(vals))(*[float(v) for v in vals])

def make_state():
    buf = np.zeros(1, dtype=np.float32)
    ptr = buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
    return buf, ptr

# ── Feature extraction ───────────────────────────────────────────────────────

def kurt_pearson(seg: np.ndarray) -> float:
    mu   = np.mean(seg)
    var2 = np.mean((seg - mu)**2)**2
    if var2 < 1e-30:
        return 3.0
    return float(np.mean((seg - mu)**4) / var2)

def load_ticks(path: pathlib.Path) -> np.ndarray:
    d      = np.load(path)
    raw_de = d['DE'].flatten()
    raw_fe = d['FE'].flatten()
    n      = min(len(raw_de), len(raw_fe)) // WINDOW
    out    = np.empty((n, 3), dtype=np.float32)
    for i in range(n):
        seg_de    = raw_de[i*WINDOW:(i+1)*WINDOW]
        seg_fe    = raw_fe[i*WINDOW:(i+1)*WINDOW]
        out[i, 0] = math.sqrt(float(np.mean(seg_de**2)))
        out[i, 1] = math.sqrt(float(np.mean(seg_fe**2)))
        out[i, 2] = math.log(max(kurt_pearson(seg_de), 1.0))
    return out

# ── Calibración ──────────────────────────────────────────────────────────────

def _oas_cov(X: np.ndarray):
    X  = X.astype(np.float64)
    n, p = X.shape
    Xc = X - X.mean(axis=0)
    S  = (Xc.T @ Xc) / (n - 1)
    trS, trS2 = np.trace(S), np.trace(S @ S)
    denom = (n + 1 - 2/p) * (trS2 - trS**2 / p)
    if denom < 1e-15:
        return S, np.linalg.inv(S), 0.0
    rho = float(np.clip(((1 - 2/p) * trS2 + trS**2) / denom, 0.0, 1.0))
    Ss  = (1 - rho) * S + rho * (np.trace(S) / p) * np.eye(p)
    return Ss, np.linalg.inv(Ss), rho

def mahal_ref(x, mean, inv_cov):
    d = x.astype(np.float64) - mean
    return math.sqrt(max(0.0, float(d @ inv_cov @ d)))

def calibrate(data_dir: pathlib.Path, rpm: int, fname: str) -> SpeedModel:
    ticks    = load_ticks(data_dir / fname)
    cal      = ticks[:N_CAL]
    held     = ticks[N_CAL:N_CAL + N_HELD]
    _, inv, rho = _oas_cov(cal)
    mean     = cal.mean(axis=0).astype(np.float64)

    scores = np.array([mahal_ref(x, mean, inv) for x in held])
    k      = scores.mean() / 2.0
    S      = 0.0
    vals   = []
    for s in scores:
        S = max(0.0, DECAY * S + s - k)
        vals.append(S)
    h = max(float(np.percentile(vals, 99.9)), 1e-6)

    print(f"  [{rpm} RPM] rho={rho:.4f}  k={k:.4f}  h={h:.4f}  "
          f"mean={[f'{v:.4f}' for v in mean]}")
    return SpeedModel(rpm, mean, inv, k, h)

# ── Orquestador multi-velocidad ───────────────────────────────────────────────

class MultiSpeedOrchestrator:
    """
    Selecciona el modelo calibrado más cercano al RPM actual.

    La lógica de selección es explícita y auditable — no hay interpolación
    ni aprendizaje en tiempo real. El .so permanece idéntico; solo cambian
    los parámetros que se le pasan en cada tick.
    """

    def __init__(self, lib, models: list[SpeedModel]):
        assert models, "se requiere al menos un modelo"
        self.lib    = lib
        self.models = sorted(models, key=lambda m: m.rpm)
        # Un estado CUSUM independiente por banda de velocidad.
        # El estado de la banda inactiva no se corrompe entre regímenes.
        self.state_bufs = {}
        self.state_ptrs = {}
        for m in self.models:
            buf, ptr = make_state()
            self.state_bufs[m.rpm] = buf
            self.state_ptrs[m.rpm] = ptr

    def select_model(self, current_rpm: float) -> SpeedModel:
        """Devuelve el modelo calibrado más cercano al RPM actual."""
        return min(self.models, key=lambda m: abs(m.rpm - current_rpm))

    def tick(self, payload: list[float], current_rpm: float) -> tuple[int, SpeedModel]:
        """
        Ejecuta un tick con el modelo apropiado para el RPM actual.
        Retorna (veredicto, modelo_usado).
        veredicto: 1=NORMAL, 2=ALERTA
        """
        model = self.select_model(current_rpm)
        verdict = int(self.lib.motorhealthcwru3d_transition(
            arr(payload),
            arr(model.mean),
            arr(model.inv_cov),
            ctypes.c_float(model.k),
            ctypes.c_float(model.h),
            ctypes.c_float(DECAY),
            self.state_ptrs[model.rpm],
        ))
        return verdict, model

    def reset_state(self, rpm: int | None = None):
        """Resetea el estado CUSUM de una banda (o todas si rpm=None)."""
        targets = [rpm] if rpm is not None else [m.rpm for m in self.models]
        for r in targets:
            if r in self.state_bufs:
                self.state_bufs[r][0] = 0.0

# ── Demo ──────────────────────────────────────────────────────────────────────

def demo(data_dir: pathlib.Path):
    """
    Demuestra el patrón: calibra modelos para 1797 y 1772 RPM,
    evalúa FPR en cada banda con el orquestador activo.
    """
    print("=== Multi-Speed VIGIL — Patrón de orquestación ===\n")

    lib = load_so()

    speed_files = [
        (1797, "normal.npz"),
        (1772, "normal_1772.npz"),
    ]

    models = []
    print("Calibración por banda:")
    for rpm, fname in speed_files:
        path = data_dir / fname
        if not path.exists():
            print(f"  [{rpm} RPM] {fname} no encontrado — omitido")
            continue
        models.append(calibrate(data_dir, rpm, fname))

    if not models:
        print("Sin datos disponibles. Ajustar --data-dir.")
        return

    orch = MultiSpeedOrchestrator(lib, models)

    print("\nEvaluación FPR por banda:")
    for m in orch.models:
        fname = "normal.npz" if m.rpm == 1797 else f"normal_{m.rpm}.npz"
        path  = data_dir / fname
        if not path.exists():
            continue
        ticks    = load_ticks(path)[N_CAL + N_HELD:]
        orch.reset_state(m.rpm)
        fp = sum(
            1 for x in ticks
            if orch.tick(x.tolist(), float(m.rpm))[0] == 2
        )
        fpr = fp / len(ticks) if ticks.size else float('nan')
        print(f"  [{m.rpm} RPM] FPR={fpr*100:.2f}%  ({fp}/{len(ticks)})  "
              f"{'PASA' if fpr < 0.05 else 'FALLA'}")

    print("\nNota: el .so es idéntico en ambas bandas.")
    print("La diferencia está únicamente en los parámetros (mean, inv_cov, k, h).")


if __name__ == "__main__":
    import argparse, sys
    p = argparse.ArgumentParser(description="Multi-speed VIGIL demo")
    p.add_argument("--data-dir", default="/home/juancacereslesme/vigil_data",
                   type=pathlib.Path)
    args = p.parse_args()
    demo(args.data_dir)
