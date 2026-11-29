# Por qué falla el detector v2 y cómo mejorarlo (análisis exploratorio)

**Estado:** es un análisis posterior, no confirmatorio. FEMTO y XJTU-SY ya
se usaron en la prueba preregistrada
([`resultados_rtf_v2.md`](resultados_rtf_v2.md)). Cualquier mejora medida
aquí sobre esos datos es una hipótesis para la siguiente prueba, que tiene
que hacerse con datos nuevos y un protocolo publicado antes de verlos
(sección 8). Además de los dos métodos preregistrados se probaron 18
variantes, y todas se reportan, también las que no mejoran nada.

**Reproducción:** [`analisis_fallos_v2.py`](analisis_fallos_v2.py) trabaja
sobre las variables por captura que guarda `rtf_validation.py` en su
`--out-dir`, sin datos brutos ni clang:

```bash
python3 vigil/experiment/analisis_fallos_v2.py check    --cache DIR
python3 vigil/experiment/analisis_fallos_v2.py diag     --cache DIR --dataset femto
python3 vigil/experiment/analisis_fallos_v2.py variants --cache DIR --dataset xjtu \
    --variants B1,v2,uni,ratio2,lcusum
```

`check` comprueba que el kernel de referencia en Python reproduce, ensayo a
ensayo, la salida del `.so` compilado en la VM. Coinciden los 32 ensayos.
Las salidas de este análisis están en [`rtf_v2/analisis/`](rtf_v2/analisis/).

## 1. Resumen

- **Causa principal: el detector mide el cambio en unidades del σ de una
  referencia de minutos.**
  - En los ensayos acelerados, el nivel sano de vibración se desplaza una
    mediana de ~2σ de la referencia durante la primera mitad de la vida.
    En RMS eso es solo un 9–18 %.
  - El CUSUM está diseñado justo para acumular desplazamientos pequeños y
    persistentes. Ve ese rodaje normal como un cambio y alarma a los 15–25
    minutos (mediana) de terminar la referencia.
- **Tres agravantes:**
  - **La distancia es bilateral.** En 8 de 19 falsas alarmas, la vibración
    había *bajado*.
  - **La curtosis.** Aporta más de la mitad de la distancia en 9 de 19.
  - **La alarma no se cierra.** El CUSUM vuelve a disparar en cuanto se
    reinicia. En 14 de las 19 falsas alarmas, el episodio sigue abierto
    hasta el final, así que el fallo real nunca se cuenta como detección.
- **Por separado, quitar la curtosis o las correlaciones no mejora nada**
  (8 y 6 de 23 fallos detectados).
  - **Contar solo las subidas sí ayuda:** 15 de 23.
  - **Si además se quita la curtosis, llega a 18 de 23**, con falsas alarmas
    en 10–11 de 23 ensayos. Es mejor que la banda media + 3σ, pero sigue
    lejos del criterio G2, que admite 4 de 23 como máximo (≤ 20 %).
  - **Subir `k` no ayuda.**
- **Lo que mejor funciona es un umbral físico, no estadístico.**
  - Alarmar cuando el RMS duplica su línea base (+6 dB) detecta 21 de 23
    fallos en FEMTO y XJTU-SY, con falsas alarmas en 6 de 23 ensayos. La
    banda media + 3σ detecta 16 de 23, con falsas alarmas en 14 de 23.
  - No depende del σ de la referencia, así que apenas cambia con su
    longitud.
  - Ya compila en VRAL con `band_4d.vral`, sin tocar el lenguaje.
  - El coste es avisar más tarde: en XJTU-SY, una mediana de 2.1 h de
    antelación frente a 8 h.
- **La recalibración tras cada parada, una corrección de v2, oculta la
  degradación** cuando el rodamiento ya se está degradando en el momento
  de la parada. En IMS (desarrollo), mantener la línea base entre paradas y
  medir cada rodamiento respecto a la mediana de su eje lleva el CUSUM sobre
  ln(RMS/base) a 4 de 4 fallos, con falsas alarmas en 1 de 12 rodamientos.

## 2. Qué dispara cada falsa alarma

