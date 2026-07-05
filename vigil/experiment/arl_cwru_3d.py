#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
arl_cwru_3d.py — ARL0 / ARL1 (Average Run Length) para el CUSUM de VIGIL
CWRU 3D, la métrica canónica de un detector CUSUM (Page, 1954): cuántos
ticks corre en promedio antes de una alarma, en control (ARL0, cuanto más
alto mejor) y fuera de control tras una falla real (ARL1, cuanto más bajo
mejor).

Usa datos reales de CWRU (no sintéticos). Las grabaciones son cortas
(decenas de ticks por archivo a W=1024 muestras/tick), insuficientes para
200 repeticiones independientes sin resampleo — se usa bootstrap con
reemplazo sobre las ventanas reales (rompe la correlación temporal fina
entre ticks consecutivos, preserva la distribución marginal del score).
Esto es la misma técnica que ya usa calibrate_cusum() en
track_vigil_cwru_3d.py para el IC de h.

ARL0: bootstrap de ventanas *normales* (held-out, no las de calibración),
      correr el CUSUM hasta la primera alarma; si no alarma dentro de
      MAX_RUN ticks, la corrida se cuenta como censurada en MAX_RUN
      (reportado aparte, no se descarta silenciosamente).

ARL1: prefijo de ventanas normales (bootstrap) + ventanas de falla real
      (bootstrap) pegadas en un tick de inyección conocido; ARL1 = ticks
      desde la inyección hasta la primera alarma posterior.

