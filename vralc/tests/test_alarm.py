# SPDX-License-Identifier: AGPL-3.0-only
"""Bloque `alarm` (vralc/src/alarm.py, docs/ALARM.md).

- Sintaxis y errores del bloque.
- La traducción al núcleo pasa el verificador y su @transition no tiene saltos.
- La semántica de referencia: persistencia, histéresis, precedencia, capturas
  inválidas, velocidad fuera de rango y línea base por banda.
- Integración (clang): el binario compilado y la referencia dan, captura a
  captura, el mismo veredicto y el mismo estado, bit a bit.
"""
import ctypes, os, re, shutil, struct, sys, tempfile

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

import alarm as A                      # noqa: E402
import rules_table as T                # noqa: E402
from parser import parse_source_multi   # noqa: E402
from verifier import verify, VerifierError   # noqa: E402
from codegen import generate            # noqa: E402

EXAMPLE = os.path.join(HERE, "..", "..", "examples", "alarm_rodamiento.vral")
EXAMPLE_TABLE = os.path.join(HERE, "..", "..", "examples", "reglas_rodamiento.csv")


def example_text():
    return A.EXAMPLE_RODAMIENTO


@pytest.mark.skipif(not os.path.exists(EXAMPLE), reason="examples/ no está (imagen Docker)")
def test_embedded_example_matches_examples_file():
    with open(EXAMPLE, encoding="utf-8") as f:
        assert f.read() == A.EXAMPLE_RODAMIENTO   # en modo texto, CRLF ya llega como LF


def spec_text(body, name="Prueba"):
    return "alarm {}\n{}\nend\n".format(name, body)


SIMPLE = spec_text("""
    signals a b
    tick 10 s
    alert  when any > 2 x baseline for 30 s
    danger when any > 4 x baseline for 20 s
    clear  when all < 1.5 x baseline for 40 s
""")

MODEL_SIMPLE = {"base_a_0": 1.0, "base_b_0": 2.0}


# ── Sintaxis ─────────────────────────────────────────────────────────────────

def test_parse_example():
    s = A.parse_alarm(example_text())
    assert s.name == "Rodamiento"
    assert s.signals == ["rms_h", "rms_v"] and s.speed == "rpm"
    assert s.tick_s == 10.0 and s.bands == [500.0, 700.0, 900.0, 1100.0]
    # 5 min / 10 s = 30 capturas; 1 min = 6; 10 min = 60
    assert (s.alert.ticks, s.danger.ticks, s.clear.ticks) == (30, 6, 60)
    assert s.verdicts == ["NORMAL", "ALERTA", "PELIGRO", "INVALIDO", "FUERA_DE_RANGO"]
    assert s.model_fields() == ["base_rms_h_0", "base_rms_h_1", "base_rms_h_2",
                                "base_rms_v_0", "base_rms_v_1", "base_rms_v_2"]


def test_duration_rounds_up_and_ticks():
    s = A.parse_alarm(spec_text("""
        signals a
        tick 1 min
        alert when any > 2 x baseline for 90 s
        clear when all < 1 x baseline for 3 ticks
    """))
    assert s.alert.ticks == 2      # 90 s / 60 s = 1.5 -> 2 capturas (no se acorta)
    assert s.clear.ticks == 3
    s = A.parse_alarm(spec_text("signals a\ntick 1 s\nalert when any > 2 x baseline\n"
                                "clear when all < 1 x baseline"))
    assert s.alert.ticks == 1 and s.clear.ticks == 1   # sin 'for': inmediato


