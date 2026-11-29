# SPDX-License-Identifier: AGPL-3.0-only
"""
Tests de integración para la API VRAL CaaS.

Marcadores:
  (sin marca)    — solo validación de inputs, no llama a clang ni scipy
  @integration   — llama al compilador real o al calibrador; requiere toolchain completo

Correr solo los rápidos:  pytest -m "not integration"
Correr todos:             pytest
"""
import io
import random
import zipfile

import pytest
from fastapi.testclient import TestClient

from api.main import app, _rate_buckets

client = TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def _reset_rate_limit():
    """El TestClient usa una IP fija ('testclient'); sin esto, la suite entera
    comparte un solo bucket de rate limit y los tests posteriores fallan con
    429 en vez de ejercer la lógica que realmente quieren probar."""
    _rate_buckets.clear()
    yield
    _rate_buckets.clear()

# ── Fixtures de datos ─────────────────────────────────────────────────────────

MOTOR_VRAL = """\
domain MotorHealth
    verdicts NORMAL ALERT
    payload Float32[3]
    model Baseline
        mean    Float32[3]
        inv_cov Float32[3,3]
        k       Float32
        h       Float32
        decay   Float32
    end
    state Cusum
        s Float32
    end
    transition c
        score   = mahalanobis(c.payload, model.mean, model.inv_cov)
        state.s := max(0.0, model.decay * state.s + score - model.k)
        state.s > model.h -> ALERT
        else              -> NORMAL
    end
    coherence prev next
        next[0] > 0.0
    end
end
"""

SYNTAX_ERROR_VRAL = """\
domain BadDomain
    verdicts NORMAL, ALERT
    payload Float32[3]
end
"""


def _csv(rows: int = 300, cols: int = 3, seed: int = 42) -> bytes:
    rng = random.Random(seed)
    lines = [",".join(f"f{i}" for i in range(cols))]
    for _ in range(rows):
        lines.append(",".join(f"{1.0 + rng.gauss(0, 0.08):.4f}" for _ in range(cols)))
    return "\n".join(lines).encode()


def _vral_file(content: str = MOTOR_VRAL):
    return ("domain.vral", content.encode(), "text/plain")


def _csv_file(rows: int = 300, cols: int = 3):
    return ("data.csv", _csv(rows, cols), "text/csv")


# ── /v1/health ────────────────────────────────────────────────────────────────

