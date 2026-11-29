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
from parser import parse_source_multi   # noqa: E402
from verifier import verify, VerifierError   # noqa: E402
from codegen import generate            # noqa: E402

EXAMPLE = os.path.join(HERE, "..", "..", "examples", "alarm_rodamiento.vral")


def example_text():
    return A.EXAMPLE_RODAMIENTO


@pytest.mark.skipif(not os.path.exists(EXAMPLE), reason="examples/ no está (imagen Docker)")
def test_embedded_example_matches_examples_file():
    with open(EXAMPLE, encoding="utf-8") as f:
        assert f.read().replace("
", "
") == A.EXAMPLE_RODAMIENTO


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


# ── Integración: binario compilado frente a la referencia ───────────────────

def _random_trace(spec, model, n, rng):
    """Capturas que pasan por todos los casos: normal, sobre cada umbral,
    exactamente en los umbrales y en los bordes de banda, NaN, inf y velocidad
    fuera de rango. Se generan por tramos para que la persistencia se ejercite."""
    rows = []
    edges = spec.bands or [None]
    while len(rows) < n:
        k = int(rng.integers(spec.n_bands))
        if spec.speed:
            lo, hi = spec.bands[k], spec.bands[k + 1]
            speed = float(rng.choice([lo + (hi - lo) * rng.random(), hi, lo,
                                      spec.bands[0] - 1.0, spec.bands[-1] + 1.0]))
        level = float(rng.choice([0.5, 1.2, spec.clear.factor, 1.8, spec.alert.factor, 2.5,
                                  (spec.danger.factor if spec.danger else 3.0), 5.0]))
        for _ in range(int(rng.integers(1, 80))):
            row = []
            for s in spec.signals:
                base = model["base_{}_{}".format(s, k)]
                jitter = 1.0 if rng.random() < 0.3 else float(1 + 0.1 * rng.standard_normal())
                row.append(np.float32(level * jitter) * np.float32(base))
            if rng.random() < 0.02:
                row[int(rng.integers(len(row)))] = float(rng.choice([np.nan, np.inf, -np.inf]))
            if spec.speed:
                row.append(speed if rng.random() > 0.01 else float("nan"))
            rows.append(row)
    return np.array(rows[:n], dtype=np.float32)


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("clang") is None, reason="requiere clang")
@pytest.mark.parametrize("text", [None, SIMPLE])
def test_compiled_kernel_matches_reference_bit_for_bit(text):
    from compiler import compile_vral
    text = text or example_text()
    spec = A.parse_alarm(text)
    rng = np.random.default_rng(2026)
    model = {f: float(np.float32(rng.uniform(0.2, 3.0))) for f in spec.model_fields()}
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "alarm.vral")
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
        state = (ctypes.c_float * len(A.STATE_FIELDS))()
        ref = A.Reference(spec, model)
        trace = _random_trace(spec, model, 20000, rng)
        seen = set()
        for i, row in enumerate(trace):
            buf = np.ascontiguousarray(row, dtype=np.float32)
            got = spec.verdicts[fn(buf.ctypes.data_as(P), *params, state) - 1]
            want = ref.step(row)
            seen.add(want)
            assert got == want, "captura {}: binario {} / referencia {}".format(i, got, want)
            assert [struct.pack("<f", v) for v in state] == \
                [struct.pack("<f", v) for v in ref.state_vector()], "estado distinto en la captura {}".format(i)
        assert seen == set(spec.verdicts), "la traza no ejercitó todos los veredictos: {}".format(seen)
