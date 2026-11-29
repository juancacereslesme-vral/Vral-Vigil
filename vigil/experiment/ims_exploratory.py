#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Análisis EXPLORATORIO sobre NASA IMS, posterior al preregistro.

No sustituye al resultado confirmatorio (ims_validation.py): se diseñó
después de verlo, para entender por qué falló el criterio de falsas alarmas.
Cualquier conclusión necesita confirmarse en otro dataset con un protocolo
nuevo.

Variantes (mismo calibrador, misma ventana de 24 h, mismo objetivo de 30 días):
  P   protocolo: variables absolutas por rodamiento.
  CM  modo común rechazado: a cada variable se le resta la mediana de los
      cuatro rodamientos en esa captura (paradas, cambios de carga o de
      temperatura afectan a todos; un fallo, a uno).
Para cada una se cuentan alarmas tick a tick (como en el protocolo) y
episodios: una alarma abre un episodio si la anterior fue hace más de 24 h
(lo que vería un operador con alarmas enclavadas).

Uso: python3 vigil/experiment/ims_exploratory.py --out-dir DIR
(DIR con los ims_features_<n>.npz que deja ims_validation.py)
"""
import argparse, pathlib, sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ims_validation as M   # noqa: E402

EPISODE_GAP_H = 24.0


def episodes(te, alarms):
    idx = np.flatnonzero(alarms)
    if len(idx) == 0:
        return 0
    gaps = np.diff(te[idx]) / 3600.0
    return int(1 + np.sum(gaps > EPISODE_GAP_H))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    out = pathlib.Path(args.out_dir)
    fn = M.load_kernel(out)
    variants = {
        "P": lambda x: x,
        "CM": lambda x: x - np.median(x, axis=1, keepdims=True),
    }
    for vname, transform in variants.items():
        print("\n=== Variante {} ===".format(vname))
        healthy = {}
        for test, cfg in M.TESTS.items():
            z = np.load(out / "ims_features_{}.npz".format(test))
            t, x = z["t"], transform(z["x"])
            for j, bearing in enumerate(range(1, 5)):
                _, te, al = M.evaluate_bearing(fn, t, x[:, j, :])
                failed = cfg["failed"].get(bearing)
                for method, a in al.items():
                    s = M.summarize(te, a, t[-1], t[0])
                    ep = episodes(te, a)
                    if failed:
                        if method in ("VRAL", "B3 Isolation Forest", "B1 media+3σ RMS"):
                            print("  E{}-R{} {:<17s} {:<22s} 1a alarma {:>7s} h  antelación {:>7s} h".format(
                                test, bearing, "(" + failed + ")", method,
                                "-" if s["first_alarm_h"] is None else "{:.1f}".format(s["first_alarm_h"]),
                                "-" if s["lead_h"] is None else "{:.1f}".format(s["lead_h"])))
                    else:
                        h = healthy.setdefault(method, [0, 0, 0.0])
                        h[0] += s["n_alarms"]; h[1] += ep; h[2] += s["days"]
        for method, (n, ep, days) in healthy.items():
            print("  sanos {:<22s} {:5d} alarmas ({:6.2f}/día)  {:3d} episodios ({:.3f}/día)".format(
                method, n, n / days, ep, ep / days))
        print("  esperadas con el objetivo (1 cada 30 días): {:.1f}".format(
            next(iter(healthy.values()))[2] / 30))


if __name__ == "__main__":
    main()