@pytest.mark.parametrize("body,msg", [
    ("tick 1 s\nalert when any > 2 x baseline\nclear when all < 1 x baseline", "signals"),
    ("signals a\nalert when any > 2 x baseline\nclear when all < 1 x baseline", "tick"),
    ("signals a\ntick 1 s\nclear when all < 1 x baseline", "alert"),
    ("signals a\ntick 1 s\nalert when any > 2 x baseline", "clear"),
    ("signals a\ntick 1 s\nalert when any > 2 x baseline\nclear when all < 3 x baseline", "despeje"),
    ("signals a\ntick 1 s\nalert when any > 2 x baseline\ndanger when any > 1 x baseline\n"
     "clear when all < 1 x baseline", "peligro"),
    ("signals a\nspeed v\ntick 1 s\nalert when any > 2 x baseline\nclear when all < 1 x baseline", "bands"),
    ("signals a\nbands 1 2\ntick 1 s\nalert when any > 2 x baseline\nclear when all < 1 x baseline", "bands"),
    ("signals a\nspeed v\nbands 2 1\ntick 1 s\nalert when any > 2 x baseline\n"
     "clear when all < 1 x baseline", "crecientes"),
    ("signals a a\ntick 1 s\nalert when any > 2 x baseline\nclear when all < 1 x baseline", "repetidas"),
    ("signals state\ntick 1 s\nalert when any > 2 x baseline\nclear when all < 1 x baseline", "no válido"),
    ("signals a\ntick 1 s\nalert when all > 2 x baseline\nclear when all < 1 x baseline", "any"),
    ("signals a\ntick 1 s\nalert when any > 2 x baseline for 5 days\nclear when all < 1 x baseline", "unidad"),
    ("signals a\ntick 1 s\nalert when any > -2 x baseline\nclear when all < 1 x baseline", "positivo"),
    ("signals a\ntick 1 s\nalert when any > 2 x baseline\nclear when all < 1 x baseline\nfoo 1", "foo"),
])
def test_parse_errors(body, msg):
    with pytest.raises(A.AlarmError, match=msg):
        A.parse_alarm(spec_text(body))


def test_missing_end_and_trailing_text():
    with pytest.raises(A.AlarmError, match="end"):
        A.parse_alarm("alarm X\nsignals a\n")
    with pytest.raises(A.AlarmError, match="después"):
        A.parse_alarm(SIMPLE + "signals b\n")


def test_non_alarm_source_passes_through():
    core = "domain D\n    verdicts A B\nend\n"
    assert not A.is_alarm_source(core)
    assert A.desugar(core) == core
    assert A.is_alarm_source("// comentario\n\nalarm X\n")


def test_literals_are_float32_exact():
    # 1.1 no es representable en float32: el literal emitido es su float32 exacto
    lit = A._f(1.1)
    assert struct.unpack("<f", struct.pack("<f", float(lit)))[0] == float(lit)
    assert float(lit) == float(np.float32(1.1))
    assert A._f(30) == "30.0" and "e" not in A._f(1e-7)


# ── Traducción al núcleo ─────────────────────────────────────────────────────

def _transition_body(ir):
    m = re.search(r"define\s+(?:internal\s+)?\w+\s+@transition\(.*?\n(.*?)\n\}", ir, re.DOTALL)
    assert m, "no se encontró @transition"
    return m.group(1)


@pytest.mark.parametrize("text", [SIMPLE, None])
def test_core_verifies_and_transition_is_branchless(text):
    core = A.desugar(text or example_text())
    (prog,) = parse_source_multi(core, "alarm.vral")
    verify(prog)
    for triple in ("x86_64-pc-linux-gnu", "thumbv7em-none-eabihf", "thumbv6m-none-eabi"):
        body = _transition_body(generate(prog, emit_lib=True, target=triple))
        assert not re.search(r"\bbr\b", body), triple
        assert not re.search(r"call\s+\S+\s+@(?!llvm\.)", body), triple   # solo intrínsecos LLVM


def test_ind_requires_a_condition():
    core = A.desugar(SIMPLE).replace("ind(hi > 2.0)", "ind(hi)")
    (prog,) = parse_source_multi(core, "x.vral")
    with pytest.raises(VerifierError, match="ind"):
        verify(prog)


# ── Semántica de referencia ──────────────────────────────────────────────────

def run(ref, rows):
    return [ref.step(r) for r in rows]


def test_persistence_needs_consecutive_captures():
    ref = A.Reference(A.parse_alarm(SIMPLE), MODEL_SIMPLE)   # alerta: 3 capturas
    over, ok = [2.5, 1.0], [1.0, 1.0]
    assert run(ref, [over, over, ok]) == ["NORMAL"] * 3        # 2 seguidas no bastan
    assert run(ref, [over, over, over]) == ["NORMAL", "NORMAL", "ALERTA"]


def test_strict_thresholds():
    ref = A.Reference(A.parse_alarm(SIMPLE), MODEL_SIMPLE)
    at = [2.0, 0.0]                                            # exactamente 2x: no supera
    assert run(ref, [at] * 5) == ["NORMAL"] * 5


def test_hysteresis_and_clear():
    ref = A.Reference(A.parse_alarm(SIMPLE), MODEL_SIMPLE)     # despeje: 4 capturas < 1.5x
    over, mid, low = [2.5, 1.0], [1.7, 1.0], [1.0, 1.0]
    v = run(ref, [over] * 3 + [mid] * 10)                      # entre 1.5x y 2x: sigue enclavada
    assert v[2:] == ["ALERTA"] * 11
    v = run(ref, [low] * 3 + [mid] + [low] * 4)                # el despeje también exige seguidas
    assert v == ["ALERTA"] * 7 + ["NORMAL"]


