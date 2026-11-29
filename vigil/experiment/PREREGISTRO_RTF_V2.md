# PREREGISTRO v2 — Método corregido en datasets nuevos (FEMTO, XJTU-SY)
> Congelado antes de descargar FEMTO/PRONOSTIA y XJTU-SY (29-11-2026). NO
> modificar con resultados a posteriori; cualquier desviación se documenta en
> `resultados_rtf_v2.md`.

## Contexto

El método v1 falló en NASA IMS (`resultados_ims.md`): avisaba a tiempo, pero
daba demasiadas falsas alarmas. Las correcciones se diseñaron y eligieron
**usando IMS como conjunto de desarrollo**. Ese registro está en
`resultados_rtf_v2.md` (sección "Desarrollo en IMS"), con todas las
variantes probadas y no solo la elegida, y por eso **IMS ya no sirve como
prueba**. La prueba confirmatoria es esta, con dos datasets que no se han
descargado ni visto:

- **FEMTO/PRONOSTIA** (IEEE PHM 2012, FEMTO-ST), `10. FEMTO Bearing.zip`
  del repositorio de NASA PCoE. Se usan 17 ensayos hasta el fallo:
  `Learning_set` (6) y `Full_Test_Set` (11). Se descarta `Test_set`, que
  repite los ensayos de prueba truncados. Una captura de 0.1 s (2560
  muestras a 25.6 kHz) cada 10 s, con acelerómetro horizontal y vertical.
- **XJTU-SY** (Univ. Xi'an Jiaotong / Changxing Sumyoung), distribución
  oficial (Dropbox, MEGA, Google Drive o Baidu, enlazados desde la página
  del autor). Son 15 ensayos hasta el fallo en 3 condiciones; una captura
  de 32 768 muestras cada minuto, horizontal y vertical. Si no se puede
  descargar de ninguna fuente oficial, se informa y se evalúa solo FEMTO.

## Método v2 (fijo)

- **Variables por captura:** [RMS_h, log κ_h, RMS_v, log κ_v], con κ la
  curtosis de Pearson. El kernel es `vigil/rtf_4d.vral`, compilado por
  `vralc` a `.so`.
- **Supervisión** (`vralc/src/supervisor.py`), con estos parámetros:

  | Parámetro | Valor |
  |---|---|
  | Referencia | primeras 144 capturas de cada tramo (mitad para media/Σ⁻¹ OAS, mitad para k/h) |
  | Tramo nuevo | hueco > 6 ticks nominales |
  | Cierre de episodio | 144 ticks sin alarma |
  | Objetivo | una falsa alarma cada 30 días por rodamiento, con el tick real |
  | Calibrador | el de `vralc`, decay 0.99, k_sigma 0.5 |
  | Adaptación | la media de referencia sigue la deriva lenta con τ = 3 días, solo sin episodio abierto |

- **Modo común:** no aplica, porque hay un solo rodamiento por ensayo.
- **Comparaciones**, con la misma supervisión:
  - **B1:** alguna variable RMS > media + 3σ.
  - **B2:** T² de Hotelling con límite F al ARL0 del objetivo.
  - **B3:** Isolation Forest (100 árboles, semilla 0), con umbral en el
    máximo de la referencia.

## Evaluación

- **Zonas:** la primera mitad de la vida de cada ensayo se da por sana; la
  segunda contiene la degradación. Es una convención, porque los datasets
  no marcan el inicio del fallo.
- **Falsa alarma:** episodio abierto en la zona sana.
- **Detección:** episodio abierto en la segunda mitad. La antelación es el
  tiempo desde ese episodio hasta el final del ensayo.
- **Ensayo evaluable:** la referencia termina antes de la mitad de la vida.
  Los no evaluables se listan y quedan fuera de los porcentajes.

## Criterios (sobre los ensayos evaluables de FEMTO y XJTU-SY juntos)

| criterio | umbral | tipo |
|---|---|---|
| G1: VRAL detecta (episodio en la segunda mitad) | ≥ 70 % de los ensayos | obligatorio |
| G2: ensayos con alguna falsa alarma de VRAL | ≤ 20 % | obligatorio |
| G3: VRAL frente a B1–B3 (detección y falsas alarmas) | — | informativo |

**Lectura acordada antes de ver los datos:**

- **SEGUIR:** G1 y G2 se cumplen.
- **PARAR las afirmaciones sobre el detector:** G2 falla **y** VRAL no
  mejora a B1, es decir, no detecta más ensayos con igual o menos ensayos
  con falsas alarmas. VRAL se reposiciona como compilador de detectores
  auditables y deterministas diseñados por el usuario, sin prometer un
  detector propio.
- **Cualquier otro caso:** se sigue con el punto débil identificado como
  trabajo concreto, y se documenta como resultado mixto.

## Lo que NO se ajusta a posteriori

- Los parámetros de arriba, las variables y la convención de media vida.
- Los umbrales de B1–B3.
- Los criterios y su lectura.
- Si un archivo no se puede leer, se documenta y se excluye ese ensayo sin
  cambiar nada más.
