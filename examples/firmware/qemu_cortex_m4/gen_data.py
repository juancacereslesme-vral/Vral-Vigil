#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Genera data.h para la demo de Cortex-M4F con datos reales de NASA IMS.

Rodamiento 1 del ensayo 2 (falla por pista exterior). Calibra como el
preregistro (primeras 24 h, una falsa alarma cada 30 días), calcula con la
.so de Linux los veredictos esperados para todas las capturas posteriores, y
embebe dos capturas crudas (la primera y la última) con sus variables
calculadas en el host, para comparar el cálculo de variables del firmware.

Uso: python3 gen_data.py --features DIR/ims_features_2.npz --raw DIR/2nd_test
                         --kernel DIR/vral_2d.so -o data.h
"""
import argparse, ctypes, math, pathlib, sys

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "vigil" / "experiment"))
import ims_validation as M   # noqa: E402

BEARING = 0   # columna del rodamiento 1 en las variables (canal 0 del ensayo 2)


def c_float(v) -> str:
    s = "{:.9g}".format(float(v))
    return (s if ("." in s or "e" in s or "n" in s) else s + ".0") + "f"   # "0" → "0.0f"


def c_floats(name, vals, per_line=6):
    body = ",\n    ".join(", ".join(c_float(v) for v in vals[i:i + per_line])
                          for i in range(0, len(vals), per_line))
    return "static const float {}[{}] = {{\n    {}\n}};\n".format(name, len(vals), body)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--features", required=True)
    ap.add_argument("--raw", required=True)
    ap.add_argument("--kernel", required=True)
    ap.add_argument("-o", "--out", default=str(HERE / "data.h"))
    a = ap.parse_args()

    z = np.load(a.features)
    t, x = z["t"], z["x"][:, BEARING, :]
    ref = t < t[0] + M.REF_HOURS * 3600
    xr, xe, te = x[ref], x[~ref], t[~ref]
    half = len(xr) // 2
    cal, held = xr[:half], xr[half:]
    _, inv_cov, _ = M.vcal._oas_cov(cal)
    mean = cal.mean(axis=0)
    scores = np.array([M.vcal._mahal(v, mean, inv_cov) for v in held])
    arl0, _, _ = M.vcal.resolve_arl0(false_alarm_every_s=M.TARGET_S, tick_period=M.TICK_S)
    cus = M.vcal._calibrate_cusum(scores, M.DECAY, len(cal), 2, arl0, M.K_SIGMA)

    fn = ctypes.CDLL(a.kernel).motorhealthcwru_transition
    fn.restype = ctypes.c_int8
    fn.argtypes = [ctypes.POINTER(ctypes.c_float)] * 3 + [ctypes.c_float] * 3 + [ctypes.POINTER(ctypes.c_float)]
    expected = M.run_vral(fn, xe, mean, inv_cov, cus["k"], cus["h"]).astype(np.int8) + 1

    files = sorted(f for f in pathlib.Path(a.raw).iterdir() if M._NAME.match(f.name))
    raws = []
    for f in (files[0], files[-1]):
        col = np.loadtxt(f, usecols=[BEARING], dtype=np.float64)
        raws.append((f.name, col.astype(np.float32), M._features_of((str(f), [BEARING], 4))[0]))

    lines = ["/* Generado por gen_data.py — NASA IMS ensayo 2, rodamiento 1. No editar. */",
             "#define N_TICKS {}".format(len(xe)), "#define N_RAW {}".format(len(raws[0][1])),
             "static const float MODEL_MEAN[2] = {{{}, {}}};".format(*map(c_float, mean)),
             "static const float MODEL_INV_COV[4] = {{{}, {}, {}, {}}};".format(
                 *map(c_float, inv_cov.flatten())),
             "static const float MODEL_K = {}, MODEL_H = {}, MODEL_DECAY = {};".format(
                 c_float(cus["k"]), c_float(cus["h"]), c_float(M.DECAY)),
             c_floats("TICK_HOURS", (te - t[0]) / 3600),
             c_floats("FEATURES", xe.astype(np.float32).flatten()),
             "static const signed char EXPECTED[{}] = {{{}}};".format(
                 len(expected), ", ".join(str(int(v)) for v in expected))]
    for i, (name, col, feats) in enumerate(raws):
        lines.append("/* captura {} */".format(name))
        lines.append(c_floats("RAW{}".format(i), col, per_line=8))
        lines.append("static const float RAW{}_HOST_FEATURES[2] = {{{}, {}}};".format(
            i, c_float(feats[0]), c_float(feats[1])))
    pathlib.Path(a.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("data.h: {} ticks, k={:.4f} h={:.4f}, primera alarma esperada en el tick {}".format(
        len(xe), cus["k"], cus["h"], int(np.argmax(expected == 2)) if (expected == 2).any() else None))


if __name__ == "__main__":
    main()