def test_danger_has_precedence_and_clears_together():
    ref = A.Reference(A.parse_alarm(SIMPLE), MODEL_SIMPLE)     # peligro: 2 capturas > 4x
    big, low = [5.0, 1.0], [1.0, 1.0]
    assert run(ref, [big, big, big]) == ["NORMAL", "PELIGRO", "PELIGRO"]
    assert run(ref, [low] * 4) == ["PELIGRO"] * 3 + ["NORMAL"]
    assert ref.state_vector() == [0.0, 0.0, 4.0, 0.0, 0.0]


def test_invalid_capture_resets_counters_but_keeps_latch():
    ref = A.Reference(A.parse_alarm(SIMPLE), MODEL_SIMPLE)
    over, nan = [2.5, 1.0], [float("nan"), 1.0]
    assert run(ref, [over, over, nan, over]) == ["NORMAL", "NORMAL", "INVALIDO", "NORMAL"]
    run(ref, [over, over])
    assert ref.step([2.5, 1.0]) == "ALERTA"
    assert ref.step([float("inf"), 1.0]) == "ALERTA"           # una alarma activa no se oculta


def _speed_spec(bands):
    return A.parse_alarm(spec_text("""
        signals rms
        speed rpm
        tick 10 s
        bands {}
        alert when any > 2 x baseline for 30 s
        clear when all < 1.5 x baseline for 30 s
    """.format(bands)))


def test_out_of_range_speed():
    spec = _speed_spec("500 700 900")
    ref = A.Reference(spec, {"base_rms_0": 1.0, "base_rms_1": 2.0})
    assert ref.step([1.0, 500.0]) == "FUERA_DE_RANGO"          # bandas (e_k, e_k+1]
    assert ref.step([1.0, 700.0]) == "NORMAL"                  # 700 es de la banda 0
    assert ref.step([1.0, 950.0]) == "FUERA_DE_RANGO"
    assert ref.state_vector()[:3] == [0.0, 0.0, 0.0]


def test_speed_bands_avoid_false_alarm_when_speed_changes():
    """Un rodamiento sano cuya vibración crece con el cuadrado de la velocidad.
    Con una sola línea base (calibrada a 600 rpm) pasar a 900 rpm dispara la
    alarma; con una línea base por banda, no."""
    rng = np.random.default_rng(1)

    def healthy(rpm, n):
        rms = 0.5 * (rpm / 600.0) ** 2 * (1 + 0.05 * rng.standard_normal(n))
        return np.column_stack([rms, np.full(n, rpm)])

    calib = np.vstack([healthy(600, 200), healthy(800, 200), healthy(1000, 200)])
    trace = np.vstack([healthy(600, 50), healthy(1000, 50), healthy(800, 50)])

    one = _speed_spec("500 1100")
    m1, _ = A.calibrate_baselines(one, healthy(600, 200))
    v1 = run(A.Reference(one, m1), trace)
    assert "ALERTA" in v1

    banded = _speed_spec("500 700 900 1100")
    mb, counts = A.calibrate_baselines(banded, calib)
    assert counts == {0: 200, 1: 200, 2: 200}
    vb = run(A.Reference(banded, mb), trace)
    assert set(vb) == {"NORMAL"}


def test_calibration_needs_enough_data_per_band():
    spec = _speed_spec("500 700 900")
    X = np.column_stack([np.ones(100), np.full(100, 600.0)])   # nada en la banda 1
    with pytest.raises(A.AlarmError, match="banda 1"):
        A.calibrate_baselines(spec, X)


# ── Reglas por punto ─────────────────────────────────────────────────────────

POINTS_AB = spec_text("""
    signals a b
    tick 10 s
    point a alert > 2 x baseline for 30 s, clear < 1.5 x baseline for 10 s
    point b alert > 3 x baseline for 10 s, danger > 5 x baseline for 20 s, clear < 1 x baseline for 20 s
""")


