# SPDX-License-Identifier: AGPL-3.0-only
"""Verifica que el IR de @transition no contiene 'br i1' (debe ser select i1)."""
import os, re, subprocess, sys, tempfile

HERE  = os.path.dirname(os.path.abspath(__file__))
VRALC = os.path.join(HERE, "..", "src", "compiler.py")

_SPEC = """\
domain BranchlessCheck
    verdicts NORMAL ALERT
    payload Float32[2]
    model M
        mean    Float32[2]
        inv_cov Float32[2,2]
        k       Float32
        h       Float32
        decay   Float32
    end
    state S
        s Float32
    end
    transition c
        state.s := max(0.0, model.decay * state.s + mahalanobis(c.payload, model.mean, model.inv_cov) - model.k)
        state.s > model.h -> ALERT
        else              -> NORMAL
    end
    coherence prev next
        true
    end
end
"""

def test_no_br_i1_in_transition():
    with tempfile.TemporaryDirectory() as tmp:
        spec_path = os.path.join(tmp, "spec.vral")
        with open(spec_path, "w") as f:
            f.write(_SPEC)
        # --emit-ir imprime el IR a stdout (no respeta -o; el .ll queda
        # además junto al .vral, pero stdout es la fuente confiable aquí).
        r = subprocess.run(
            [sys.executable, VRALC, spec_path, "--emit-lib", "--emit-ir"],
            capture_output=True, text=True,
        )
        assert r.returncode == 0, f"compilación falló: {r.stdout}{r.stderr}"
        ir = r.stdout
        # La función interna se llama exactamente "@transition" (sin prefijo de
        # dominio); el wrapper público "@<dominio>_transition" solo hace
        # marshalling y llama a esta — buscarla con nombre exacto, no ".*"
        # greedy+DOTALL, que retrocede desde el final y matchea el wrapper.
        m = re.search(r"define\s+(?:internal\s+)?\w+\s+@transition\(.*?\n(.*?)\n\}", ir, re.DOTALL)
        assert m, "no se encontró la función transition en el IR"
        body = m.group(1)
        assert "br i1" not in body, "hot path contiene 'br i1' — no es branchless"
        assert "select i1" in body or "select " in body

if __name__ == "__main__":
    test_no_br_i1_in_transition()
    print("test_no_br_i1_in_transition: OK")
