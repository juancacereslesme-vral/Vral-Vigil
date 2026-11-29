# PREREGISTRO VIGIL — Degradación hasta el fallo (NASA IMS)
> Congelado antes de descargar y procesar los datos (29-11-2026). NO modificar
> con resultados a posteriori; cualquier desviación se documenta aparte, en
> `resultados_ims.md`.

## Pregunta

En rodamientos llevados hasta el fallo, ¿el detector de VRAL (Mahalanobis +
CUSUM leaky, calibrado para **una falsa alarma cada 30 días**) avisa **antes**
del final del ensayo en los rodamientos que fallan, sin superar esa tasa de
falsas alarmas en los que no fallan? ¿Cómo se compara con las prácticas
habituales (umbral media + 3σ sobre RMS, T² de Hotelling, Isolation Forest)?

## Dataset

NASA IMS Bearing Data (Center for Intelligent Maintenance Systems, Univ. of
Cincinnati; Qiu et al., 2006), repositorio de datos del NASA Prognostics
Center of Excellence, `4. Bearings.zip`. Se registra su SHA-256 al descargarlo.

- 4 rodamientos Rexnord ZA-2115 en un eje a 2000 RPM, carga radial de 6000 lb.
- Cada archivo es una captura de 1 s (20 480 muestras a 20 kHz), en general
  cada 10 min. La marca de tiempo es el nombre del archivo.
- Ensayo 1: 8 canales (2 por rodamiento). Ensayos 2 y 3: 4 canales (1 por
  rodamiento).
- Fallos documentados por el proveedor del dataset, usados como verdad de
  terreno:
  - Ensayo 1: pista interior en el rodamiento 3 y elemento rodante en el 4.
  - Ensayo 2: pista exterior en el rodamiento 1.
  - Ensayo 3: pista exterior en el rodamiento 3.

  Los demás rodamientos se consideran sanos durante todo el ensayo.

## Señal y variables (fijas)

- Un canal por rodamiento. En el ensayo 1, el primero de cada par (canales
  1, 3, 5 y 7). En los ensayos 2 y 3, los canales 1 a 4.
- Un tick es una captura. Para cada captura y rodamiento,
  x = [RMS, log(curtosis de Pearson)] sobre las 20 480 muestras.

## Calibración (fija, por rodamiento y ensayo)

- **Ventana de referencia:** las primeras 24 h del ensayo, por marca de
  tiempo. Primera mitad: media y Σ⁻¹ (OAS). Segunda mitad: held-out para k y
  h.
- **Calibrador:** el de `vralc` (`calibrate._calibrate_cusum`), con decay
  0.99 y k_sigma 0.5 (sus valores por defecto). El objetivo es una falsa
  alarma cada 30 días: tick de 600 s, ARL0 = 4320 ticks.
- **Kernel:** el mismo binario de `vigil/motor_health_cwru.vral` (2D),
  compilado con `vralc` a `.so` y llamado por ctypes. Solo cambian los
  parámetros. Tras cada alarma, el llamador reinicia el estado.

## Evaluación (desde el final de la ventana de referencia)

- **Rodamientos que fallan:** primera alarma (horas desde el inicio) y
  antelación (horas entre la primera alarma y la última captura del ensayo).
- **Rodamientos sanos:** número de alarmas y alarmas por día monitorizado.
  Todas cuentan como falsas.
- **Tasa esperada si el modelo se cumple:** (días-rodamiento sanos) / 30.

## Comparaciones (mismas variables y misma ventana de referencia)

- **B1 — media + 3σ sobre RMS:** umbral con media y desvío de toda la
  ventana de referencia; alarma por captura que lo supere.
- **B2 — T² de Hotelling sin memoria (Shewhart):** sobre x, con la media y
  Σ⁻¹ de la primera mitad. Umbral en el cuantil 1 − 1/4320 de la
  distribución F de T² para una observación nueva (mismo ARL0 nominal que
  VRAL).
- **B3 — Isolation Forest** (scikit-learn, 100 árboles, semilla 0):
  entrenado con la primera mitad. Umbral = máxima puntuación de anomalía en
  toda la ventana de referencia.

Para cada método se informa la primera alarma en los que fallan y las
alarmas por día en los sanos.

## Criterios (GATE)

| criterio | umbral | tipo |
|---|---|---|
| G1: VRAL alarma antes del final en E1-R3, E1-R4 y E2-R1 | antelación > 0 h en los tres | obligatorio |
| G2: alarmas de VRAL en los rodamientos sanos | ≤ 2 × la tasa esperada (días-rodamiento / 30) | obligatorio |
| G3: VRAL en E3-R3 (señal de fallo débil, según la literatura) | cualquiera | informativo |
| G4: antelación y falsas alarmas frente a B1–B3 | — | informativo |

ÉXITO: G1 y G2 se cumplen.

## Lo que NO se ajusta a posteriori

- El canal, las variables, el tick y la ventana de referencia (24 h).
- decay, k_sigma, el objetivo de 30 días y el reparto mitad/mitad.
- Los umbrales de B1–B3.
- La asignación sano/fallado, que es la del proveedor del dataset.

Si algo de esto resulta inviable (por ejemplo, un archivo corrupto), la
desviación y su motivo se documentan en los resultados, sin cambiar el resto.

## Riesgos conocidos de antemano

- **Rodaje:** las primeras horas pueden incluir el rodaje y desplazar la
  referencia.
- **Ensayo 3:** según la literatura, apenas muestra degradación hasta el
  final.
- **Rodamientos "sanos":** pueden degradarse sin llegar a fallar. Sus
  alarmas cuentan igualmente como falsas.
- **Conocimiento previo:** quien escribe este protocolo conoce por la
  literatura qué rodamientos fallan (es la verdad de terreno), pero no los
  resultados de VRAL ni de B1–B3 sobre estos datos.