def test_points_have_their_own_thresholds_and_counters():
    spec = A.parse_alarm(POINTS_AB)
    assert spec.state_fields() == ["ca_a", "cc_a", "aa_a", "ca_b", "cd_b", "cc_b", "aa_b", "ad_b"]
    assert spec.verdicts == ["NORMAL", "ALERTA", "PELIGRO", "INVALIDO"]
    ref = A.Reference(spec, {"base_a_0": 1.0, "base_b_0": 1.0})
    # 2.5x supera la alerta de 'a' (2x) pero no la de 'b' (3x)
    assert run(ref, [[2.5, 2.5]] * 3) == ["NORMAL", "NORMAL", "ALERTA"]
    assert ref.state["aa_a"] == 1.0 and ref.state["aa_b"] == 0.0
    # 'b' alerta en una captura; su peligro necesita 2
    ref = A.Reference(spec, {"base_a_0": 1.0, "base_b_0": 1.0})
    assert run(ref, [[1.0, 6.0], [1.0, 6.0]]) == ["ALERTA", "PELIGRO"]


def test_points_do_not_add_up_alternating_signals():
    """Con reglas comunes, 'alguna señal' cuenta seguidas aunque se alternen;
    por punto, cada señal tiene que superar su umbral seguida."""
    common = A.Reference(A.parse_alarm(SIMPLE), {"base_a_0": 1.0, "base_b_0": 1.0})
    points = A.Reference(A.parse_alarm(spec_text("""
        signals a b
        tick 10 s
        point a alert > 2 x baseline for 30 s, clear < 1.5 x baseline for 40 s
        point b alert > 2 x baseline for 30 s, clear < 1.5 x baseline for 40 s
    """)), {"base_a_0": 1.0, "base_b_0": 1.0})
    alternating = [[2.5, 1.0], [1.0, 2.5], [2.5, 1.0]]
    assert run(common, alternating)[-1] == "ALERTA"
    assert run(points, alternating) == ["NORMAL"] * 3


def test_points_invalid_signal_only_resets_its_own_point():
    ref = A.Reference(A.parse_alarm(POINTS_AB), {"base_a_0": 1.0, "base_b_0": 1.0})
    run(ref, [[2.5, 1.0], [2.5, 1.0]])
    assert ref.step([2.5, float("nan")]) == "ALERTA"     # 'a' sigue contando: 3 seguidas
    ref = A.Reference(A.parse_alarm(POINTS_AB), {"base_a_0": 1.0, "base_b_0": 1.0})
    run(ref, [[2.5, 1.0], [2.5, 1.0]])
    assert ref.step([float("nan"), 1.0]) == "INVALIDO"   # 'a' se reinicia
    assert ref.state["ca_a"] == 0.0


@pytest.mark.parametrize("body,msg", [
    ("signals a\ntick 1 s\npoint a alert > 2 x baseline", "clear"),
    ("signals a\ntick 1 s\npoint z alert > 2 x baseline, clear < 1 x baseline", "no es una señal"),
    ("signals a b\ntick 1 s\npoint a alert > 2 x baseline, clear < 1 x baseline", "no tienen"),
    ("signals a\ntick 1 s\npoint a alert > 2 x baseline, clear < 3 x baseline", "despeje de 'a'"),
    ("signals a\ntick 1 s\npoint a alert > 2 x baseline, clear < 1 x baseline\n"
     "alert when any > 2 x baseline", "no se mezclan"),
    ("signals a\ntick 1 s\npoint a alert < 2 x baseline, clear < 1 x baseline", "alert >"),
    ("signals a\ntick 1 s\npoint a alert > 2 x baseline, alert > 3 x, clear < 1 x", "repetido"),
])
def test_point_errors(body, msg):
    with pytest.raises(A.AlarmError, match=msg):
        A.parse_alarm(spec_text(body))


# ── Tabla de reglas ──────────────────────────────────────────────────────────

@pytest.mark.skipif(not os.path.exists(EXAMPLE_TABLE), reason="examples/ no está (imagen Docker)")
def test_embedded_table_matches_examples_file():
    with open(EXAMPLE_TABLE, encoding="utf-8") as f:
        assert f.read() == T.EXAMPLE_TABLA


def test_example_table():
    assert T.is_table_source(T.EXAMPLE_TABLA)
    spec = A.parse_any(T.EXAMPLE_TABLA)
    assert spec.name == "Rodamiento_motor_3"
    assert spec.signals == ["rms_horizontal", "rms_vertical", "rms_axial"]
    assert spec.speed == "rpm" and spec.bands == [500.0, 700.0, 900.0, 1100.0]
    h, ax = spec.points["rms_horizontal"], spec.points["rms_axial"]
    assert (h.alert.factor, h.alert.ticks, h.danger.factor, h.danger.ticks) == (2.0, 6, 4.0, 3)
    assert (h.clear.factor, h.clear.ticks) == (1.5, 60)
    assert (ax.alert.factor, ax.alert.ticks, ax.danger) == (2.5, 12, None)   # peligro vacío
    block = T.table_to_block(T.EXAMPLE_TABLA)
    assert "rms_horizontal <- 'RMS horizontal' (fila 9)" in block


