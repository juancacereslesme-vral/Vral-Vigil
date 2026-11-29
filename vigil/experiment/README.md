# Experimentos VIGIL

**Regla de alarma con bandas de velocidad en datos nuevos (Paderborn),
preregistrado:**
[`PREREGISTRO_RTF_V3.md`](PREREGISTRO_RTF_V3.md) → [`resultados_rtf_v3.md`](resultados_rtf_v3.md)
(`rtf_v3.py`).
- **Resultado:** "2× durante 1 min, despeje < 1.5× durante 10 min" detecta
  11 de 13 fallos, con falsas alarmas en 2 de 13 ensayos. Cumple los
  criterios por un margen de un ensayo.
- **Bandas de velocidad:** no cambian nada en este banco.

**Método corregido en datos nuevos (FEMTO, XJTU-SY), preregistrado:**
[`PREREGISTRO_RTF_V2.md`](PREREGISTRO_RTF_V2.md) → [`resultados_rtf_v2.md`](resultados_rtf_v2.md)
(`rtf_validation.py`). No cumple los criterios y queda por detrás de la
banda media + 3σ; según la regla fijada, se dejan de hacer afirmaciones
sobre el detector. Exploratorio: la banda compilada por VRAL reproduce la
de Python en los 32 ensayos (`band_in_vral.py`).

**Por qué falla y qué probar después (exploratorio):**
[`analisis_fallos_v2.md`](analisis_fallos_v2.md) (`analisis_fallos_v2.py`).
Diagnóstico de cada falsa alarma, 18 variantes (incluidas una campana de Gauss entre corridas y la persistencia del bloque `alarm`) y la propuesta de prueba v3
con datos nuevos.

**Degradación hasta el fallo (NASA IMS), preregistrado:**
[`PREREGISTRO_IMS.md`](PREREGISTRO_IMS.md) → [`resultados_ims.md`](resultados_ims.md)
(`ims_validation.py`). Detecta el fallo limpio del ensayo 2 con 72 h de
antelación, pero no cumple el criterio de falsas alarmas. El análisis
exploratorio posterior está en `ims_exploratory.py`.

**Resultados vigentes:** [`resultados_reproduce.txt`](resultados_reproduce.txt),
generado por `python3 vigil/reproduce.py --download --out ...` con el
calibrador de `vralc` (h para un objetivo de falsas alarmas en tiempo; con
ticks de 85 ms, ARL0 = 10⁶ ticks, una cada ~24 h).

**Resultados históricos:** el resto de `resultados_*.txt`, los scripts
`track_vigil_*.py`, `cross_speed_3d.py`, `arl_cwru_3d.py` y
`multi_experiment.py` son de julio de 2026 y usan la regla de umbral
anterior: `k` = media/2 y `h` = percentil 99.9 de la trayectoria CUSUM del
held-out. Con esa regla, `k` queda por debajo de la media del score en
control y el ARL0 real es del orden del held-out (~60 ticks, una falsa
alarma cada ~5 s). Por eso sus FPR sobre 58 ticks de prueba no dicen nada
sobre la tasa de falsas alarmas en operación. Se conservan sin modificar
como registro del protocolo preregistrado (`PREREGISTRO_*.md`). El
experimento de velocidades cruzadas (1772/1730 RPM) no se ha repetido con
el calibrador nuevo.

**Datos:** CWRU Bearing Data Center. El archivo `109.mat` (pista interior
0.021″, 1797 RPM) que sirve hoy CWRU no coincide con el SHA-256 registrado
en julio: tiene 238 ventanas, frente a las 119 del archivo con el que se
generaron los resultados históricos. Su contenido es el registro esperado
(`X109_DE_time`, `X109_FE_time`). `vigil/checksums.txt` recoge ya el hash
del archivo actual.