def test_health_ok():
    r = client.get("/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert "version" in body


# ── GET / ─────────────────────────────────────────────────────────────────────

def test_index_html():
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert b"VRAL" in r.content


# ── Security headers ──────────────────────────────────────────────────────────

def test_security_headers():
    r = client.get("/v1/health")
    assert r.headers.get("x-frame-options") == "DENY"
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert "content-security-policy" in r.headers
    assert "referrer-policy" in r.headers


def test_health_alias():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == client.get("/v1/health").json()


def _csp_directives():
    csp = client.get("/v1/health").headers["content-security-policy"]
    return {d.split()[0]: d.split()[1:] for d in csp.split(";") if d.strip()}


def test_csp_allows_every_cdn_script_of_the_landing():
    """Cada <script src> externo de index.html debe caer bajo un prefijo de
    script-src. Antes la CSP solo permitía 'self' y el navegador bloqueaba
    Chart.js y Monaco: la landing quedaba sin gráficos ni editor."""
    import re
    html = client.get("/").text
    srcs = re.findall(r'<script[^>]+src="(https://[^"]+)"', html)
    assert srcs, "la landing ya no carga scripts externos: revisar este test"
    allowed = [s for s in _csp_directives()["script-src"] if s.startswith("https://")]
    for src in srcs:
        assert any(src.startswith(prefix) for prefix in allowed), (src, allowed)


def test_csp_cdn_sources_are_pinned():
    """Nada de 'https:' o 'https://cdn.jsdelivr.net' a secas: solo rutas
    concretas con versión fijada, y Monaco con su CSS, fuente y workers."""
    d = _csp_directives()
    for directive in ("script-src", "style-src", "font-src"):
        for src in d[directive]:
            if src.startswith("https"):
                assert "@" in src and src.endswith("/"), (directive, src)
    assert any("monaco-editor@" in s for s in d["style-src"])
    assert any("monaco-editor@" in s for s in d["font-src"])
    assert "blob:" in d["worker-src"]
    assert d["frame-ancestors"] == ["'none'"]


# ── /v1/compile — validación de inputs ───────────────────────────────────────

def test_ir_invalid_target():
    r = client.post(
        "/v1/ir",
        data={"target": "not-a-valid-triple"},
        files={"file": _vral_file()},
    )
    assert r.status_code == 400


def test_ir_returns_llvm_text():
    """El endpoint /v1/ir debe retornar texto con sintaxis LLVM IR básica."""
    r = client.post(
        "/v1/ir",
        data={"target": "x86_64-pc-linux-gnu"},
        files={"file": _vral_file()},
    )
    assert r.status_code == 200
    assert "define" in r.text
    assert "float" in r.text


def test_ir_fp_contract_is_opt_in():
    """fp_contract=false por defecto (resultados bit a bit iguales entre
    targets); con fp_contract=true las fadd/fsub/fmul llevan 'contract'."""
    default = client.post("/v1/ir", data={"target": "x86_64-pc-linux-gnu"},
                          files={"file": _vral_file()})
    contracted = client.post("/v1/ir", data={"target": "x86_64-pc-linux-gnu", "fp_contract": "true"},
                             files={"file": _vral_file()})
    assert default.status_code == 200 and contracted.status_code == 200
    assert " contract " not in default.text
    assert "fmul contract float" in contracted.text
    assert "fadd contract float" in contracted.text


def test_ir_fp_contract_invalid_bool():
    r = client.post("/v1/ir", data={"target": "x86_64-pc-linux-gnu", "fp_contract": "talvez"},
                    files={"file": _vral_file()})
    assert r.status_code == 422


def test_c_returns_c_source():
    """El endpoint /v1/c debe retornar código C99 sin necesidad de LLVM."""
    r = client.post(
        "/v1/c",
        files={"file": _vral_file()},
    )
    assert r.status_code == 200
    assert "int8_t" in r.text
    assert "_transition" in r.text
    assert "_coherence" in r.text
    assert "#include" in r.text


def test_c_dsp_intrinsics():
    """El endpoint /v1/c debe soportar rms, kurtosis y guard."""
    r = client.post(
        "/v1/c",
        files={"file": ("domain.vral", DSP_VRAL.encode(), "text/plain")},
    )
    assert r.status_code == 200
    assert "_vral_rms" in r.text
    assert "_vral_kurtosis" in r.text
    assert "if (!(" in r.text   # guard early-return


def test_c_syntax_error_returns_422():
    r = client.post(
        "/v1/c",
        files={"file": ("domain.vral", SYNTAX_ERROR_VRAL.encode(), "text/plain")},
    )
    assert r.status_code == 422


def test_c_file_too_large():
    big = b"a" * (512 * 1024 + 1)
    r = client.post(
        "/v1/c",
        files={"file": ("domain.vral", big, "text/plain")},
    )
    assert r.status_code == 413


DSP_VRAL = """\
domain DSPDomain
    verdicts NORMAL ALERT
    payload Float32[4]
    model Thresholds
        rms_max  Float32
        kurt_max Float32
    end
    transition c
        guard rms(c.payload) > 0.0
        r = rms(c.payload)
        k = kurtosis(c.payload)
        r > model.rms_max -> ALERT
        k > model.kurt_max -> ALERT
        else -> NORMAL
    end
    coherence prev next
        next[0] > 0.0
    end
end
"""


# ── /v1/test ──────────────────────────────────────────────────────────────────

def test_test_returns_c_source():
    """El endpoint /v1/test debe retornar un harness C con assert() y main()."""
    r = client.post(
        "/v1/test",
        files={"file": _vral_file()},
    )
    assert r.status_code == 200
    assert "assert" in r.text
    assert "int main" in r.text
    assert "_transition" in r.text
    assert "_coherence" in r.text


def test_test_dsp_intrinsics():
    """El harness de test debe soportar dominios con rms, kurtosis y guard."""
    r = client.post(
        "/v1/test",
        files={"file": ("domain.vral", DSP_VRAL.encode(), "text/plain")},
    )
    assert r.status_code == 200
    assert "dspdomain_transition" in r.text
    assert "assert" in r.text


def test_test_syntax_error_returns_422():
    r = client.post(
        "/v1/test",
        files={"file": ("domain.vral", SYNTAX_ERROR_VRAL.encode(), "text/plain")},
    )
    assert r.status_code == 422


def test_test_file_too_large():
    big = b"a" * (512 * 1024 + 1)
    r = client.post(
        "/v1/test",
        files={"file": ("domain.vral", big, "text/plain")},
    )
    assert r.status_code == 413


def test_compile_invalid_target():
    r = client.post(
        "/v1/compile",
        data={"target": "not-a-valid-triple"},
        files={"file": _vral_file()},
    )
    assert r.status_code == 400


def test_compile_file_too_large():
    big = b"a" * (512 * 1024 + 1)
    r = client.post(
        "/v1/compile",
        data={"target": "x86_64-pc-linux-gnu"},
        files={"file": ("domain.vral", big, "text/plain")},
    )
    assert r.status_code == 413


def test_compile_invalid_utf8():
    r = client.post(
        "/v1/compile",
        data={"target": "x86_64-pc-linux-gnu"},
        files={"file": ("domain.vral", b"\xff\xfe\x00bad", "text/plain")},
    )
    assert r.status_code == 400


def test_compile_no_tmp_path_in_error():
    """El servidor no debe filtrar paths internos /tmp/tmpXXX/ en respuestas de error."""
    r = client.post(
        "/v1/compile",
        data={"target": "x86_64-pc-linux-gnu"},
        files={"file": ("domain.vral", SYNTAX_ERROR_VRAL.encode(), "text/plain")},
    )
    assert r.status_code in (422, 408)
    assert "/tmp/" not in r.text


# ── /v1/compile — happy path (requiere clang) ─────────────────────────────────

@pytest.mark.integration
def test_compile_returns_zip_with_expected_files():
    r = client.post(
        "/v1/compile",
        data={"target": "x86_64-pc-linux-gnu"},
        files={"file": _vral_file()},
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()
    assert "domain.so" in names
    assert "domain.h" in names
    assert "build.log" in names


@pytest.mark.integration
def test_compile_syntax_error_returns_422():
    r = client.post(
        "/v1/compile",
        data={"target": "x86_64-pc-linux-gnu"},
        files={"file": ("domain.vral", SYNTAX_ERROR_VRAL.encode(), "text/plain")},
    )
    assert r.status_code == 422


# ── /v1/calibrate — validación de inputs ─────────────────────────────────────

def test_calibrate_no_file():
    r = client.post("/v1/calibrate", data={"domain": "Test"})
    assert r.status_code == 422   # FastAPI: campo requerido faltante


def test_calibrate_decay_out_of_range():
    r = client.post(
        "/v1/calibrate",
        data={"domain": "Test", "decay": "0.2"},  # debe ser >= 0.5
        files={"file": _csv_file()},
    )
    assert r.status_code == 400


def test_calibrate_cal_frac_out_of_range():
    r = client.post(
        "/v1/calibrate",
        data={"domain": "Test", "cal_frac": "0.95"},
        files={"file": _csv_file()},
    )
    assert r.status_code == 400


def test_calibrate_fracs_overlap():
    r = client.post(
        "/v1/calibrate",
        data={"domain": "Test", "cal_frac": "0.7", "held_frac": "0.4"},
        files={"file": _csv_file()},
    )
    assert r.status_code == 400


def test_calibrate_domain_too_long():
    r = client.post(
        "/v1/calibrate",
        data={"domain": "X" * 65},
        files={"file": _csv_file()},
    )
    assert r.status_code == 400


def test_calibrate_verdict_too_long():
    r = client.post(
        "/v1/calibrate",
        data={"domain": "Test", "verdict1": "V" * 65},
        files={"file": _csv_file()},
    )
    assert r.status_code == 400


def test_calibrate_csv_too_large():
    big = b"1.0,2.0,3.0\n" * (10 * 1024 * 1024 // 12 + 1)
    r = client.post(
        "/v1/calibrate",
        data={"domain": "Test"},
        files={"file": ("data.csv", big, "text/csv")},
    )
    assert r.status_code == 413


def test_calibrate_robust_invalid_bool():
    """robust debe ser un booleano; un string inválido debe devolver 422."""
    r = client.post(
        "/v1/calibrate",
        data={"domain": "Test", "robust": "not-a-bool"},
        files={"file": _csv_file()},
    )
    assert r.status_code == 422


# ── /v1/calibrate — happy path (requiere scipy) ───────────────────────────────

@pytest.mark.integration
def test_calibrate_returns_valid_model():
    r = client.post(
        "/v1/calibrate",
        data={"domain": "MotorHealth", "decay": "0.99"},
        files={"file": _csv_file(rows=400)},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["domain"] == "MotorHealth"
    model = body["model"]
    assert all(k in model for k in ("mean", "inv_cov", "k", "h", "decay"))
    assert model["decay"] == pytest.approx(0.99)
    assert model["k"] > 0
    assert model["h"] > 0
    assert "diagnostics" in body
    assert "c_snippet" in body


@pytest.mark.integration
def test_calibrate_reports_arl0_diagnostics():
    r = client.post(
        "/v1/calibrate",
        data={"domain": "ArlCheck", "arl0": "1000", "tick_period": "0.085"},
        files={"file": _csv_file(rows=400)},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    cus = body["diagnostics"]["cusum"]
    assert cus["method"] == "arl0_target"
    assert cus["arl0_target"] == 1000
    assert cus["in_control_score"]["mean"] < body["model"]["k"]
    assert cus["mean_hours_between_false_alarms"] is not None


@pytest.mark.integration
def test_calibrate_false_alarm_hours():
    r = client.post(
        "/v1/calibrate",
        data={"domain": "FaCheck", "tick_period": "1", "false_alarm_hours": "0.5"},
        files={"file": _csv_file(rows=400)},
    )
    assert r.status_code == 200, r.text
    cus = r.json()["diagnostics"]["cusum"]
    assert cus["arl0_target"] == 1800 and cus["arl0_source"] == "false_alarm_every"
    assert cus["false_alarms_per_day"] == 48.0


def test_calibrate_false_alarm_hours_needs_tick_period():
    r = client.post(
        "/v1/calibrate",
        data={"domain": "Test", "false_alarm_hours": "24"},
        files={"file": _csv_file(rows=50)},
    )
    assert r.status_code == 400 and "tick_period" in r.text


def test_calibrate_arl0_out_of_range():
    for bad in ("10", "1e7"):
        r = client.post(
            "/v1/calibrate",
            data={"domain": "Test", "arl0": bad},
            files={"file": _csv_file(rows=50)},
        )
        assert r.status_code == 400, (bad, r.text)


def test_calibrate_k_sigma_out_of_range():
    r = client.post(
        "/v1/calibrate",
        data={"domain": "Test", "k_sigma": "-1"},
        files={"file": _csv_file(rows=50)},
    )
    assert r.status_code == 400


def test_error_detail_keeps_clang_stderr():
    """'vralc: error en clang:' sin las líneas siguientes no le dice nada al usuario."""
    from api.main import _error_detail
    log = ("ruido previo\n"
           "vralc: error en clang:\n"
           "/tmp/tmpab12cd/domain.ll:42:3: error: multiple definition of local value named 'kt_d20'\n")
    detail = _error_detail(log)
    assert detail.startswith("vralc: error en clang:")
    assert "multiple definition" in detail
    assert "/tmp/tmp" not in detail and "<build>/domain.ll" in detail
    assert "ruido previo" not in detail


def test_error_detail_truncates_long_logs():
    from api.main import _error_detail, _MAX_ERROR_CHARS
    detail = _error_detail("vralc: error en clang:\n" + "x" * (3 * _MAX_ERROR_CHARS))
    assert len(detail) < _MAX_ERROR_CHARS + 50
    assert detail.endswith("(truncado)")


@pytest.mark.integration
def test_calibrate_robust_returns_valid_model():
    """--robust (MCD) debe devolver un modelo con estimator=MCD en diagnósticos."""
    r = client.post(
        "/v1/calibrate",
        data={"domain": "RobustMotor", "decay": "0.99", "robust": "true"},
        files={"file": _csv_file(rows=500)},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["diagnostics"]["estimator"] == "MCD"
    assert body["diagnostics"]["oas_rho"] is None
    model = body["model"]
    assert all(k in model for k in ("mean", "inv_cov", "k", "h", "decay"))


@pytest.mark.integration
def test_calibrate_feature_count_matches_csv():
    r = client.post(
        "/v1/calibrate",
        data={"domain": "FourFeatures"},
        files={"file": _csv_file(rows=300, cols=4)},
    )
    assert r.status_code == 200
    body = r.json()
    assert len(body["model"]["mean"]) == 4
    assert len(body["feature_names"]) == 4