`diag` instrumenta el detector v2 y, en la primera alarma de cada ensayo,
registra la desviación de cada variable (en σ de la referencia) y qué parte
de la distancia de Mahalanobis aporta cada una. El promedio se toma sobre
los 30 ticks previos. Solo se cuentan las falsas alarmas: los ensayos
evaluables cuya primera alarma cae en la primera mitad de la vida.

| | FEMTO | XJTU-SY |
|---|---|---|
| Ensayos con falsa alarma | 13 de 16 | 6 de 7 |
| Minutos entre el final de la referencia y la alarma (mediana) | 15 | 25 |
| Duración de la referencia | 24 min | 144 min |
| Disparadas con el RMS *bajando* (z < −1 sin subida > 1) | 5 | 3 |
| La curtosis aporta > 50 % de la distancia | 8 | 1 |
| Score medio antes de la alarma / score medio del held-out (mediana) | 1.30 | 1.28 |

**Variabilidad de la parte sana frente a la de la referencia** (RMS, primera
mitad de la vida, después de la referencia):

| | FEMTO | XJTU-SY |
|---|---|---|
| σ(parte sana) / σ(referencia), mediana | 1.21 | 0.79 |
| Desplazamiento de la media, en σ de la referencia (mediana del máximo por canal) | 2.3 | 1.9 |
| Coeficiente de variación del RMS en la referencia (mediana) | 8.0 % | 4.5 % |

**Lectura de las tablas:**
- **En la mediana, la dispersión de la referencia es la correcta; lo que
  cambia es el nivel.** Un 9–18 % de cambio en el RMS es físicamente pequeño: rodaje,
  temperatura, asentamiento de la carga. Estadísticamente son 2σ, porque
  la referencia es muy estable.
- **Con `k` = μ0 + 0.5σ, ese desplazamiento basta para cruzar `h` en
  minutos.**
  - Con decay 0.99, el CUSUM tiende a δ/(1 − 0.99) = 100·δ, donde δ es el
    exceso medio del score sobre `k`.
  - Un δ de 0.1–0.2 ya supera los `h` calibrados, que en 12 de los 16
    ensayos de FEMTO están entre 8 y 20.
- **Lo que esto no es:**
  - **Un error del calibrador.** Con ese modelo de score, el ARL0 calculado
    es correcto.
  - **Un problema que detecte la propia referencia.** Comparar sus dos
    mitades no habría avisado. En FEMTO difieren menos de 1.5σ en RMS en
    12 de 16 ensayos (mediana 1.1σ), y 13 de esos 16 acaban dando falsa
    alarma.

**Tasa observada frente a la objetivo:**
- Con el objetivo de una falsa alarma cada 30 días, se esperaban 0.04
  episodios en FEMTO y 0.07 en XJTU-SY sumando toda la parte sana.
- Hubo 14 y 6: entre 80 y 360 veces más.
- La banda media + 3σ falla en la misma proporción (15 y 7 episodios). Su
  ventaja no es tener menos falsas alarmas, sino que **sus episodios se
  cierran**: no acumula, así que el episodio se cierra en cuanto el RMS
  vuelve a la banda, y el fallo posterior abre uno nuevo que sí cuenta como
  detección.

**Los parámetros en tiempo de reloj no actúan en ensayos de horas:**
- **La adaptación de la media** (τ = 3 días) mueve la referencia un 4·10⁻⁵
  por captura en FEMTO, con capturas cada 10 s. En toda la vida del ensayo
  avanza menos de un 11 %. Solo en los ensayos largos de XJTU-SY (25–42 h)
  llega al 30–45 %.
- **El objetivo de 30 días** supone, en FEMTO, 259 200 capturas entre
  falsas alarmas, en ensayos que duran entre 430 y 2800 capturas.

Están bien pensados para una planta que funciona meses, pero en este banco
de pruebas no hacen nada.

## 3. Variantes probadas

Todas pasan por la misma supervisión que v2: la misma referencia de 144
capturas, la misma alarma enclavada y la misma evaluación preregistrada. Los
recuentos son sobre los 23 ensayos evaluables (16 de FEMTO y 7 de XJTU-SY).

