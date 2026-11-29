# PREREGISTRO v3 — Regla de alarma con bandas de velocidad, en datos nuevos (Paderborn)
> Congelado antes de descargar el dataset (29-11-2026). NO modificar con
> resultados a posteriori. Cualquier desviación se documenta en
> `resultados_rtf_v3.md`.

## Contexto

- **v2 falló** (`resultados_rtf_v2.md`): el detector Mahalanobis + CUSUM no
  cumplió los criterios en FEMTO y XJTU-SY.
- **Un análisis posterior, exploratorio** (`analisis_fallos_v2.md`), encontró
  una regla que habría cumplido los dos criterios en esos mismos datos:
  alarma cuando el RMS supera 2× su línea base durante 1 minuto, despeje
  bajo 1.5× durante 10 minutos.
  - **Esa regla se eligió después de ver los datos,** entre 18 variantes.
  - **Las bandas de velocidad del bloque `alarm`** (`docs/ALARM.md`) solo se
    han probado con datos sintéticos.
- **Esta prueba confirma o descarta las dos cosas** con datos que no se han
  descargado ni visto.

## Datos

**Dataset:** *Run-to-failure data set of ball bearings subjected to
time-varying load and speed conditions* (LDM, Universidad de Paderborn).
- **Origen:** Zenodo, registro conceptual 10805042, versión 10868257.
- **Licencia:** CC BY 4.0.
- **Volumen:** unos 152 GB en zip.

Según su descripción (`LDM_UPB_Run-to-failure_data_set_of_ball_bearings.pdf`,
leída antes de este preregistro):

- **Ensayos:** 17 rodamientos 61806-2RS (B01–B17) llevados hasta el fallo,
  sin defecto provocado.
- **Capturas:** una de 1.6 s cada ~12 s, con dos acelerómetros (`A`, `C`).
  Se muestrean a 128 kHz hasta B09 y a 64 kHz desde B10.
- **Velocidad:** se elige al azar entre capturas dentro de un rango por
  ensayo, y se mide en cada captura (`meanAbs_speed / rpm`, en
  `Bxx_operatingConditions.csv`).
- **Carga:** la carga estática y la dinámica también varían.
- **Final del ensayo:** vibración de la carcasa en [6, 10] g o temperatura
  de 110 °C.

**Ensayos incluidos:** los 14 que terminan por uno de esos criterios.

| Velocidad | Ensayos |
|---|---|
| Variable (11) | B02, B03 (2400–3000 rpm); B04, B07, B08, B09 (1500–3000); B06 (1500–3600); B10, B11, B12, B13 (1500–2700) |
| Constante, 2700 rpm (3) | B14, B15, B17 |

**Excluidos antes de ver los datos:**
- **B01:** sin criterio de fallo fijado.
- **B05:** interrumpido a propósito.
- **B16:** la tabla 3 de la descripción no le da criterio.

**Otros candidatos descartados, también antes de ver los datos:**
- **UNSW:** no documenta el tiempo entre capturas, y la regla lo necesita
  para convertir minutos en capturas.
- **KAIST:** un solo ensayo, a velocidad constante.
- **Aerogenerador de MathWorks:** una captura al día; "1 minuto" no tiene
  sentido.
- **Ferrara:** la página no es accesible.

## Variables por captura (fijas)

- **`rms_a`, `rms_c`:** el RMS sin la media (componente alterna) de
  `accHorizRear_A` y `accHorizFrontal_C` en la captura de 1.6 s. La
  conversión de voltios a g es una constante por canal y se cancela en los
  cocientes y en B1.
- **`rpm`:** `meanAbs_speed / rpm` de la fila correspondiente de
  `Bxx_operatingConditions.csv`.
- **Tiempo:** el `dateTime` de esa misma fila.
- **Correspondencia:** la fila *i* corresponde a la captura *i* en orden. Si
  el número de filas y de capturas no coincide, se alinean por orden, se
  recorta al menor y se informa.

## Métodos (fijos)

**M1 (principal): la regla del bloque `alarm`,** con reglas por punto:

```
alarm Paderborn
    signals rms_a rms_c
    speed   rpm
    tick    12 s
    bands   e0 e1 e2 e3
    point rms_a alert > 2 x baseline for 1 min, clear < 1.5 x baseline for 10 min
    point rms_c alert > 2 x baseline for 1 min, clear < 1.5 x baseline for 10 min
end
```