def _table(rows, sep=";"):
    return "\n".join(sep.join(r) for r in rows) + "\n"


def test_table_separators_decimal_comma_bom_and_comments():
    rows = [["tick", "1 min"], ["señal", "alerta", "despeje", "despeje durante"],
            ["Temperatura cojinete", "1,25", "1,1", "5 capturas"]]
    for sep in (";", "\t"):
        spec = A.parse_any("﻿# comentario\n" + _table(rows, sep))
        p = spec.points["temperatura_cojinete"]
        assert (p.alert.factor, p.clear.factor, p.clear.ticks, spec.name) == (1.25, 1.1, 5, "Alarma")
    csv_text = 'tick,1 min\nsignal,alert,clear\nT1,"1,25",1.1\n'
    p = A.parse_any(csv_text).points["t1"]
    assert (p.alert.factor, p.clear.factor) == (1.25, 1.1)


def test_table_combined_duration_headers():
    spec = A.parse_any(_table([["tick", "10 s"],
                               ["señal", "alerta", "alerta durante", "despeje", "retardo despeje"],
                               ["x", "2", "30 s", "1,5", "1 min"]]))
    assert spec.signals == ["s_x"]          # 'x' es palabra reservada: se prefija
    p = spec.points["s_x"]
    assert (p.alert.ticks, p.clear.ticks) == (3, 6)


@pytest.mark.parametrize("rows,msg", [
    ([["señal", "alerta", "despeje"], ["a", "2", "1"]], "tick"),
    ([["tick", "1 s"]], "cabecera"),
    ([["tick", "1 s"], ["señal", "alerta", "despeje"]], "ninguna regla"),
    ([["tick", "1 s"], ["señal", "alerta", "umbral", "despeje"], ["a", "2", "3", "1"]], "columna 'umbral'"),
    ([["tick", "1 s"], ["señal", "alerta"], ["a", "2"]], "despeje"),
    ([["tick", "1 s"], ["señal", "alerta", "despeje"], ["a", "2", "3"]], "fila 3: el despeje"),
    ([["tick", "1 s"], ["señal", "alerta", "peligro", "despeje"], ["a", "2", "1,5", "1"]], "fila 3: el peligro"),
    ([["tick", "1 s"], ["señal", "alerta", "durante", "despeje"], ["a", "2", "5 dias", "1"]], "unidad"),
    ([["tick", "1 s"], ["señal", "alerta", "durante", "despeje"], ["a", "2", "5", "1"]], "unidad"),
    ([["tick", "1 s"], ["señal", "alerta", "despeje"], ["a", "dos", "1"]], "número"),
    ([["tick", "1 s"], ["señal", "alerta", "despeje"], ["a", "2", "1", "9"]], "más columnas"),
    ([["tick", "1 s"], ["velocidad", "rpm"], ["señal", "alerta", "despeje"], ["a", "2", "1"]], "juntas"),
    ([["tick", "1 s"], ["señal", "alerta", "despeje"], ["RMS-1", "2", "1"], ["rms 1", "2", "1"]], "coincide"),
    ([["tick", "1 s"], ["señal", "alerta", "durante", "despeje"], ["a", "", "1 s", "1"]], "duración"),
    ([["tick", "1 s"], ["frecuencia", "1"], ["señal", "alerta", "despeje"]], "no es un ajuste"),
])
def test_table_errors(rows, msg):
    with pytest.raises(A.AlarmError, match=msg):
        A.parse_any(_table(rows))


def test_compiler_reads_excel_ansi_csv():
    """Excel en español guarda "CSV (delimitado por comas)" en Windows-1252."""
    from compiler import read_source
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "reglas.csv")
        with open(path, "w", encoding="cp1252") as f:
            f.write(T.EXAMPLE_TABLA)
        text = read_source(path)
    assert "señal" in text
    assert A.parse_any(text).signals == ["rms_horizontal", "rms_vertical", "rms_axial"]