| Variante | Qué cambia | Detecta | Ensayos con FA | Antelación (mediana, FEMTO / XJTU) |
|---|---|---|---|---|
| v2 (preregistrado) | Mahalanobis 4D + CUSUM | 8/23 | 19/23 | 0.54 h / 3.3 h |
| `rms` | solo los dos RMS | 8/23 | 21/23 | 0.54 h / 3.3 h |
| `diag` | sin correlaciones (euclídea estandarizada) | 6/23 | 20/23 | 0.55 h / 3.3 h |
| `uni` | solo cuentan las subidas | 15/23 | 16/23 | 0.72 h / 8.1 h |
| `rms_uni` | solo RMS y solo subidas | 18/23 | 11/23 | 0.31 h / 8.0 h |
| `rms_uni_diag` | ídem, sin correlaciones | 18/23 | 10/23 | 0.31 h / 6.0 h |
| `k1.5` | `k` = μ0 + 1.5σ (cambio de diseño mayor) | 7/23 | 20/23 | 0.54 h / 3.4 h |
| `rms_uni_pc` | un CUSUM unilateral por canal | 18/23 | 12/23 | 0.55 h / 8.0 h |
| `rms_uni_pc_k1` | ídem con `k` = μ0 + 1σ | 18/23 | 12/23 | 0.55 h / 6.2 h |
| B1 (preregistrado) | RMS > media + 3σ | 16/23 | 14/23 | 0.56 h / 8.1 h |
| `ratio1.5` | RMS > 1.5 × línea base | 19/23 | 10/23 | 0.14 h / 2.4 h |
| **`ratio2`** | **RMS > 2 × línea base (+6 dB)** | **21/23** | **6/23** | 0.28 h / 2.1 h |
| `lcusum` | CUSUM unilateral sobre ln(RMS/base), k = ln 1.25, h = ln 2 | 19/23 | 8/23 | 0.55 h / 1.6 h |

Las variantes del CUSUM usan el calibrador de vralc, el mismo `h` para una
falsa alarma cada 30 días que v2. `base` reimplementa v2 en float64 dentro
del script y da los mismos recuentos que v2; sirve de comprobación del
código de las variantes.

Ninguna variante alcanza G2, que pide falsas alarmas en 4 ensayos de 23
como máximo. `ratio2` es la que más se acerca.

**Sensibilidad a la longitud de la referencia** (FEMTO + XJTU-SY, cada caso
sobre sus propios ensayos evaluables):

| Referencia | B1 detecta / con FA | `ratio2` detecta / con FA | `lcusum` detecta / con FA |
|---|---|---|---|
| 72 capturas (27 evaluables) | 18/27 · 19/27 | 23/27 · 9/27 | 21/27 · 11/27 |
| 144 capturas (23) | 16/23 · 14/23 | 21/23 · 6/23 | 19/23 · 8/23 |
| 288 capturas (17) | 11/17 · 7/17 | 15/17 · 4/17 | 14/17 · 5/17 |

**Las falsas alarmas que le quedan a `ratio2`** (6, todas en FEMTO):
- **Dos podrían ser degradación temprana.** En Bearing2_1 y Bearing2_2, el
  RMS supera el doble de la línea base en el 96 % y el 66 % de la primera
  mitad, y ya no baja. El protocolo da por sana toda la primera mitad, así
  que cuenta como falsa alarma lo que con bastante probabilidad es el
  principio del fallo. Sin inspección de los rodamientos no se puede saber.
- **El resto son picos aislados:**
  - Bearing3_2: una sola captura a 2.3×.
  - Bearing1_1: el 0.6 % de las capturas.
  - Bearing1_2 y Bearing2_3: entre el 5 % y el 14 %.

  Pedir varias capturas seguidas por encima del umbral podría eliminar al
  menos los picos de una sola captura. No se ha probado.

## 4. IMS: la recalibración tras paradas oculta fallos

IMS es el conjunto de desarrollo. El ensayo 1 tiene 22 tramos separados por
paradas.

v2 abre una referencia nueva tras cada parada. Si el rodamiento ya se está
degradando, su nivel alto pasa a ser la nueva línea base. Con `ratio2` sin
modo común:
- **Recalibrando tras cada parada:** 2 de 4 fallos detectados. Se pierden
  los dos del ensayo 1.
- **Manteniendo la primera línea base:** 4 de 4.

