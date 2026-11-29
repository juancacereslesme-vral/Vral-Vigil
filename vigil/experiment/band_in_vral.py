#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""EXPLORATORIO: la lógica de bandas (B1, media + 3σ sobre RMS) compilada con VRAL.

Tras la prueba preregistrada v2, el detector Mahalanobis + CUSUM quedó por
detrás de la banda media + 3σ. Este script comprueba que la banda se puede
escribir en VRAL tal como está (vigil/band_4d.vral) y que el binario compilado
reproduce tick a tick las alarmas de la implementación en Python (B1), con la
misma supervisión, sobre los ensayos de FEMTO y XJTU-SY.

Uso: python3 vigil/experiment/band_in_vral.py --dataset femto --data DIR --out-dir OUT
"""
import argparse, ctypes, pathlib, subprocess, sys

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import rtf_validation as R   # noqa: E402


def compile_band(out):
    so = out / "band_4d.so"
    r = subprocess.run([sys.executable, str(ROOT / "vralc" / "src" / "compiler.py"),
                        str(ROOT / "vigil" / "band_4d.vral"), "--emit-lib", "-o", str(so)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("vralc: " + r.stdout + r.stderr)
    fn = ctypes.CDLL(str(so)).band4d_transition
    fn.restype = ctypes.c_int8
    fn.argtypes = [ctypes.POINTER(ctypes.c_float), ctypes.c_float, ctypes.c_float]
    return fn


class VralBand(R.RmsSigma):
    """Mismos límites que B1; la decisión la toma el kernel compilado."""
    fn = None

    def step(self, x):
        p = np.ascontiguousarray(x, dtype=np.float32)
        return VralBand.fn(p.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
                           ctypes.c_float(self.lim[0]), ctypes.c_float(self.lim[1])) == 2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", required=True, choices=["femto", "xjtu"])
    ap.add_argument("--data", required=True)
    ap.add_argument("--out-dir", required=True)
    a = ap.parse_args()
    out = pathlib.Path(a.out_dir)
    VralBand.fn = compile_band(out)
    runs = {"femto": R.load_femto, "xjtu": R.load_xjtu}[a.dataset](pathlib.Path(a.data), out)
    if not runs:                       # crudos ya borrados: variables desde la caché
        runs = []
        for f in sorted(out.glob("{}_*.npz".format(a.dataset))):
            z = np.load(f)
            runs.append({"name": f.stem, "t": z["t"], "X": z["X"], "failed": True, "group": None})
    same = diff = 0
    for run in runs:
        rp = R.evaluate(run, R.RmsSigma)
        rv = R.evaluate(run, VralBand)
        keys = ("false_episodes", "detected", "first_detection_h", "raw_alarms")
        ok = all(rp[k] == rv[k] for k in keys)
        same += ok; diff += not ok
        if not ok:
            print("DIFIERE", run["name"], {k: (rp[k], rv[k]) for k in keys})
    print("{}: {} ensayos idénticos, {} con diferencias (banda en Python frente a banda compilada por VRAL)".format(
        a.dataset, same, diff))


if __name__ == "__main__":
    main()
