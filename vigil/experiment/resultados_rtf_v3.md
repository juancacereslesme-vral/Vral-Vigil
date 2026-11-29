# Resultados v3 — regla de alarma con bandas de velocidad, en Paderborn

**Protocolo:** [`PREREGISTRO_RTF_V3.md`](PREREGISTRO_RTF_V3.md), commit
`7247086` (29-11-2026 14:11 -03; `e8b26a0` en el historial original), publicado antes de descargar los datos.

**Código:**
- **Script:** [`rtf_v3.py`](rtf_v3.py), en el commit del preregistro más las
  correcciones documentadas abajo (`7f18335`, `6312f51`, `35d0346` y
  `de0dd91`; en el historial original, `d08603c`, `2bff071`, `ed27689` y
  `8ddfda6`).
- **Regla:** se evalúa con `alarm.Reference` (`vralc/src/alarm.py`), que el
  binario compilado reproduce bit a bit en x86-64, Cortex-M4F y Cortex-M3.

**Salidas:** [`rtf_v3/`](rtf_v3/).
- **Resultado preregistrado:** `rtf_v3.txt` y `rtf_v3.json`.
- **Análisis posterior:** `rtf_v3_posterior.txt`.
- **Datos:** los MD5 de los 44 zip, comprobados contra los del registro de
  Zenodo (`datos_md5.txt`), y los metadatos del registro
  (`zenodo_record.json`).

**Entorno y datos:**
- **Máquina:** VM de DigitalOcean (2 vCPU), Ubuntu 24.04, Python 3.12,
  numpy y scipy; 29-11-2026.
- **Volumen:** 88 820 capturas de 14 ensayos, sin ningún error de lectura.
- **Reproducción sin descargar los ~152 GB:** con las variables por captura,
  la evaluación local da exactamente lo mismo que en la VM.

## Veredicto: REGLA VALIDADA en el análisis principal, con un margen mínimo

| Método (13 ensayos) | Detecta | Ensayos con falsa alarma | Antelación (mediana) |
|---|---|---|---|
| **M1: 2× durante 1 min, despeje < 1.5× durante 10 min, con bandas** | **11/13 (85 %)** | **2/13 (15 %)** | 3.1 h |
| M2: la misma regla sin bandas | 11/13 | 2/13 | 2.9 h |
| B1: media + 3σ, sin memoria | 11/13 | 4/13 | 3.1 h |

- **G1** (≥ 70 % detectados): **se cumple**.
- **G2** (≤ 20 % de ensayos con falsa alarma, es decir ≤ 2 de 13): **se
  cumple, pero justo en el límite**.
- **G3 (bandas de velocidad): sin efecto.** M1 y M2 dan lo mismo en los 10
  ensayos de velocidad variable: 8 detecciones y 2 con falsa alarma. Según
  la lectura acordada, no se afirma nada sobre las bandas.
- **G4:** M1 tiene la mitad de ensayos con falsa alarma que B1, con las
  mismas detecciones.

**El resultado es frágil, y hay que decirlo con él:**

| Análisis | M1 detecta | M1 con falsa alarma | G2 |
|---|---|---|---|
| Principal: B04 fuera por su archivo de velocidad defectuoso | 11/13 | 2/13 | cumple |
| Sensibilidad A: B04 con la consigna como velocidad | 11/14 | 3/14 (21 %) | **no cumple**, por un ensayo |
| Sensibilidad B: literal, velocidad medida (B04 queda sin evaluar) | 11/13 | 2/13 | cumple |

La zona sana del 30 %, la variante informativa, da 12/13 y 1/13.

**Lectura según el preregistro:**
- **Qué se puede decir:** VRAL puede presentar la regla "2× la línea base
  durante 1 min, despeje bajo 1.5× durante 10 min" como validada en un
  dataset público de rodamientos llevados hasta el fallo.
- **Con qué alcance:** un laboratorio, un tipo de rodamiento y 13 ensayos,
  con un margen de un solo ensayo en G2.
- **Qué no se puede decir:** nada sobre las bandas de velocidad.

## Por ensayo

