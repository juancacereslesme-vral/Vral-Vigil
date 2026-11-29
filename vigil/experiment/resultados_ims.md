# Resultados — NASA IMS (degradación hasta el fallo)

Protocolo: [`PREREGISTRO_IMS.md`](PREREGISTRO_IMS.md), publicado antes de
descargar los datos (commit `fb3de3f`; `0b95b58` en el historial original). Script:
[`ims_validation.py`](ims_validation.py). Salida:
[`resultados_ims_protocolo.txt`](resultados_ims_protocolo.txt) y
[`resultados_ims.json`](resultados_ims.json).

**Entorno:**
- VM de DigitalOcean (Intel Xeon Platinum 8168), Ubuntu 24.04, clang 18,
  Python 3.12, numpy 2.5.5, scipy 1.18.1, scikit-learn 1.9.1, pandas 3.1.1;
  29-11-2026.
- **Datos:** `4. Bearings.zip` del repositorio de NASA PCoE,
  1 075 597 174 bytes, SHA-256
  `21001ac266c465f5d345ec42d7b508c6a6328487fd9d4d7774422dd5ea10ad83`.
- **Capturas por ensayo:**

  | Ensayo | Capturas | Duración |
  |---|---|---|
  | 1 | 2156 | 34.5 días |
  | 2 | 984 | 6.8 días |
  | 3 | 6324 | 44.7 días (carpeta `4th_test/txt`) |

## Veredicto del protocolo: FRACASO

| Criterio | Resultado | ¿Cumple? |
|---|---|---|
| G1: VRAL alarma antes del final en E1-R3, E1-R4 y E2-R1 | antelación de 657 h, 623 h y 72 h | sí, formalmente (ver abajo) |
| G2: alarmas de VRAL en sanos ≤ 2 × lo esperado | 6094 alarmas en 203.4 días-rodamiento, frente a ≤ 13.6 | **no** |

### Primera alarma en los rodamientos que fallan (h desde el inicio / antelación en h)

| Rodamiento | VRAL | B1 media+3σ RMS | B2 T² Hotelling | B3 Isolation Forest |
|---|---|---|---|---|
| E1-R3 (pista interior) | 170.6 / 657.0 | 170.6 / 657.0 | 170.6 / 657.0 | 208.1 / 619.5 |
| E1-R4 (elemento rodante) | 204.9 / 622.7 | 219.9 / 607.6 | 210.1 / 617.5 | 714.5 / 113.1 |
| E2-R1 (pista exterior) | **91.5 / 72.3** | 85.3 / 78.5 | 88.8 / 75.0 | 107.8 / 56.0 |
| E3-R3 (pista exterior) | 43.8 / 1029.5 | 760.1 / 313.2 | 63.9 / 1009.3 | 1048.4 / 24.8 |

### Alarmas en los rodamientos sanos (203.4 días-rodamiento; esperadas con el objetivo de VRAL: 6.8)

| Método | Alarmas | Por día |
|---|---|---|
| VRAL | 6094 | 29.96 |
| B1 media+3σ RMS | 5251 | 25.82 |
| B2 T² Hotelling | 17 150 | 84.33 |
| B3 Isolation Forest | 136 | 0.67 |

## Lectura

1. **El G1 del ensayo 1 no es atribuible a los fallos.** La grabación del
   ensayo 1 se interrumpe a las 22 h durante 6.2 días (8906 min) y tiene
   otras paradas más adelante. Al reanudarse, a las ~170 h, el RMS de los
   **cuatro** rodamientos sube un ~17 % a la vez (0.129 → 0.154 g en R1).
   Los cuatro, sanos y fallados, alarman a las 170.6 h con VRAL, B1 y B2. Las
   "antelaciones" de 657 h y 623 h miden esa parada, no la degradación. La
   señal del fallo aparece al final: la log-curtosis de R3 y R4 pasa de
   ~1.2–1.4 a 1.82–1.83 en las últimas ~130 h. **Detección temprana
   creíble: solo en E2-R1, con 72 h de antelación**. Ahí VRAL avisa algo
   después que media+3σ (78 h) y antes que Isolation Forest (56 h).
2. **Las falsas alarmas vienen de la no estacionariedad, no del umbral.**
   - **Ensayo 3:** los rodamientos sanos alarman a las 25–42 h, justo al
     acabar la ventana de referencia. Las primeras 24 h no representan la
     variabilidad normal de semanas de operación (rodaje, temperatura,
     deriva).
   - **Ensayo 1:** la parada desplaza a todos.
   - **Ensayo 2:** los sanos alarman a las 118–149 h, después que el
     rodamiento que falla, cuando su vibración ya se transmite por el eje.

   El objetivo de una falsa alarma cada 30 días se cumple solo si el
   proceso en control sigue siendo como en la ventana de referencia, y en
   IMS no lo es.
3. **Contar tick a tick exagera.** Con un cambio de nivel persistente, el
   CUSUM reiniciado vuelve a alarmar enseguida, y eso da cientos de alarmas
   por un solo suceso. El protocolo contaba alarmas tick a tick; un operador
   vería una alarma enclavada.

## Análisis exploratorio (posterior, NO confirmatorio)

Diseñado después de ver los resultados, para entender el fallo del G2.
Script: [`ims_exploratory.py`](ims_exploratory.py). Salida:
[`resultados_ims_exploratorio.txt`](resultados_ims_exploratorio.txt).
Cualquier conclusión necesita un protocolo nuevo y otro dataset.

- **Episodios en vez de alarmas tick a tick.** Una alarma abre un episodio
  si la anterior fue hace más de 24 h. Así, VRAL da **14 episodios** en los
  rodamientos sanos (0.069 al día, ~1 cada 15 días por rodamiento), frente a
  los 6.8 del objetivo:

  | Método | Episodios en sanos |
  |---|---|
  | VRAL | 14 |
  | B1 media+3σ RMS | 24 |
  | B2 T² Hotelling | 20 |
  | B3 Isolation Forest | 9 |

  Casi todo el exceso de alarmas era el mismo suceso repetido.
- **Rechazo del modo común.** A cada variable se le resta la mediana de los
  cuatro rodamientos.
  - Las alarmas tick a tick de VRAL en sanos bajan de 6094 a 2768.
  - En E3-R3 la primera alarma pasa de 43.8 h, que era deriva, a 1018.9 h:
    **54 h antes del final**, una detección plausible del fallo real.
  - E2-R1 se mantiene (90.0 h, 73.8 h de antelación).
  - La parada del ensayo 1 sigue perturbando (E1-R3 a las 171.7 h): no
    afecta a todos los rodamientos por igual.

## Qué implica para VRAL

1. **Referencia más larga y re-referenciado tras paradas.** Hace falta
   detectar huecos y arranques y recalibrar después: la práctica de
   "re-baselining tras mantenimiento".
2. **Alarmas enclavadas con reconocimiento (ISA-18.2).** El veredicto tick a
   tick no es la unidad que ve un operador.
3. **Comparación entre rodamientos del mismo eje (modo común).** Es justo lo
   que permiten las primitivas `nb_*` de VRAL; queda por evaluar con un
   protocolo propio.
4. **Las comparaciones clásicas (media+3σ, T²) fallan igual o peor.**
   Isolation Forest da menos falsas alarmas porque es más conservador, a
   costa de avisar mucho más tarde (56 h frente a 72 h en E2-R1, y 113 h
   frente a 623 h en E1-R4).