| IMS (12 rodamientos, 4 fallos) | Recalibra tras parada | Línea base fija |
|---|---|---|
| B1, RMS absoluto | 4/4 · FA en 10/12 | 3/4 · FA en 10/12 |
| `ratio2`, RMS absoluto | 2/4 · FA en 4/12 | 4/4 · FA en 4/12 |
| `ratio2`, RMS / mediana del eje | 2/4 · FA en 1/12 | 3/4 · FA en 1/12 |
| `lcusum`, RMS / mediana del eje | 2/4 · FA en 1/12 | **4/4 · FA en 1/12** (0.010 episodios/día) |
| v2 elegido en desarrollo (Mahalanobis 2D, modo común aditivo) | 4/4 · FA en 6/12 (0.099) | — |

Las detecciones de B1 en el ensayo 1, con 249 y 397 h de antelación,
coinciden con paradas largas de la grabación, como ya se vio en v1
([`resultados_ims.md`](resultados_ims.md)). No son creíbles.

Dividir por la mediana del eje en lugar de restarla, que fue lo que se hizo
en v2, cancela lo que cambia en todos los rodamientos a la vez tras una
parada sin borrar la historia de cada uno. Las antelaciones de `lcusum`
relativo con línea base fija son de 10, 101, 47 y 26 h.

## 5. Campana de Gauss como filtro de las variaciones de corrida

La pregunta es si una campana de Gauss puede separar la variación normal de
una corrida de la degradación. Se probaron dos formas, con
`analisis_fallos_v2.py bell` (salida en
[`rtf_v2/analisis/campana.txt`](rtf_v2/analisis/campana.txt)).

**v2 ya era una campana.**
- **La distancia de Mahalanobis es una campana de Gauss multivariante** y
  B1 es una campana de una variable (±3σ).
- **El problema no era la falta de campana:** su ancho se estimaba con la
  ventana de referencia de minutos, y el nivel se desplaza después.

**(a) Campana ajustada entre corridas.**
- **Cómo se ajusta:**
  - Para cada rodamiento, la campana se ajusta con la variación sana de
    ln(RMS/línea base) de los *otros* rodamientos de la misma condición de
    ensayo.
  - Se deja fuera el evaluado y se toma como sana la primera mitad, o el
    primer 30 %, de su vida.
  - Alarma por encima de centro + 3·ancho.
- **Es una matriz de comparación:** cada corrida se compara con la
  distribución de las demás, no con su propia ventana inicial.

**(b) Suavizado gaussiano en el tiempo.** Es una media de las últimas 7
capturas con pesos de media campana (σ = 2 capturas), antes de la regla de
2× la línea base. Es causal: solo usa capturas pasadas.

| FEMTO + XJTU-SY (23 ensayos) | Detecta | Ensayos con FA | Antelación (mediana, FEMTO / XJTU) |
|---|---|---|---|
| Campana entre corridas, media/σ, sano = 50 % | 17/23 | 8/23 | 0.29 h / 1.6 h |
| Campana entre corridas, media/σ, sano = 30 % | 18/23 | 10/23 | 0.33 h / 1.6 h |
| Campana entre corridas, mediana/MAD, sano = 50 % | 16/23 | 10/23 | 0.14 h / 1.6 h |
| Campana entre corridas, mediana/MAD, sano = 30 % | 15/23 | 11/23 | 0.29 h / 1.6 h |
| `ratio2` (2× la línea base) | 21/23 | 6/23 | 0.28 h / 2.1 h |
| **Suavizado gaussiano + 2×** | **21/23** | **5/23** | 0.12 h / 2.1 h |

**La campana entre corridas mejora a v2 y a B1, pero no a la regla de 2×,
porque la variación sana no es gaussiana:**
- **Tiene colas pesadas.** El exceso de curtosis de ln(RMS/base) en la
  parte sana es 6.2 en FEMTO y 3.9 en XJTU-SY.
- **Una campana de Gauss se queda corta.** Por encima de μ + 3σ cae el
  2.6 % y el 1.8 % de las capturas sanas, frente al 0.13 % que predice la
  campana (unas 14–20 veces más).