- **Tick:** el nominal, 12 s. Así, 1 min son 5 capturas y 10 min, 50.
- **Bandas:** se toma el rango de velocidad fijado para el ensayo, [lo, hi]
  (tabla 2 de la descripción y tabla de arriba).
  - **Velocidad variable:** tres bandas iguales, con bordes
    e0 = 0.98·lo, e1 = lo + (hi − lo)/3, e2 = lo + 2(hi − lo)/3 y
    e3 = 1.02·hi.
  - **Velocidad constante:** una sola banda (0.98·2700, 1.02·2700].
- **Línea base:**
  - **Valor:** la media de cada RMS en las capturas de referencia de cada
    banda.
  - **Referencia:** los primeros 60 min del ensayo.
  - **Banda con pocas capturas:** si alguna tiene menos de 30, la referencia
    se alarga hasta que todas lleguen a 30, con un máximo de 3 h.
  - **Banda sin calibrar:** la que no llegue queda así (línea base NaN). En
    ella no se alarma ni se despeja: los contadores vuelven a 0.
- **Implementación:** es la semántica de `vralc/src/alarm.py`
  (`alarm.Reference`), la misma que el binario compilado reproduce bit a bit
  (`vralc/tests/test_alarm*.py`).

**M2 (control de las bandas):** la misma regla con una sola banda
(0.98·lo, 1.02·hi] y la línea base de los primeros 60 min.

**B1 (comparación):** alarma si el RMS de algún canal supera la media + 3σ
de su referencia (los primeros 60 min). Es la regla de v2, sin memoria y con
una sola línea base.

## Evaluación

- **Alarma por captura:**
  - **M1, M2:** veredicto ALERTA o PELIGRO.
  - **B1:** algún canal por encima de su límite.
- **Episodio:** se abre con una alarma si no hay otro abierto, y se cierra
  tras 10 min sin alarmas. No se recalibra tras huecos en la grabación. Se
  vigila desde el final de la referencia.
- **Zonas:** la primera mitad de la vida (del primer al último `dateTime`)
  se da por sana. Es la misma convención que en v2.
  - **Falsa alarma:** un episodio que empieza en la zona sana, después de la
    referencia.
  - **Detección:** un episodio que empieza en la segunda mitad. La
    antelación es el tiempo hasta el final del ensayo.
- **Variante informativa:** la zona sana como el primer 30 % de la vida.
- **Ensayo evaluable:** la referencia termina antes de la mitad de la vida.

## Criterios (sobre los 14 ensayos)

| Criterio | Umbral | Tipo |
|---|---|---|
| G1: M1 detecta | ≥ 70 % de los ensayos evaluables (≥ 10 de 14) | obligatorio |
| G2: ensayos con alguna falsa alarma de M1 | ≤ 20 % (≤ 2 de 14) | obligatorio |
| G3: M1 frente a M2 en los 11 ensayos de velocidad variable | — | informativo: efecto de las bandas |
| G4: M1 frente a B1 | — | informativo |

**Lectura acordada antes de ver los datos:**

- **REGLA VALIDADA:** G1 y G2 se cumplen. VRAL puede presentar la regla, con
  bandas de velocidad, como un valor por defecto validado en un dataset
  público de rodamientos hasta el fallo, de un solo laboratorio y con 14
  ensayos, y con ese alcance, nada más amplio.
- **REGLA NO VALIDADA:** G1 o G2 fallan. No se afirma nada sobre la regla por
  defecto, se informa qué criterio falló y por qué, y VRAL sigue
  presentándose como compilador de la lógica de alarma del ingeniero.
- **Bandas de velocidad:**
  - **Se afirma que ayudan** solo si M1 tiene menos ensayos con falsa alarma
    que M2 en los 11 de velocidad variable, y detecta al menos los mismos.
  - **En cualquier otro caso** no se afirma nada sobre ellas.

## Lo que NO se ajusta a posteriori

- **Fijo:** las variables, la regla y sus factores y duraciones, las bandas,
  la referencia, la convención de media vida y los criterios con su lectura.
- **Si un archivo no se puede leer:** se documenta y se excluye esa captura,
  o el ensayo si es su archivo de condiciones de operación, sin cambiar nada
  más.
- **El cargador** (`vigil/experiment/rtf_v3.py`) se puede corregir si el
  formato real no coincide con la descripción, como pasó en v2. Cada
  corrección se documenta, y el método no cambia.

## Ejecución

- **Dónde:** una VM Linux de DigitalOcean.
- **Datos:** cada zip se descarga de Zenodo, se comprueba su MD5 contra el
  del registro, se procesa en flujo (cada `.mat` se lee del zip sin
  extraerlo a disco) y se borra. Los MD5 quedan en
  `rtf_v3/datos_md5.txt`.
- **Código:** `vigil/experiment/rtf_v3.py`, en el commit de este
  preregistro.
