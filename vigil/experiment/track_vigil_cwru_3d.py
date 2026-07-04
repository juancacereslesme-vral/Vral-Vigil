#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
track_vigil_cwru_3d.py — VIGIL 3D: RMS_DE + RMS_FE + Kurtosis_DE.

El 3er feature (kurtosis de Pearson sobre la ventana raw) eleva la
sensibilidad a fallas impulsivas (inner-race, ball) sin cambiar nada
en el .so — la kurtosis se calcula aquí antes de cada tick.

Modelo: Float32[3] payload, Float32[3,3] inv_cov → 64 bytes/instancia.
"""
import argparse, pathlib, sys, math
import numpy as np
import ctypes
from scipy.stats import shapiro

ROOT     = pathlib.Path(__file__).parent.parent.parent
SO_PATH  = ROOT / "vigil" / "motor_health_cwru_3d.so"
DATA_DIR = pathlib.Path("/home/juancacereslesme/vigil_data")

WINDOW = 1024
DECAY  = 0.99
N_CAL  = 120   # ticks 0..119
N_HELD = 60    # ticks 120..179
# FPR test = ticks 180..237 (58 ticks)

# ── .so ──────────────────────────────────────────────────────────────────────

def load_so():
    lib = ctypes.CDLL(str(SO_PATH))
    lib.motorhealthcwru3d_transition.restype  = ctypes.c_int8
    lib.motorhealthcwru3d_transition.argtypes = [
        ctypes.POINTER(ctypes.c_float),  # payload  [3]
        ctypes.POINTER(ctypes.c_float),  # mean     [3]
        ctypes.POINTER(ctypes.c_float),  # inv_cov  [9] row-major 3x3
        ctypes.c_float,                   # k
        ctypes.c_float,                   # h
        ctypes.c_float,                   # decay
        ctypes.POINTER(ctypes.c_float),  # state    [1]
    ]
    lib.motorhealthcwru3d_coherence.restype  = ctypes.c_int32
    lib.motorhealthcwru3d_coherence.argtypes = [
        ctypes.POINTER(ctypes.c_float),  # prev [3]
        ctypes.POINTER(ctypes.c_float),  # next [3]
    ]
    return lib

def arr(vals):
    return (ctypes.c_float * len(vals))(*[float(v) for v in vals])

def make_state():
    buf = np.zeros(1, dtype=np.float32)
    ptr = buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
    return buf, ptr

def so_verdict(lib, payload, mean_f32, inv_cov_f32, k, h, decay, state_ptr):
    return lib.motorhealthcwru3d_transition(
        arr(payload), arr(mean_f32), arr(inv_cov_f32),
        ctypes.c_float(k), ctypes.c_float(h), ctypes.c_float(decay),
        state_ptr
    )

# ── Features ─────────────────────────────────────────────────────────────────

def kurt_pearson(seg: np.ndarray) -> float:
    """Kurtosis de Pearson (= 3 para gaussiana pura)."""
    mu   = np.mean(seg)
    var2 = np.mean((seg - mu)**2)**2
    if var2 < 1e-30:
        return 3.0   # señal constante: kurtosis indefinida, asignar valor nominal
    return float(np.mean((seg - mu)**4) / var2)

def load_ticks(path: pathlib.Path) -> np.ndarray:
    """Carga .npz y devuelve array (n_ticks, 3): [RMS_DE, RMS_FE, Kurt_DE]."""
    d   = np.load(path)
    raw_de = d['DE'].flatten()
    raw_fe = d['FE'].flatten()
    n = min(len(raw_de), len(raw_fe)) // WINDOW
    out = np.empty((n, 3), dtype=np.float32)
    for i in range(n):
        seg_de = raw_de[i*WINDOW:(i+1)*WINDOW]
        seg_fe = raw_fe[i*WINDOW:(i+1)*WINDOW]
        out[i, 0] = math.sqrt(float(np.mean(seg_de**2)))
        out[i, 1] = math.sqrt(float(np.mean(seg_fe**2)))
        # log(Kurt_DE): gaussianiza la distribución right-skewed de kurtosis
        out[i, 2] = math.log(max(kurt_pearson(seg_de), 1.0))
    return out

# ── Calibración ───────────────────────────────────────────────────────────────

def mahal_ref(x, mean, inv_cov):
    d   = x.astype(np.float64) - mean
    val = float(d @ inv_cov @ d)
    return math.sqrt(max(0.0, val))

def _oas_cov(X: np.ndarray):
    X = X.astype(np.float64)
    n, p = X.shape
    Xc = X - X.mean(axis=0)
    S  = (Xc.T @ Xc) / (n - 1)
    trS  = np.trace(S)
    trS2 = np.trace(S @ S)
    denom = (n + 1 - 2/p) * (trS2 - trS**2 / p)
    if denom < 1e-15:
        return S, np.linalg.inv(S), 0.0
    rho = float(np.clip(((1 - 2/p) * trS2 + trS**2) / denom, 0.0, 1.0))
    mu  = trS / p
    Ss  = (1 - rho) * S + rho * mu * np.eye(p)
    return Ss, np.linalg.inv(Ss), rho

def normality_warning(cal_data: np.ndarray):
    names = ["RMS_DE", "RMS_FE", "log(Kurt_DE)"]
    for i in range(cal_data.shape[1]):
        _, p = shapiro(cal_data[:, i])
        tag  = "WARNING" if p < 0.05 else "ok"
        print(f"  normalidad {names[i]}: Shapiro-Wilk p={p:.3f}  [{tag}]")

def calibrate(cal_data: np.ndarray):
    _, inv, rho = _oas_cov(cal_data)
    mean = cal_data.mean(axis=0).astype(np.float64)
    print(f"  OAS shrinkage rho={rho:.4f}")
    return mean, inv

def calibrate_cusum(mean, inv_cov, held: np.ndarray):
    scores = np.array([mahal_ref(x, mean, inv_cov) for x in held])
    k = scores.mean() / 2.0
    S = 0.0
    vals = []
    for s in scores:
        S = max(0.0, DECAY * S + s - k)
        vals.append(S)
    h = float(np.percentile(vals, 99.9))
    h = max(h, 1e-6)
    rng = np.random.default_rng(0)
    bs_hs = [float(np.percentile(rng.choice(vals, size=len(vals), replace=True), 99.9))
             for _ in range(2000)]
    h_lo = float(np.percentile(bs_hs, 2.5))
    h_hi = float(np.percentile(bs_hs, 97.5))
    return k, h, h_lo, h_hi

# ── Evaluación ────────────────────────────────────────────────────────────────

def eval_fpr(lib, data, mean_f32, inv_cov_f32, k, h):
    state_buf, state_ptr = make_state()
    fp = 0
    for x in data:
        v = int(so_verdict(lib, x.tolist(), mean_f32, inv_cov_f32,
                           k, h, DECAY, state_ptr))
        if v == 2:
            fp += 1
            state_buf[0] = 0.0
    return fp, len(data)

def eval_fault(lib, data, mean_f32, inv_cov_f32, k, h):
    state_buf, state_ptr = make_state()
    first_alarm = None
    mean   = np.array(mean_f32,    np.float64)
    icinv  = np.array(inv_cov_f32, np.float64).reshape(3, 3)
    scores = [mahal_ref(x, mean, icinv) for x in data]
    for t, x in enumerate(data):
        v = int(so_verdict(lib, x.tolist(), mean_f32, inv_cov_f32,
                           k, h, DECAY, state_ptr))
        if v == 2 and first_alarm is None:
            first_alarm = t
            break
    return first_alarm, float(np.mean(scores))

# ── Runner principal ──────────────────────────────────────────────────────────

def run(data_dir: pathlib.Path, out_file="resultados_vigil_cwru_3d.txt"):
    lib = load_so()

    normal = load_ticks(data_dir / "normal.npz")
    print(f"Normal: {len(normal)} ticks  "
          f"RMS_DE={normal[:,0].mean():.4f}  RMS_FE={normal[:,1].mean():.4f}  "
          f"log(Kurt_DE)={normal[:,2].mean():.3f}")

    cal      = normal[:N_CAL]
    held     = normal[N_CAL:N_CAL+N_HELD]
    fpr_test = normal[N_CAL+N_HELD:]
    print(f"  cal={len(cal)}  held={len(held)}  fpr_test={len(fpr_test)}")

    normality_warning(cal)
    mean_cal, inv_cov_cal = calibrate(cal)
    k, h, h_lo, h_hi = calibrate_cusum(mean_cal, inv_cov_cal, held)
    print(f"  k={k:.4f}  h={h:.4f} [95%CI {h_lo:.4f},{h_hi:.4f}]  decay={DECAY}")
    print(f"  mean={[f'{v:.4f}' for v in mean_cal]}")

    mean_f32    = mean_cal.tolist()
    inv_cov_f32 = inv_cov_cal.flatten().tolist()

    lines = []
    lines.append("VIGIL 3D — CWRU Bearing Benchmark 1797 RPM (RMS_DE + RMS_FE + log(Kurt_DE))")
    lines.append("=" * 70)
    lines.append(f"Ventana: {WINDOW} muestras/tick ({WINDOW/12000*1000:.0f} ms)")
    lines.append(f"Cal: {len(cal)} ticks | Held-out: {len(held)} | FPR-test: {len(fpr_test)}")
    lines.append(f"k={k:.4f}  h={h:.4f} [95%CI {h_lo:.4f},{h_hi:.4f}]  decay={DECAY}")
    lines.append("")

    fp, n_fpr = eval_fpr(lib, fpr_test, mean_f32, inv_cov_f32, k, h)
    fpr = fp / n_fpr
    fpr_line = f"FPR test (sano, {n_fpr} ticks): {fp} falsas alarmas  FPR={fpr*100:.2f}%"
    lines.append(fpr_line)
    print(fpr_line)

    lines.append("")
    lines.append("--- Detección de fallos ---")
    print("\n--- Detección de fallos ---")

    faults = [
        ("IR_7  (inner race 0.007\")", "ir_7.npz",   30, True),
        ("IR_21 (inner race 0.021\")", "ir_21.npz",  20, True),
        ("OR_7  (outer race 0.007\")", "or_7.npz",   30, True),
        ("Ball_7 (ball 0.007\")",      "ball_7.npz", None, False),
    ]

    gate_results = {}
    for label, fname, alarm_limit, obligatorio in faults:
        data = load_ticks(data_dir / fname)
        fa, mean_score = eval_fault(lib, data, mean_f32, inv_cov_f32, k, h)
        alarm_str = str(fa) if fa is not None else "—"
        pasa = "n/a"
        if alarm_limit is not None:
            pasa = "PASA" if (fa is not None and fa <= alarm_limit) else "FALLA"
            gate_results[fname] = (fa is not None and fa <= alarm_limit)
        line = (f"  {label}: alarm_tick={alarm_str}  "
                f"score_mean={mean_score:.3f}  "
                f"ticks={len(data)}  gate={pasa}")
        lines.append(line)
        print(line)

    lines.append("")
    lines.append("=" * 70)
    lines.append("GATE (mismos criterios pre-registrados que 2D):")
    g_fpr  = fpr < 0.05
    g_ir7  = gate_results.get("ir_7.npz",  False)
    g_ir21 = gate_results.get("ir_21.npz", False)
    g_or7  = gate_results.get("or_7.npz",  False)
    success = g_fpr and g_ir7 and g_ir21 and g_or7

    for desc, pasa in [
        (f"FPR < 5%     ({fpr*100:.2f}%)", g_fpr),
        (f"IR_7  alarma ≤30 ticks",        g_ir7),
        (f"IR_21 alarma ≤20 ticks",        g_ir21),
        (f"OR_7  alarma ≤30 ticks",        g_or7),
    ]:
        l = f"  {desc}: {'PASA' if pasa else 'FALLA'}"
        lines.append(l)
        print(l)

    verdict = "ÉXITO" if success else "FRACASO"
    lines.append(f"\n  VEREDICTO FINAL: {verdict}")
    print(f"\n  VEREDICTO FINAL: {verdict}")

    out = pathlib.Path(__file__).parent / out_file
    out.write_text("\n".join(lines))
    print(f"\nResultados → {out}")
    return success

def main():
    p = argparse.ArgumentParser(description="VIGIL 3D CWRU harness")
    p.add_argument("--data-dir", default=str(DATA_DIR), type=pathlib.Path)
    args = p.parse_args()
    ok = run(args.data_dir)
    sys.exit(0 if ok else 1)

if __name__ == "__main__":
    main()
