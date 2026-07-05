# Pendientes — VRAL / Vral-Vigil

Memoria compartida entre sesiones. Si trabajás desde una lista externa,
**volcá acá el resultado antes de cerrar la sesión** — este archivo es la
fuente de verdad de qué falta, no un chat ni una memoria local de agente.

## Suite de robustez del compilador (orden: 2 → 3 → 1 → 4)

Contra el mismo artefacto de referencia:
```bash
python3 vralc/src/compiler.py examples/motor_health.vral --emit-lib -o /tmp/motor_health_cwru_3d.so
```

- [x] **2. Soak test** (`vralc/tests/soak_test.c`, protocolo y resultados en
      `docs/SOAK.md`). 10^8 ticks, canarios de estado, 6 variantes
      adversariales (NaN/Inf de 1 y 3 canales, denormal, salto ×1000),
      jitter por bloques. Resultado: 0 violaciones de canario, 0 estados
      no-finitos — con caveat documentado sobre por qué eso depende del
      signo de `inv_cov` y no es un axioma general (ver SOAK.md).
      **Falta:** correr la variante `valgrind --error-exitcode=1` (no se
      pudo instalar en este entorno — requiere `sudo` interactivo).
- [ ] **3. Replay determinista.** Script Python (~30 líneas, ctypes):
      misma semilla, dos corridas del `.so`, hash SHA-256 de la secuencia
      de veredictos + estado final. Deben coincidir; si no, es un bug de
      determinismo.
- [ ] **1. Diff-test sistemático.** Extender `vralc/tests/diff_test.py`:
      1000 secuencias aleatorias (semilla fija) por el `.o`/`.so` vía
      ctypes vs. referencia NumPy (Mahalanobis+CUSUM, ~20 líneas). Assert
      veredictos tick a tick + estado final con `rtol=1e-6`.
- [ ] **4. ARL (Average Run Length).** Script Python: ARL₀ (ticks hasta
      primera falsa alarma sobre datos normales, 200 repeticiones,
      promedio + desvío) y ARL₁ (ticks hasta detección con falla
      inyectada en tick conocido, mismo n de repeticiones).
- [ ] **5. ns/tick por target real.** El harness ya existe
      (`vigil/tests/bench_cwru_3d.c`, 10^6 ticks × 7 rondas, mediana) —
      falta correrlo en el ESP32 cuando llegue el piloto de hardware.
      Documentar cada cifra con CPU y flags de compilación exactos.

## Repo / JOSS

- [x] Separar ejemplos no calibrados: `examples/untested/` (aircraft_vibration,
      f1_powertrain, rocket_engine, wind_turbine) vs. validados en la raíz
      de `examples/` (motor_health, server_health, server_temp).
- [x] `CHANGELOG.md`
- [ ] Tag de versión (`v0.3.0` o el que corresponda) + release de GitHub
      + DOI de Zenodo (requiere cuenta del autor).
- [ ] `gitleaks detect --source .` sobre el árbol completo — no instalado
      en este entorno.
- [ ] ORCID en `paper.md` y `CITATION.cff` — pendiente del autor,
      correcto que siga así hasta el día de submission.
- [ ] Fecha real de submission en `paper.md`.

## Hallazgo abierto, no bloqueante (ver `docs/SOAK.md`)

El dominio VIGIL (`examples/motor_health.vral`) no tiene guard explícito
`anynonfinite(c.payload) -> INVALIDO` como sí tienen los dominios de
ejemplo de ARGOS (`vralc/tests/test_argos.vral`). El soak test de 10^8
ticks no encontró un caso adversarial que efectivamente envenene el
acumulador con este `inv_cov` específico, pero el razonamiento en
SOAK.md muestra que es posible con otra matriz de covarianza calibrada
(diagonal pura, sin términos cruzados de signo mixto). Decisión de
diseño pendiente del autor: agregar el guard cambia el comportamiento
del modelo ya calibrado y evaluado en el paper — no se toca sin su
aprobación explícita.
