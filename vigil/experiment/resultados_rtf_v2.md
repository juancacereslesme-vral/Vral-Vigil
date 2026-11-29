# Resultados v2 — método corregido, prueba en FEMTO y XJTU-SY

**Protocolo:** [`PREREGISTRO_RTF_V2.md`](PREREGISTRO_RTF_V2.md), commit
`ec19905` (`919bdcf` en el historial original), publicado antes de descargar FEMTO y XJTU-SY.

**Código:** [`rtf_validation.py`](rtf_validation.py),
[`../../vralc/src/supervisor.py`](../../vralc/src/supervisor.py) y
[`../rtf_4d.vral`](../rtf_4d.vral). Son idénticos, por SHA-256, a los del
commit preregistrado.

**Salidas:** [`rtf_v2/`](rtf_v2/).

**Entorno:**
- VM de DigitalOcean (Xeon 8168), Ubuntu 24.04, clang 18 y Python 3.12;
  29-11-2026.
- Datos, con SHA-256 en [`rtf_v2/datos_sha256.txt`](rtf_v2/datos_sha256.txt):
  - **FEMTO:** `10. FEMTO Bearing.zip` de NASA PCoE.
  - **XJTU-SY:** las 6 partes `.rar` de la carpeta oficial de Google Drive.
    MEGA no devolvió contenido.

## Veredicto: PARAR las afirmaciones sobre el detector

Ensayos evaluables de FEMTO (16 de 17) y XJTU-SY (7 de 15) juntos:

| Método | Detecta | Ensayos con falsa alarma |
|---|---|---|
| **VRAL v2** (Mahalanobis + CUSUM supervisado) | **8/23 (35 %)** | **19/23 (83 %)** |
| B1 media + 3σ sobre RMS | 16/23 (70 %) | 14/23 (61 %) |
| B2 T² de Hotelling | 6/23 (26 %) | 20/23 (87 %) |
| B3 Isolation Forest | 11/23 (48 %) | 15/23 (65 %) |

- **G1** (detecta en ≥ 70 % de los ensayos): **no se cumple** (35 %).
- **G2** (falsas alarmas en ≤ 20 % de los ensayos): **no se cumple** (83 %).
- **Lectura fijada antes de ver los datos.** G2 falla y VRAL no mejora a B1:
  detecta menos ensayos (8 frente a 16) y tiene más con falsas alarmas (19
  frente a 14). El protocolo manda **parar las afirmaciones sobre el
  detector** y posicionar VRAL como compilador de detectores auditables y
  deterministas diseñados por el usuario.

**Por dataset:**

| | VRAL detecta | VRAL con falsa alarma | B1 detecta | B1 con falsa alarma |
|---|---|---|---|---|
| FEMTO (16 evaluables) | 7 | 13 | 12 | 10 |
| XJTU-SY (7 evaluables) | 1 | 6 | 4 | 4 |

En XJTU-SY no son evaluables 8 ensayos: viven menos de 288 min y la
referencia (144 capturas, una por minuto) no termina antes de la mitad de su
vida. En FEMTO no es evaluable uno (Bearing2_7, 38 min).

## Por qué falla

- **Alarma pronto y se queda enclavado.** En FEMTO, VRAL abre un episodio
  entre el 6 % y el 39 % de la vida en 13 de 16 ensayos. Como la alarma
  vuelve a dispararse, el episodio no se cierra, y en la segunda mitad no hay
  un episodio nuevo que contar como detección. Un operador vería una alarma
  encendida casi desde el principio.
- **La referencia es corta frente a la variación normal.** 144 capturas son
  24 min en FEMTO y 2.4 h en XJTU-SY. El CUSUM sobre la distancia de
  Mahalanobis de 4 variables, incluida la log-curtosis, es muy sensible, y el
  ARL0 se calibra con 72 capturas suponiendo que el resto de la vida sana se
  parece a ellas. En estos ensayos acelerados no es así: el rodaje y la
  temperatura cambian la señal mucho antes del fallo.
- **La banda simple sobre el RMS es más robusta.** Solo mira la amplitud y no
  acumula, así que tolera mejor esas variaciones. Es lo que usan los
  fabricantes (zonas ISO, consignas de alerta y peligro).
- **Las correcciones de v2 no se trasladan.** Se diseñaron para lo que se vio
  en IMS en semanas de operación: paradas, deriva lenta, modo común. FEMTO y
  XJTU-SY son ensayos de horas, de un solo rodamiento y sin paradas, así que
  ahí casi no actúan.

El diagnóstico detallado, ensayo a ensayo, y las variantes probadas
después están en [`analisis_fallos_v2.md`](analisis_fallos_v2.md).

## Exploratorio: la banda que sí funcionó, compilada con VRAL

Es un análisis posterior, no confirmatorio:
[`band_in_vral.py`](band_in_vral.py) y [`../band_4d.vral`](../band_4d.vral).

La banda media + 3σ (B1) se puede escribir en VRAL tal como está hoy:
reglas ordenadas sobre `c.payload[0]` y `c.payload[2]`. El binario compilado
reproduce **exactamente** las alarmas de la implementación en Python en los
**32 ensayos** (17 de FEMTO y 15 de XJTU-SY), con la misma supervisión
([`rtf_v2/banda_en_vral.txt`](rtf_v2/banda_en_vral.txt)). Las propiedades
de VRAL se mantienen: sin heap, sin libc, sin saltos.

## Desarrollo en IMS (antes del preregistro)

IMS se usó para diseñar y elegir el método v2. Todas las variantes probadas
están en [`rtf_v2/desarrollo_ims.txt`](rtf_v2/desarrollo_ims.txt).

Los resultados, en episodios de falsa alarma por día-rodamiento y fallos
detectados, sin y con modo común (CM):

| k_sigma | Parada mínima | τ adaptación | Sin CM | Con CM |
|---|---|---|---|---|
| 0.5 | 6 ticks | — | 0.142, 4/4 | 0.135, 4/4 |
| 0.5 | 6 h | — | 0.145, 4/4 | 0.129, 4/4 |
| 1.0 | 6 ticks | — | 0.129, 4/4 | 0.160, 4/4 |
| 1.0 | 6 h | — | 0.151, 4/4 | 0.145, 4/4 |
| **0.5** | **6 ticks** | **3 días** | 0.117, 4/4 | **0.099, 4/4** (elegida) |
| 0.5 | 6 ticks | 7 días | 0.142, 4/4 | 0.135, 4/4 |
| 1.0 | 6 ticks | 3 días | 0.105, 3/4 | 0.111, 4/4 |
| 1.0 | 6 ticks | 7 días | 0.111, 3/4 | 0.123, 4/4 |
| 0.5 | 6 h | 3 días | 0.123, 4/4 | 0.134, 4/4 |

Con la variante elegida, en IMS VRAL quedaba primero: 4/4 detecciones y
0.099 episodios al día, frente a 2/4 y 0.203 de B1. Que en los datos nuevos
quede por detrás de B1 es justo lo que el preregistro estaba pensado para
detectar: **lo ajustado en un dataset no se generalizó**.

## Lo que sigue demostrado

- **El compilador:**
  - código determinista e idéntico entre x86-64 y Cortex-M4F (840/840
    veredictos en la demo de QEMU);
  - 192 bytes y sin saltos;
  - igual de rápido que C;
  - sin heap ni libc, comprobado sobre el binario.
- **La lógica de alarma que usa la industria** (bandas sobre RMS) se expresa
  en VRAL y se compila con esas garantías, reproduciendo exactamente su
  comportamiento.