Uso: python3 vigil/experiment/arl_cwru_3d.py [--data-dir ~/vigil_data]
"""
import argparse, ctypes, math, pathlib, sys
import numpy as np

ROOT    = pathlib.Path(__file__).parent.parent.parent
SO_PATH = ROOT / "examples" / "motor_health.so"
VRALC   = ROOT / "vralc" / "src" / "compiler.py"
SRC     = ROOT / "examples" / "motor_health.vral"

WINDOW      = 1024
N_REPS      = 200
MAX_RUN     = 2000     # tope de ticks por corrida de ARL0 (censura, no crash)
SEED        = 2026
DECAY       = 0.99

# Parámetros calibrados reales (1797 RPM, OAS rho=0.017, log(Kurt_DE), W=1024)
# — los mismos que usan bench_cwru_3d.c, soak_test.c y replay_determinism.py.
MEAN    = np.array([0.072861, 0.083779, 1.014880], dtype=np.float64)
INV_COV = np.array([
    [30218.8087, -2450.6339,    53.6315],
    [-2450.6339, 26754.6965,    81.6566],
    [   53.6315,    81.6566,   219.0615],
], dtype=np.float64)
K = 0.5908
H = 26.7936


def load_so():
    import subprocess
    r = subprocess.run([sys.executable, str(VRALC), str(SRC), "--emit-lib", "-o", str(SO_PATH)],
                        capture_output=True, text=True)
    assert r.returncode == 0, "compilación falló:\n" + r.stdout + r.stderr
    lib = ctypes.CDLL(str(SO_PATH))
    lib.motorhealthcwru3d_transition.restype  = ctypes.c_int8
    lib.motorhealthcwru3d_transition.argtypes = [
        ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float), ctypes.c_float, ctypes.c_float,
        ctypes.c_float, ctypes.POINTER(ctypes.c_float),
    ]
    return lib


def farr(vals):
    return (ctypes.c_float * len(vals))(*[float(v) for v in vals])


def kurt_pearson(seg: np.ndarray) -> float:
    mu   = np.mean(seg)
    var2 = np.mean((seg - mu) ** 2) ** 2
    if var2 < 1e-30:
        return 3.0
    return float(np.mean((seg - mu) ** 4) / var2)


def load_ticks(path: pathlib.Path) -> np.ndarray:
    d = np.load(path)
    raw_de, raw_fe = d['DE'].flatten(), d['FE'].flatten()
    n = min(len(raw_de), len(raw_fe)) // WINDOW
    out = np.empty((n, 3), dtype=np.float64)
    for i in range(n):
        seg_de = raw_de[i*WINDOW:(i+1)*WINDOW]
        seg_fe = raw_fe[i*WINDOW:(i+1)*WINDOW]
        out[i, 0] = math.sqrt(float(np.mean(seg_de**2)))
        out[i, 1] = math.sqrt(float(np.mean(seg_fe**2)))
        out[i, 2] = math.log(max(kurt_pearson(seg_de), 1.0))
    return out


def tick_verdict(lib, payload, state_ptr):
    return int(lib.motorhealthcwru3d_transition(
        farr(payload), farr(MEAN), farr(INV_COV.flatten()),
        ctypes.c_float(K), ctypes.c_float(H), ctypes.c_float(DECAY), state_ptr))


def new_state():
    buf = np.zeros(1, dtype=np.float32)
    return buf, buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float))


def arl0(lib, normal_pool: np.ndarray, rng: np.random.Generator):
    """Ticks hasta la primera alarma, con datos normales bootstrapeados."""
    buf, sp = new_state()
    n_pool = len(normal_pool)
    for t in range(1, MAX_RUN + 1):
        x = normal_pool[rng.integers(0, n_pool)]
        v = tick_verdict(lib, x, sp)
        if v == 2:
            return t, False   # (run_length, censurado)
    return MAX_RUN, True


def arl1(lib, normal_pool: np.ndarray, fault_pool: np.ndarray,
         rng: np.random.Generator, prefix_len: int = 20):
    """Prefijo normal (para estabilizar el CUSUM) + falla inyectada;
    ARL1 = ticks desde la inyección hasta la primera alarma posterior."""
    buf, sp = new_state()
    n_normal, n_fault = len(normal_pool), len(fault_pool)
    for _ in range(prefix_len):
        x = normal_pool[rng.integers(0, n_normal)]
        tick_verdict(lib, x, sp)
    for t in range(1, MAX_RUN + 1):
        x = fault_pool[rng.integers(0, n_fault)]
        v = tick_verdict(lib, x, sp)
        if v == 2:
            return t, False
    return MAX_RUN, True


def summarize(label, runs, censored_flags):
    runs = np.asarray(runs, dtype=np.float64)
    n_censored = int(np.sum(censored_flags))
    print(f"{label}: media={runs.mean():.2f}  std={runs.std(ddof=1):.2f}  "
          f"mediana={np.median(runs):.1f}  n={len(runs)}  "
          f"censuradas={n_censored} (tope={MAX_RUN})")
    return runs.mean(), runs.std(ddof=1), n_censored


def run(data_dir: pathlib.Path):
    lib = load_so()
    rng = np.random.default_rng(SEED)

    normal_all = load_ticks(data_dir / "normal.npz")
    # Held-out: excluir los primeros N_CAL usados para calibrar el modelo
    # publicado (evita optimismo por reusar datos de calibración).
    N_CAL = 120
    normal_pool = normal_all[N_CAL:]
    print(f"Pool normal (held-out): {len(normal_pool)} ventanas de {len(normal_all)} totales\n")

    print("=" * 64)
    print(f"ARL0 — {N_REPS} repeticiones, bootstrap sobre datos normales reales")
    print("=" * 64)
    arl0_runs, arl0_cens = [], []
    for _ in range(N_REPS):
        r, c = arl0(lib, normal_pool, rng)
        arl0_runs.append(r); arl0_cens.append(c)
    arl0_mean, arl0_std, arl0_n_cens = summarize("ARL0", arl0_runs, arl0_cens)

    fault_files = [
        ("IR_7  (inner race 0.007\")", "ir_7.npz"),
        ("IR_21 (inner race 0.021\")", "ir_21.npz"),
        ("OR_7  (outer race 0.007\")", "or_7.npz"),
        ("Ball_7 (ball 0.007\")",      "ball_7.npz"),
    ]

    print()
    print("=" * 64)
    print(f"ARL1 — {N_REPS} repeticiones por falla, prefijo normal + falla real")
    print("=" * 64)
    results = {"ARL0": {"mean": arl0_mean, "std": arl0_std, "censored": arl0_n_cens, "n": N_REPS}}
    for label, fname in fault_files:
        path = data_dir / fname
        if not path.exists():
            print(f"{label}: SKIP ({fname} no encontrado en {data_dir})")
            continue
        fault_pool = load_ticks(path)
        runs, cens = [], []
        for _ in range(N_REPS):
            r, c = arl1(lib, normal_pool, fault_pool, rng)
            runs.append(r); cens.append(c)
        mean_, std_, n_cens = summarize(label, runs, cens)
        results[label] = {"mean": mean_, "std": std_, "censored": n_cens, "n": N_REPS}

    out_path = pathlib.Path(__file__).parent / "resultados_arl_cwru_3d.txt"
    with open(out_path, "w") as f:
        f.write("ARL0/ARL1 — VIGIL CWRU 3D (bootstrap sobre datos reales, seed=%d)\n" % SEED)
        f.write("=" * 64 + "\n")
        for label, r in results.items():
            f.write(f"{label}: media={r['mean']:.2f}  std={r['std']:.2f}  "
                    f"n={r['n']}  censuradas={r['censored']}\n")
    print(f"\nResultados -> {out_path}")
    return results


def main():
    p = argparse.ArgumentParser(description="ARL0/ARL1 para VIGIL CWRU 3D")
    p.add_argument("--data-dir", default=str(pathlib.Path.home() / "vigil_data"),
                    type=pathlib.Path)
    args = p.parse_args()
    run(args.data_dir)


if __name__ == "__main__":
    main()