- **El umbral sale demasiado estrecho**, unas 1.2–1.3 veces la línea base
  en la mayoría de condiciones. En la condición 2 de FEMTO pasa lo
  contrario: el ancho se infla a 3–5× porque dos rodamientos (Bearing2_1 y
  Bearing2_2) ya se degradan en la primera mitad y contaminan la campana.
- **Una campana robusta (mediana/MAD) no lo arregla.** Estima mejor el
  centro, pero sigue sin cubrir las colas.

**El suavizado gaussiano sí ayuda, pero poco.** Quita una falsa alarma
más (5 ensayos con falsa alarma en vez de 6). A cambio retrasa el aviso en
FEMTO, de 0.28 h a 0.12 h de antelación.

**Conclusión:**
- **El diagnóstico es correcto:** el fallo viene de la ventana de la que
  sale la referencia.
- **Hay dos formas de arreglarlo que no exigen que la variación normal sea
  gaussiana:**
  - **un umbral físico** (2×);
  - **un cuantil empírico de la flota.** Por ejemplo, el percentil 99.9 de
    ln(RMS/base) en las corridas sanas. Daría unas 4.6× en FEMTO y 1.6× en
    XJTU-SY: el factor cambia mucho entre bancos de ensayo, así que hay que
    estimarlo por máquina. No se ha probado como detector.

## 6. Persistencia e histéresis con el bloque `alarm`

El bloque `alarm` ([`docs/ALARM.md`](../../docs/ALARM.md)) escribe la regla
de 2× con persistencia ("durante N minutos") y con un despeje por debajo de
otro umbral. Aquí se usa con su semántica de referencia, con la línea base
de cada RMS igual a la media de la referencia, y con la misma supervisión y
evaluación (`analisis_fallos_v2.py alarm`, salida en
[`rtf_v2/analisis/bloque_alarm.txt`](rtf_v2/analisis/bloque_alarm.txt)).

| Regla | FEMTO detecta · con FA · antelación | XJTU-SY | IMS (sin modo común) |
|---|---|---|---|
| 2× inmediato | 14/16 · 6/16 · 0.28 h | 7/7 · 0/7 · 2.1 h | 2/4 · 4/12 · 47 h |
| **2× durante 1 min, despeje < 1.5× durante 10 min** | **14/16 · 3/16** · 0.06 h | 7/7 · 0/7 · 2.1 h | 2/4 · 4/12 · 47 h |
| 2× durante 5 min, despeje < 1.5× durante 10 min | 6/16 · 3/16 · 0.86 h | 7/7 · 0/7 · 2.0 h | 2/4 · 4/12 · 47 h |

**Comprobación:** la primera fila coincide exactamente con `ratio2`, así que
el bloque implementa la regla que dice.

**Lo que muestra la tabla:**
- **Con persistencia de 1 minuto, FEMTO y XJTU-SY suman 21 de 23 fallos
  detectados y falsas alarmas en 3 de 23 ensayos (13 %).** Cumpliría G1
  (≥ 70 %) y G2 (≤ 20 %). Pero es una de las 18 variantes probadas sobre
  datos ya vistos: es justo el tipo de resultado que hay que confirmar con
  datos nuevos antes de creérselo.
- **El coste es la antelación.** En FEMTO, la mediana baja de 17 a 4
  minutos antes del final del ensayo. Los fallos de FEMTO son rápidos, y
  exigir que el exceso dure 1 minuto retrasa el aviso.
- **Con 5 minutos se pierden la mayoría de los fallos de FEMTO** (6 de 16):
  el exceso no dura tanto antes del final.
- **En XJTU-SY no cambia nada.**
- **En IMS tampoco:** con capturas cada 10 minutos, "1 min" y "5 min" son
  una sola captura.

## 7. Qué cambiar

**En el método** (para preregistrar en v3, no para afirmar ya):

1. **Umbral sobre el cambio físico, no sobre el σ de la referencia.** La
   variante principal sería `ratio2`, alarma cuando el RMS duplica la línea
   base; la secundaria, `lcusum`. Es la forma habitual de fijar alarmas
   de vibración (múltiplos de la línea base, zonas ISO 20816), y es robusta
   a referencias cortas.
2. **Solo subidas.** Una bajada de vibración no es un síntoma de fallo de
   rodamiento.