def test_table_detection_does_not_catch_other_sources():
    assert not T.is_table_source(_table([["frecuencia", "1"], ["señal", "alerta", "despeje"]]))
    assert not T.is_table_source(A.EXAMPLE_RODAMIENTO)
    assert not T.is_table_source("domain D\n    verdicts A B\nend\n")
    assert A.parse_any("domain D\n    verdicts A B\nend\n") is None


def test_table_core_verifies_and_is_branchless():
    core = A.desugar(T.EXAMPLE_TABLA)
    (prog,) = parse_source_multi(core, "tabla.vral")
    verify(prog)
    for triple in ("x86_64-pc-linux-gnu", "thumbv7em-none-eabihf", "thumbv6m-none-eabi"):
        body = _transition_body(generate(prog, emit_lib=True, target=triple))
        assert not re.search(r"\bbr\b", body), triple


# ── Integración: binario compilado frente a la referencia ───────────────────

def _factors(spec):
    rules = [spec.alert, spec.danger, spec.clear] if spec.points is None else         [r for p in spec.points.values() for r in (p.alert, p.danger, p.clear)]
    return sorted({r.factor for r in rules if r})


def _random_trace(spec, model, n, rng):
    """Capturas que pasan por todos los casos: normal, sobre cada umbral,
    exactamente en los umbrales y en los bordes de banda, NaN, inf y velocidad
    fuera de rango. Se generan por tramos para que la persistencia se ejercite:
    - tranquilos (todo por debajo del despeje, sin capturas inválidas y largos),
      para que las alarmas se despejen y la siguiente pueda ser solo ALERTA;
    - con el mismo nivel en todas las señales;
    - con un nivel distinto en cada señal (reglas por punto)."""
    rows = []
    levels = [0.5, 1.2, 1.8, 3.0, 5.0] + _factors(spec)
    while len(rows) < n:
        k = int(rng.integers(spec.n_bands))
        mode = rng.choice(["quiet", "same", "each"], p=[0.35, 0.25, 0.40])
        if spec.speed:
            lo, hi = spec.bands[k], spec.bands[k + 1]
            inside = lo + (hi - lo) * (0.05 + 0.9 * rng.random())
            speed = inside if mode == "quiet" else float(rng.choice(
                [inside, hi, lo, spec.bands[0] - 1.0, spec.bands[-1] + 1.0]))
        if mode == "quiet":
            level = [0.5] * len(spec.signals)
            length, p_bad = int(rng.integers(60, 200)), 0.0
        else:
            one = float(rng.choice(levels))
            level = [one if mode == "same" else float(rng.choice(levels)) for _ in spec.signals]
            length, p_bad = int(rng.integers(1, 80)), 0.02
        for _ in range(length):
            row = []
            for j, s in enumerate(spec.signals):
                base = model["base_{}_{}".format(s, k)]
                jitter = 1.0 if rng.random() < 0.3 else float(1 + 0.1 * rng.standard_normal())
                row.append(np.float32(level[j] * jitter) * np.float32(base))
            if rng.random() < p_bad:
                row[int(rng.integers(len(row)))] = float(rng.choice([np.nan, np.inf, -np.inf]))
            if spec.speed:
                row.append(speed if rng.random() > p_bad / 2 else float("nan"))
            rows.append(row)
    return np.array(rows[:n], dtype=np.float32)


def test_random_trace_covers_every_verdict():
    """La traza de la prueba bit a bit pasa por todos los veredictos (sin clang)."""
    for text in (example_text(), SIMPLE, T.EXAMPLE_TABLA, POINTS_SIMPLE):
        spec = A.parse_any(text)
        rng = np.random.default_rng(2026)
        model = {f: float(np.float32(rng.uniform(0.2, 3.0))) for f in spec.model_fields()}
        ref = A.Reference(spec, model)
        seen = {ref.step(row) for row in _random_trace(spec, model, 20000, rng)}
        assert seen == set(spec.verdicts), (spec.name, seen)