| Ensayo | Velocidad | Vida (h) | Fin del ensayo | M1: FA · detecta · antelación | M2 | B1: episodios de FA · detecta |
|---|---|---|---|---|---|---|
| B02 | variable, 753–3001 rpm | 5.6 | vibración | 0 · sí · 1.31 h | 0 · sí · 1.31 h | 0 · sí |
| B03 | variable, 2396–2995 rpm | 3.2 | temperatura | 0 · sí · 0.28 h | 0 · sí · 0.29 h | 0 · sí |
| B06 | variable, 750–3596 rpm | 66.5 | vibración | 0 · sí · 15.48 h | 0 · sí · 15.94 h | 40 · sí |
| B07 | variable, 748–3000 rpm | 67.6 | temperatura | 0 · sí · 0.02 h | 0 · sí · 0.02 h | 0 · sí |
| B08 | variable, 750–3000 rpm | 10.6 | temperatura | 0 · sí · 3.56 h | 0 · sí · 3.56 h | 0 · sí |
| B09 | variable, 751–2997 rpm | 12.1 | vibración | **1 · no** | 1 · no | 1 · no |
| B10 | variable, 1–2973 rpm | 19.0 | vibración | 0 · sí · 3.06 h | 0 · sí · 2.95 h | 0 · sí |
| B11 | variable, 1505–2706 rpm | 8.8 | vibración | **1 · no** | 1 · no | 2 · no |
| B12 | variable, 1503–2700 rpm | 2.5 | vibración | 0 · sí · 0.58 h | 0 · sí · 0.89 h | 0 · sí |
| B13 | variable, 1503–2705 rpm | 65.6 | vibración | 0 · sí · 5.91 h | 0 · sí · 5.81 h | 1 · sí |
| B14 | constante (2700, con paradas) | 175.8 | vibración | 0 · sí · 1.30 h | 0 · sí · 1.30 h | 0 · sí |
| B15 | constante, 2698–2705 rpm | 76.0 | temperatura | 0 · sí · 3.64 h | 0 · sí · 3.64 h | 0 · sí |
| B17 | constante, 2697–2704 rpm | 16.4 | vibración | 0 · sí · 3.22 h | 0 · sí · 3.22 h | 0 · sí |
| B04 (consigna; solo sensibilidad A) | variable, 750–2996 rpm | 5.7 | vibración | 1 · no | 1 · no | 1 · no |

El fin del ensayo es el criterio de la tabla 3 de la descripción.

## Lo que muestran los datos

1. **La regla funciona en este banco de ensayos.**
   - **Resultado:** detecta 11 de 13 fallos, con una antelación mediana de
     3 h y un rango de 1 min a 15 h.
   - **Comparación con B1:** tiene la mitad de ensayos con falsa alarma.
   - **Sin ajustes:** las constantes son las de FEMTO y XJTU-SY, fijadas
     antes de descargar este dataset.
2. **Las "falsas alarmas" de M1 parecen degradaciones tempranas.** Es un
   análisis posterior, no confirmatorio (`rtf_v3_posterior.txt`).
   - **Lo que pasa en los tres casos (B09, B11 y B04 con la consigna):** la
     vibración pasa de 1× a 2× su línea base y ya no baja.
   - **Lo que hace la alarma:** se enciende en ese momento y sigue encendida
     en el 100 % de las capturas hasta el final.
   - **Lo que hacen B1 y M2:** lo mismo.

   | Ensayo | Primera alarma | Máximo de RMS/línea base por décimo de vida |
   |---|---|---|
   | B09 | 13 % de la vida | 1.03 · 2.00 · 3.14 · 2.97 · 3.13 · 3.83 · 3.58 · 3.80 · 4.25 · 4.60 |
   | B11 | 37 % | 1.02 · 1.00 · 1.00 · 1.06 · 2.00 · 2.45 · 2.29 · 2.24 · 2.57 · 5.07 |
   | B04 | 39 % | 1.03 · 1.00 · 0.97 · 1.04 · 2.86 · 2.95 · 3.05 · 4.63 · 5.74 · 6.51 |

   **Es el mismo problema que en FEMTO** (Bearing2_1 y 2_2): la convención
   "la primera mitad es sana" cuenta como falsa alarma lo que es el
   principio del fallo. No se puede confirmar sin inspeccionar los
   rodamientos, y no cambia el resultado preregistrado.