3. **Línea base persistente entre paradas.** El modo común se trata como
   cociente con la mediana del eje cuando hay varios rodamientos por eje.
4. **Mahalanobis + CUSUM solo donde la referencia cubra la variabilidad
   sana**, como un régimen estacionario con una referencia de días (IMS) o
   procesos con el punto de trabajo fijo. Ahí es donde funcionó. Detecta
   cambios multivariantes que un umbral sobre el RMS no ve, pero exige una
   referencia representativa.

**En la evaluación:**

5. **"La primera mitad de la vida es sana" es una aproximación demasiado
   gruesa** para los rodamientos que se degradan pronto (FEMTO Bearing2_1 y
   2_2). En v3 conviene fijar el tramo sano con un criterio independiente
   del detector, o informar también del resultado con el primer 30 % como
   tramo sano.
6. **8 de 15 ensayos de XJTU-SY no fueron evaluables** con 144 capturas de
   referencia. Con una regla que no depende del σ, la referencia puede ser
   más corta (72 capturas) sin perder robustez.

**En VRAL** (el compilador y las herramientas, no el lenguaje):

7. **No hace falta cambiar el lenguaje.**
   - **`ratio2` es `band_4d.vral` con `lim = 2 × base`.** El kernel
     compilado reproduce exactamente a Python en los 32 ensayos con los
     límites de B1. Con los de `ratio2` solo cambian los valores, pero no se
     ha vuelto a ejecutar.
   - **El CUSUM por canal sobre ln(RMS) cabe en la gramática actual:**
     varios campos escalares de estado, `max` y división.
     [`../lcusum_2ch.vral`](../lcusum_2ch.vral) compila hasta el IR; su
     equivalencia numérica no se ha comprobado todavía. El logaritmo lo
     calcula quien extrae las variables, igual que hoy la log-curtosis.
8. **`vralc-calibrate`** debería ofrecer límites por múltiplo de la línea
   base (alerta y peligro) además del objetivo de ARL0. También debería
   avisar cuando la referencia dura minutos y el objetivo de falsas alarmas
   es de semanas, porque esa extrapolación es justo la que falló aquí.
9. **Los ejemplos y la documentación** deberían presentar la banda por
   múltiplo de la línea base como plantilla por defecto para vibración, y
   Mahalanobis + CUSUM como la opción para regímenes estacionarios.

## 8. Siguiente prueba confirmatoria (v3)

> **Hecha.** Se preregistró en Paderborn (el resto de candidatos se descartó
> antes de descargar): ver [`resultados_rtf_v3.md`](resultados_rtf_v3.md).
> La regla cumplió los criterios por un margen de un ensayo; las bandas de
> velocidad no cambiaron nada en ese banco.

- **Protocolo:** congelar el método (puntos 1–3, con `ratio2` como variante
  principal), las métricas (G1 y G2 de v2, más la variante con el primer
  30 % como tramo sano) y la regla de parada, y publicarlo **antes** de
  descargar los datos.
- **Datos que no se han usado.** Son candidatos según un índice comunitario
  ([awesome-bearing-dataset](https://github.com/VictorBauler/awesome-bearing-dataset));
  hay que confirmar licencia, tamaño y formato antes de preregistrar:
  - **UNSW** (2022): 4 ensayos hasta el fallo, varias velocidades.
  - **Universidad de Ferrara** (2024): 6 ensayos acelerados; capturas de
    5 s cada 5 min.
  - **KAIST** (2024): 1 rodamiento, 128 h.
  - **Paderborn, run-to-failure con carga y velocidad variables** (2024).
  - **Rodamiento del eje rápido de un aerogenerador de 2 MW** (Green Power
    Monitoring Systems, vía MathWorks): 50 días de operación real, una
    captura al día; CC BY-NC-SA.

  Este último es el más parecido a una planta. En él los parámetros en
  tiempo de reloj tienen sentido.
- **Qué contaría como éxito:**
  - **`ratio2` cumple G1 y G2 en datos nuevos.** VRAL tendría un detector
    por defecto validado y compilado.
  - **No los cumple.** Queda confirmado que el valor de VRAL es compilar
    la lógica de alarma que elija el usuario, como ya dice el README.