POINTS_SIMPLE = spec_text("""
    signals a b z
    tick 1 s
    point a alert > 2 x baseline for 3 s, danger > 4 x baseline for 2 s, clear < 1.5 x baseline for 4 s
    point b alert > 1.25 x baseline for 5 ticks, clear < 1.1 x baseline
    point z alert > 3 x baseline, clear < 3 x baseline for 2 s
""", name="Puntos")


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("clang") is None, reason="requiere clang")
@pytest.mark.parametrize("which", ["bloque", "simple", "tabla", "puntos"])
def test_compiled_kernel_matches_reference_bit_for_bit(which):
    from compiler import compile_vral
    text = {"bloque": example_text(), "simple": SIMPLE, "tabla": T.EXAMPLE_TABLA,
            "puntos": POINTS_SIMPLE}[which]
    spec = A.parse_any(text)
    rng = np.random.default_rng(2026)
    model = {f: float(np.float32(rng.uniform(0.2, 3.0))) for f in spec.model_fields()}
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "reglas.csv" if which == "tabla" else "alarm.vral")
        with open(src, "w", encoding="utf-8") as f:
            f.write(text)
        so = os.path.join(tmp, "alarm.so")
        assert compile_vral(src, so, emit_lib=True) == 0
        lib = ctypes.CDLL(so)
        fn = getattr(lib, spec.name.lower() + "_transition")
        P = ctypes.POINTER(ctypes.c_float)
        fn.restype = ctypes.c_int8
        fn.argtypes = [P] + [ctypes.c_float] * len(spec.model_fields()) + [P]
        params = [ctypes.c_float(model[f]) for f in spec.model_fields()]
        state = (ctypes.c_float * len(spec.state_fields()))()
        ref = A.Reference(spec, model)
        trace = _random_trace(spec, model, 20000, rng)
        seen = set()
        for i, row in enumerate(trace):
            buf = np.ascontiguousarray(row, dtype=np.float32)
            got = spec.verdicts[fn(buf.ctypes.data_as(P), *params, state) - 1]
            want = ref.step(row)
            seen.add(want)
            assert got == want, "captura {}: binario {} / referencia {}".format(i, got, want)
            assert [struct.pack("<f", v) for v in state] ==                 [struct.pack("<f", v) for v in ref.state_vector()], "estado distinto en la captura {}".format(i)
        assert seen == set(spec.verdicts), "la traza no ejercitó todos los veredictos: {}".format(seen)


# ── Calibración desde un CSV de operación sana ──────────────────────────────

def _healthy_csv(rpms=(600, 800, 1000), n=120, seed=7, extra_bad=0):
    """CSV como el que exporta un registrador: marca de tiempo, nombres
    originales de las señales, ';' y coma decimal. Vibración sana que crece
    con el cuadrado de la velocidad."""
    rng = np.random.default_rng(seed)
    lines = ["# datos sintéticos", "tiempo;RMS horizontal;RMS vertical;RMS axial;rpm"]
    t = 0
    for rpm in rpms:
        for _ in range(n):
            f = (rpm / 600.0) ** 2
            v = [0.50 * f, 0.42 * f, 0.30 * f] * (1 + 0.05 * rng.standard_normal(3))
            cells = [str(t)] + ["{:.4f}".format(x).replace(".", ",") for x in v] + [str(rpm)]
            lines.append(";".join(cells))
            t += 10
    for _ in range(extra_bad):
        lines.append("{};;0,5;0,3;600".format(t))
    return "\n".join(lines) + "\n"


def test_read_data_csv_by_original_names():
    spec = A.parse_any(T.EXAMPLE_TABLA)
    rows, bad = A.read_data_csv(spec, _healthy_csv(extra_bad=3))
    assert len(rows) == 363 and bad == 3
    assert len(rows[0]) == 4                        # 3 señales + rpm; 'tiempo' se ignora
    model, counts = A.calibrate_baselines(spec, rows)
    assert counts == {0: 120, 1: 120, 2: 120}
    assert abs(model["base_rms_horizontal_0"] - 0.5) < 0.02
    assert abs(model["base_rms_horizontal_2"] - 0.5 * (1000 / 600) ** 2) < 0.05


def test_read_data_csv_missing_column():
    spec = A.parse_any(T.EXAMPLE_TABLA)
    with pytest.raises(A.AlarmError, match="rms_axial"):
        A.read_data_csv(spec, "RMS horizontal;RMS vertical;rpm\n1;1;600\n")


def test_baseline_header_and_report():
    spec = A.parse_any(T.EXAMPLE_TABLA)
    rows, bad = A.read_data_csv(spec, _healthy_csv(n=60))
    model, counts = A.calibrate_baselines(spec, rows)
    h = A.baseline_header(spec, model, "sanos.csv")
    vals = re.findall(r"#define RODAMIENTO_MOTOR_3_(BASE_\w+) (\S+)f", h)
    assert [v[0].lower() for v in vals] == spec.model_fields()
    for name, lit in vals:                          # el literal es el float32 exacto
        assert float(np.float32(lit)) == float(np.float32(model[name.lower()]))
    assert "RODAMIENTO_MOTOR_3_BASELINE_ARGS" in h
    r = A.calibration_report(spec, model, counts, len(rows), bad, "sanos.csv")
    assert "banda 1 (700 < rpm ≤ 900): 60 capturas sanas" in r
    assert "AVISO" in r                             # 60 < 100 capturas por banda