3. **Las bandas de velocidad no hicieron falta aquí.**
   - **Lo que pasó:** en este banco, la vibración sana no cambia lo bastante
     con la velocidad (1500–3600 rpm) como para cruzar 2× la línea base,
     así que la regla sin bandas da lo mismo.
   - **Lo que no se demuestra:** que las bandas sobren en general. En una
     máquina cuya vibración crezca más con la velocidad podrían hacer falta,
     pero aquí no se ha podido comprobar.
   - **B1 sí sufre:** no mira la velocidad, mete el rodaje a 750 rpm en su
     referencia y da 40 episodios de falsa alarma en B06.
4. **Los ensayos que acaban por temperatura avisan con poco margen.** B07
   avisa 1 minuto antes del final y B03, 17 minutos. En B07 la vibración no
   sube en todo el ensayo (1.0× por décimo): la regla, que solo mira
   vibración, no ve un fallo que solo se manifiesta en temperatura.
5. **Las grabaciones tienen paradas.** B14 dura 176 h de calendario frente a
   las ~41 h de la descripción, y B07, 68 h frente a 37. En las paradas la
   velocidad baja a ~0 rpm.
   - **M1 y M2:** esas capturas caen fuera de las bandas y no alarman.
   - **La mitad de la vida:** se mide en tiempo, como fija el preregistro.

## Desviaciones del preregistro

Todas se decidieron al descargar, antes de calcular ningún resultado, y
están en el historial de `rtf_v3.py`:

1. **Transporte de la descarga.**
   - **El problema:** Zenodo limita cada conexión a ~1 MB/s. Con una sola,
     la descarga habría tardado unas 50 h.
   - **El cambio:** se descarga con 16 conexiones y dos zips a la vez
     (aria2c), con el mismo MD5. Nada del método cambia.
2. **Columna de tiempo.** La descripción la llama `dateTime`, y en los CSV
   reales es `Time`. Es una corrección de formato del cargador.
3. **Velocidad medida mal escalada en B04.**
   - **Lo que pasa:** `meanAbs_speed` es exactamente la mitad de la consigna
     `setSpeed`, con una mediana de 0.499 frente a 0.999–1.003 en los demás
     ensayos. El rodaje a 750 rpm aparece como 374.
   - **La regla, igual para todos:** si la mediana de medida/consigna está
     fuera de [0.9, 1.1], el archivo de condiciones se trata como
     defectuoso. El ensayo sale de los criterios, como manda el preregistro
     para los archivos defectuosos, y se informa en los dos análisis de
     sensibilidad de arriba.

**Una observación que no es desviación:** casi todos los ensayos empiezan con
un rodaje de unos 10 min a 750 rpm sin carga dinámica. M1 y M2 lo dejan fuera
por velocidad; B1 lo incluye en su referencia, tal como se preregistró.

## Qué significa para VRAL

- **Hay una regla por defecto con respaldo preregistrado.**
  - **En qué se apoya:** cumplió los dos criterios en un dataset que no se
    había visto, con las constantes elegidas en otros datasets.
  - **Hasta dónde llega:** un laboratorio, un tipo de rodamiento, 13
    ensayos y un margen de un ensayo en G2.
  - **Cómo se escribe:** ya compila con la tabla de reglas
    (`alerta 2, durante 1 min; despeje 1,5, durante 10 min`).
- **Las bandas de velocidad no se han validado:** en estos datos no
  cambiaron nada.
- **El detector Mahalanobis + CUSUM de v2 sigue sin respaldo.** No se volvió
  a probar.
- **Siguiente prueba con más valor:** datos de planta y rodamientos de otro
  fabricante o tamaño. Si fuera posible, con inspección de los rodamientos,
  para fechar el inicio real de la degradación en lugar de suponer que la
  primera mitad es sana.