def _run_cli(args):
    import subprocess
    vralc = os.path.join(HERE, "..", "src", "compiler.py")
    r = subprocess.run([sys.executable, vralc] + args, capture_output=True, text=True,
                       encoding="utf-8", env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    return r.returncode, r.stdout + r.stderr


def test_cli_calibrates_and_writes_baseline_files():
    import json
    with tempfile.TemporaryDirectory() as tmp:
        rules = os.path.join(tmp, "reglas.csv")
        data = os.path.join(tmp, "sanos.csv")
        with open(rules, "w", encoding="utf-8") as f:
            f.write(T.EXAMPLE_TABLA)
        with open(data, "w", encoding="utf-8") as f:
            f.write(_healthy_csv())
        out = os.path.join(tmp, "rodamiento")
        rc, log = _run_cli([rules, "--data", data, "--emit-ir", "-o", out])
        assert rc == 0, log
        for sfx in ("_baseline.h", "_baseline.json", "_calibracion.txt"):
            assert os.path.exists(out + sfx), sfx
        with open(out + "_baseline.json", encoding="utf-8") as f:
            j = json.load(f)
        assert list(j["model"]) == A.parse_any(T.EXAMPLE_TABLA).model_fields()
        assert "banda 2" in log


def test_cli_does_not_compile_when_a_band_has_no_data():
    with tempfile.TemporaryDirectory() as tmp:
        rules = os.path.join(tmp, "reglas.csv")
        data = os.path.join(tmp, "sanos.csv")
        with open(rules, "w", encoding="utf-8") as f:
            f.write(T.EXAMPLE_TABLA)
        with open(data, "w", encoding="utf-8") as f:
            f.write(_healthy_csv(rpms=(600, 1000)))     # nada entre 700 y 900 rpm
        out = os.path.join(tmp, "rodamiento")
        rc, log = _run_cli([rules, "--data", data, "--emit-ir", "-o", out])
        assert rc == 1 and "banda 1" in log, log
        assert not os.listdir(tmp) or sorted(os.listdir(tmp)) == ["reglas.csv", "sanos.csv"]


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("clang") is None, reason="requiere clang")
def test_end_to_end_table_plus_healthy_data():
    """Tabla + CSV sano -> .so; con la línea base calibrada, la operación sana a
    cualquier velocidad da NORMAL y un fallo (RMS x2.5 durante 2 min) da ALERTA."""
    import json
    with tempfile.TemporaryDirectory() as tmp:
        rules = os.path.join(tmp, "reglas.csv")
        data = os.path.join(tmp, "sanos.csv")
        with open(rules, "w", encoding="utf-8") as f:
            f.write(T.EXAMPLE_TABLA)
        with open(data, "w", encoding="utf-8") as f:
            f.write(_healthy_csv())
        so = os.path.join(tmp, "rodamiento.so")
        rc, log = _run_cli([rules, "--data", data, "--emit-lib", "-o", so])
        assert rc == 0, log
        spec = A.parse_any(T.EXAMPLE_TABLA)
        with open(os.path.join(tmp, "rodamiento_baseline.json"), encoding="utf-8") as f:
            model = json.load(f)["model"]
        lib = ctypes.CDLL(so)
        fn = getattr(lib, spec.name.lower() + "_transition")
        P = ctypes.POINTER(ctypes.c_float)
        fn.restype = ctypes.c_int8
        fn.argtypes = [P] + [ctypes.c_float] * len(spec.model_fields()) + [P]
        params = [ctypes.c_float(model[f]) for f in spec.model_fields()]
        state = (ctypes.c_float * len(spec.state_fields()))()
        rows, _ = A.read_data_csv(spec, _healthy_csv(seed=11))   # otra operación sana

        def verdict(row):
            buf = np.ascontiguousarray(row, dtype=np.float32)
            return spec.verdicts[fn(buf.ctypes.data_as(P), *params, state) - 1]
        assert {verdict(r) for r in rows} == {"NORMAL"}
        fault = [[r[0] * 2.5, r[1], r[2], r[3]] for r in rows[-12:]]   # 2 min a 10 s
        assert [verdict(r) for r in fault][-1] == "ALERTA"
