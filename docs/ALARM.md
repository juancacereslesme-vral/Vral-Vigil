# Reglas de alarma: tabla de reglas y bloque `alarm`

**Estado:** prototipo. Compila y pasa sus tests. La comparación bit a bit con
el binario solo corre donde hay clang (CI). La línea base por banda de
velocidad no se ha probado todavía con datos reales que cambien de velocidad
(ver la última sección).

## Para qué sirve

Una regla de alarma de vibración se escribe tal como la diría un ingeniero
de mantenimiento:

```
alarm Rodamiento
    signals rms_h rms_v
    speed   rpm
    tick    10 s
    bands   500 700 900 1100
    alert   when any > 2 x baseline for 5 min
    danger  when any > 4 x baseline for 1 min
    clear   when all < 1.5 x baseline for 10 min
end
```

Lo que no hace falta escribir a mano:
- **Contadores de persistencia:** "5 min" se convierte en 30 capturas a partir
  del tick declarado.
- **Histéresis y enclavamiento.**
- **Elección de la línea base según la velocidad.**
- **Tratamiento de las capturas inválidas.**

Esto responde a dos resultados del análisis
([`vigil/experiment/analisis_fallos_v2.md`](../vigil/experiment/analisis_fallos_v2.md)):
- **Funciona mejor un umbral sobre el cambio físico** (múltiplos de la línea
  base) que uno sobre el σ de una referencia corta.
- **Una sola línea base no sirve si la máquina cambia de régimen.** Un
  rodamiento sano a 800 rpm vibra más que a 600 rpm.

## La forma más fácil: una tabla de reglas

No hace falta programar. Se rellena una hoja de cálculo, se guarda como CSV y
se le da a `vralc`, que reconoce la tabla por su contenido y no por la
extensión:

```
nombre;Rodamiento motor 3
tick;10 s
velocidad;rpm
bandas;500;700;900;1100

señal;alerta;durante;peligro;durante;despeje;durante
RMS horizontal;2;1 min;4;30 s;1,5;10 min
RMS vertical;2;1 min;4;30 s;1,5;10 min
RMS axial;2,5;2 min;;;1,5;10 min
```

```bash
vralc examples/reglas_rodamiento.csv --emit-lib     # .so + .h
vralc examples/reglas_rodamiento.csv --emit-alarm   # el bloque alarm que se genera
vralc examples/reglas_rodamiento.csv --emit-core    # el dominio del núcleo
vralc examples/reglas_rodamiento.csv --data examples/datos_sanos_rodamiento.csv --emit-lib
                                                    # y además la línea base calibrada
```

- **Ajustes:** filas `clave;valor` encima de las reglas.

  | Clave | Valor |
  |---|---|
  | `tick` | Obligatorio: cada cuánto llega una captura (`10 s`, `1 min`). |
  | `nombre` | Opcional, por defecto "Alarma". |
  | `velocidad` + `bandas` | Opcionales, siempre juntas: la columna de velocidad y los bordes de sus bandas. |

- **Reglas:** la fila que empieza por `señal` es la cabecera, y cada fila
  siguiente es un punto de medida.
  - **Columnas de nivel:** `alerta`, `peligro` (opcional) y `despeje`, con
    el factor sobre la línea base.
  - **Columnas de duración:** `durante` se aplica al nivel que tiene a su
    izquierda. También vale `alerta durante`, `retardo despeje`…
  - **Celdas vacías:** un nivel vacío no se usa en ese punto, y una duración
    vacía significa "inmediato".
  - **Unidades:** `s`, `min`, `h` o `capturas` (también `segundos`,
    `minutos`…).
- **Lo que acepta tal cual de Excel:**
  - el separador `;` y la coma decimal de la configuración española (también
    `,` y el tabulador);
  - el BOM del principio del archivo, y la codificación Windows-1252 en la
    que Excel en español guarda "CSV (delimitado por comas)". La API, en
    cambio, exige UTF-8: hay que elegir "CSV UTF-8" al guardar;
  - comentarios con `#`;
  - nombres de señal con espacios o tildes. Se convierten en identificadores
    (`RMS horizontal` pasa a `rms_horizontal`), y el bloque generado guarda
    el original en un comentario.
- **Errores:** dan la fila y el motivo, por ejemplo "fila 9: el despeje (3.0)
  no puede estar por encima de la alerta (2.0)".
- **Cada fila es un punto independiente** (ver "Reglas por punto" en la
  semántica), como un punto de medida en un sistema de monitorización: sus
  umbrales, sus tiempos y su enclavamiento son suyos. El veredicto es el
  peor de todos los puntos.

## Cómo se compila

- **Se traduce a un dominio del núcleo de VRAL.** El parser, el verificador,
  la generación de código y la comprobación de axiomas sobre el binario son
  los de siempre. Todo lo que el núcleo garantiza vale para el bloque.
- **La traducción es legible y se puede auditar:**

  ```bash
  vralc examples/alarm_rodamiento.vral --emit-core   # el dominio del núcleo generado
  vralc examples/alarm_rodamiento.vral --emit-lib    # .so + .h, como cualquier dominio
  vralc examples/alarm_rodamiento.vral --target thumbv7em-none-eabihf
  ```

- **El núcleo solo gana un intrínseco nuevo, `ind(condición)`**, que vale 1.0
  si la condición se cumple y 0.0 si no.
  - Se compila con `uitofp` del `i1`: es el mismo patrón que ya usaba
    `nb_vote`, sin select de floats ni saltos.
  - El verificador exige que su argumento sea una comparación, `true`/`false`
    o un intrínseco booleano.

## Sintaxis

| Línea | Significado |
|---|---|
| `alarm <Nombre>` | Primera línea. El nombre da el símbolo `<nombre>_transition`. |
| `signals a b ...` | Señales del payload, en este orden. Normalmente el RMS de cada canal. |
| `speed v` | Opcional. Variable de velocidad, al final del payload. Exige `bands`. |
| `tick <n> s\|min\|h` | Periodo entre capturas. Las duraciones se convierten con él. |
| `bands e0 e1 ... eK` | Opcional, con `speed`. K bandas `(e_k, e_k+1]`, con bordes crecientes. |
| `alert when any > f x baseline [for d]` | Alerta si alguna señal supera f veces su línea base durante d. |
| `danger when any > f x baseline [for d]` | Opcional. Peligro; f debe ser mayor que el de la alerta. |
| `clear when all < f x baseline [for d]` | Despeje si todas quedan por debajo de f veces durante d. f no puede superar al de la alerta. |
| `point s alert > f x baseline [for d], [danger > f x baseline [for d],] clear < f x baseline [for d]` | Reglas de la señal s, en vez de las comunes. Si un bloque usa `point`, cada señal necesita el suyo, y no se mezcla con `alert`/`danger`/`clear` comunes. Es lo que genera la tabla. |
| `end` | Última línea. |

- **Duraciones:** `s`, `min`, `h` o `ticks`.
  - Se convierten a capturas redondeando hacia arriba: 90 s con tick de 60 s
    son 2 capturas.
  - Sin `for`, la regla actúa en la primera captura.
- **Comentarios:** con `//`.
- **Errores:** el compilador da la línea y el motivo, por ejemplo "el despeje
  (3x) no puede estar por encima de la alerta (2x)".

## Semántica (captura a captura)

**Entradas y estado:**
- **Payload:** `x = (s_1 … s_m [, v])`.
- **Modelo:** `B[i][k] > 0`, la línea base de la señal i en la banda k.
- **Estado:** cinco floats que reserva quien llama, a 0.0 al empezar:
  - `ca`, `cd`: capturas seguidas por encima de la alerta y del peligro;
  - `cc`: capturas seguidas por debajo del despeje;
  - `aa`, `ad`: alerta y peligro enclavados.
- **Duraciones en capturas:** `N_a`, `N_d` y `N_c`.

**En cada captura:**

1. **Validez:** `ok` = todas las componentes de `x` son finitas.
2. **Banda:**
   - k es la banda con `e_k < v ≤ e_k+1`.
   - `en_rango` = existe esa k. Sin `speed`: k = 0 y `en_rango` = cierto.
   - Una velocidad NaN no está en rango.
3. **Seguir:** `go = ok ∧ en_rango`.
4. **Cociente:** si `go`, `r_i = s_i / B[i][k]` (división IEEE en float32) y
   `hi = max_i r_i`.
5. **Contadores (saturan en su N):**
   - `ca ← (go ∧ hi > f_a) ? min(ca + 1, N_a) : 0`
   - `cd ← (go ∧ hi > f_d) ? min(cd + 1, N_d) : 0`
   - `cc ← (go ∧ hi < f_c) ? min(cc + 1, N_c) : 0`
6. **Enclavamiento:**
   - `despeje = (cc ≥ N_c)`.
   - `aa ← 1` si `ca ≥ N_a`; si no, `0` si `despeje`; si no, sigue igual.
   - `ad` igual, con `cd` y `N_d` y el mismo despeje.
7. **Veredicto, en este orden de precedencia:**
   1. PELIGRO si `ad`;
   2. ALERTA si `aa`;
   3. INVALIDO si no `ok`;
   4. FUERA_DE_RANGO si no `en_rango`;
   5. NORMAL.

**Reglas por punto (`point`, tablas):** se aplican los pasos 1–6 a cada
señal i por separado, con sus factores y duraciones:
- La validez es la de su propia señal: `ok_i` = `s_i` finita. Una señal
  inválida no reinicia los contadores de las demás.
- El cociente es `r_i` en lugar de `hi`.
- Los contadores y los enclavamientos de cada punto son suyos:
  `ca_i`, `cd_i`, `cc_i`, `aa_i`, `ad_i`.
- El veredicto sigue la misma precedencia:
  1. PELIGRO si algún `ad_i`;
  2. ALERTA si algún `aa_i`;
  3. INVALIDO si alguna componente de `x` no es finita;
  4. FUERA_DE_RANGO;
  5. NORMAL.
- **Diferencia con las reglas comunes:** con reglas comunes, "alguna señal
  por encima" cuenta seguidas aunque se vayan turnando; por punto, la misma
  señal tiene que superar su umbral seguida.
- **Para saber qué punto alarma,** se leen sus campos `aa_<señal>` y
  `ad_<señal>` en el estado.

**Consecuencias que conviene saber:**
- **Los umbrales son estrictos:** exactamente 2× no supera "> 2 x".
- **Una captura inválida o fuera de rango rompe la persistencia,** porque
  pone los contadores a 0. **No apaga una alarma activa:** el enclavamiento
  solo se despeja con N_c capturas válidas, en rango y por debajo del despeje.
- **Una alarma activa no se oculta nunca:** si llega una captura inválida
  con la alerta enclavada, el veredicto sigue siendo ALERTA.
- **El peligro y la alerta se despejan juntos,** con la misma regla.

**Códigos de veredicto en el ABI:**
- NORMAL = 1, ALERTA = 2;
- con `danger`: PELIGRO = 3, INVALIDO = 4 y, con `speed`, FUERA_DE_RANGO = 5;
- sin `danger`, los siguientes se desplazan uno.

El `.h` generado los documenta en sus comentarios.

## ABI

```c
int8_t rodamiento_transition(float* payload,            // [rms_h, rms_v, rpm]
                             float base_rms_h_0, float base_rms_h_1, float base_rms_h_2,
                             float base_rms_v_0, float base_rms_v_1, float base_rms_v_2,
                             float* state);              // float[5], a 0.0 al empezar
```

Con reglas por punto, el estado tiene 3 campos por punto sin peligro y 5 por
punto con peligro, en el orden de las señales. El `.h` los lista.

## Calibración desde un CSV de la máquina sana

La línea base de cada señal y banda sale de los datos de la máquina
funcionando sana. Basta una orden:

```bash
vralc examples/reglas_rodamiento.csv --data examples/datos_sanos_rodamiento.csv --emit-lib -o rodamiento.so
```

**Datos de entrada:**
- **Columnas:** se buscan por nombre. Vale el original de la tabla
  (`RMS horizontal`) o el identificador (`rms_horizontal`), y además la
  columna de velocidad. Las demás, como una marca de tiempo, se ignoran.
- **Formato:** el mismo que la tabla (`;`, coma decimal, BOM, Windows-1252).
  Una celda vacía o que no es un número cuenta como captura inválida.

**Cálculo:**
- **`base_<señal>_<banda>`** es la media de esa señal en las capturas
  válidas de esa banda. No hace falta numpy.
- **Cada banda necesita al menos 30 capturas sanas.** Si falta alguna, no se
  compila nada y el error dice qué banda es: VRAL no inventa la línea base de
  un régimen que no ha visto.

**Lo que se escribe junto al binario:**
- **`rodamiento_baseline.h`:** las líneas base y una macro con todos los
  parámetros del modelo en el orden del ABI, así que en C basta con:

  ```c
  #include "rodamiento.h"
  #include "rodamiento_baseline.h"
  int8_t v = rodamiento_motor_3_transition(payload, RODAMIENTO_MOTOR_3_BASELINE_ARGS, state);
  ```

- **`rodamiento_baseline.json`:** los mismos valores, para Python u otros
  lenguajes.
- **`rodamiento_calibracion.txt`:** un informe con las capturas usadas y
  descartadas, las que quedan fuera de las bandas y la línea base de cada
  banda. Avisa cuando una banda tiene menos de 100 capturas.

**Lo que VRAL no puede comprobar:** que los datos sean realmente de la
máquina sana y que cubran todos sus regímenes de operación. El informe lo
recuerda.

Desde Python, `alarm.read_data_csv` y `alarm.calibrate_baselines` hacen lo
mismo.

## Garantías y cómo se comprueban

| Qué | Cómo | Dónde |
|---|---|---|
| A1–A4 sobre el binario | `verify_axioms.py` incluye `examples/alarm_rodamiento.vral` y `examples/reglas_rodamiento.csv` en los cinco targets | CI |
| Sin saltos en el IR de `@transition` (x86-64, Cortex-M4F, Cortex-M0+) | `test_alarm.py` | local y CI |
| La traducción hace lo que dice la semántica | `alarm.Reference` implementa la semántica de arriba sin pasar por la traducción. El `.so` compilado y la referencia procesan 20 000 capturas y deben dar el mismo veredicto y el mismo estado, bit a bit, en cada una. Las capturas cubren umbrales exactos, bordes de banda, NaN, inf y velocidad fuera de rango. Se hace con cuatro especificaciones: el ejemplo, reglas comunes sin velocidad, la tabla de ejemplo y reglas por punto sin velocidad | CI (necesita clang) |
| Literales | Se emiten como el float32 exacto que usa la referencia; LLVM rechazaría `1.1` | `test_alarm.py` |
| Errores con mensaje, línea o fila | 15 del bloque, 7 de `point` y 15 de la tabla | `test_alarm.py` |
| Backend C (`cgen.py`) | El `.c` generado, compilado con el compilador C del sistema y el mismo `.h`, da bit a bit lo mismo que la referencia en las cuatro especificaciones y 20 000 capturas | `test_alarm_targets.py`, CI |
| Backend C frente a LLVM | Un dominio con `max`, `min`, `abs`, `sqrt`, `ind` y entradas NaN/inf da el mismo veredicto y el mismo estado en los dos backends. La única excepción es el signo de un NaN que llega al estado (de `-inf × 0`), que IEEE 754 no fija y no cambia ningún veredicto. Las reglas de alarma nunca dejan NaN en el estado | `test_alarm_targets.py`, CI |
| Ejecución en Cortex-M | El `.o` de vralc, enlazado con un arnés en C, se ejecuta en QEMU en Cortex-M4F (`mps2-an386`, coma flotante por hardware) y Cortex-M3 (`mps2-an385`, por software). Reproduce bit a bit los veredictos y el estado de la referencia en 3000 capturas, con el ejemplo y con la tabla | `test_alarm_targets.py`, CI |

**Lo que no está cubierto todavía:**
- **Cortex-M0+ (`thumbv6m`) y RISC-V** solo se comprueban en el IR y en los
  axiomas, no en la ejecución.
- **El backend C no tiene comprobación de axiomas sobre el binario.**
  Depende del compilador C de quien lo use. No hay que compilarlo con
  `-ffast-math`, que eliminaría el tratamiento de NaN de `max` y `min`.

## Fiabilidad frente a Copilot

Copilot (NASA) es la referencia en fiabilidad de monitores generados:
- **Código:** genera C99 con memoria y tiempo constantes.
- **Prueba formal en cada compilación:** CopilotVerifier demuestra la
  equivalencia entre la especificación y el C generado, simulando
  simbólicamente el bitcode LLVM.
- **Uso real:** vigila vuelos de drones en NASA Langley.

| | Copilot | VRAL hoy | Qué falta en VRAL |
|---|---|---|---|
| Memoria y tiempo constantes | Sí | Sí (A1, A3) | — |
| Sin dependencias de libc | Sí | Sí, comprobado sobre el binario (A2) | — |
| Sin saltos dependientes de datos | No lo declara | Comprobado sobre el desensamblado | — |
| Semántica de referencia ejecutable | Intérprete | `alarm.Reference` (para el bloque `alarm`) | Una para todo el núcleo |
| Equivalencia especificación ↔ código | Prueba formal en cada compilación | Prueba diferencial bit a bit en CI | La prueba formal |
| Pruebas en vuelo o en planta | Sí | No | Despliegue piloto |

**Lo que más acerca a VRAL a Copilot es una prueba formal en cada
compilación,** y en VRAL es más fácil de lo que fue en Copilot:
- **El código es lineal.** Una transition de VRAL no tiene bucles ni saltos:
  es una sola secuencia de operaciones en coma flotante.
- **Comprobarla es una consulta a un solver SMT con aritmética IEEE exacta**
  (por ejemplo, Z3 con su teoría de coma flotante): ¿existen una entrada y un
  estado en los que la referencia y el IR generado den resultados distintos?
  Si no existen, la equivalencia está demostrada para todas las entradas,
  no solo para 20 000.
- **Esto no está hecho.** Es el siguiente paso propuesto.
- **Queda pendiente comprobar el IR después de optimizar**, o confiar en el
  backend de LLVM, como hace Copilot con su compilador de C.

## Lo que dicen los datos

- **Prueba preregistrada v3,** en el dataset de Paderborn con carga y
  velocidad variables
  ([`resultados_rtf_v3.md`](../vigil/experiment/resultados_rtf_v3.md)).
  - **La regla probada:** "2× durante 1 min, despeje < 1.5× durante 10 min",
    con tres bandas de velocidad.
  - **Resultado:** detectó 11 de 13 fallos, con falsas alarmas en 2 de 13
    ensayos. Cumple los dos criterios, pero con un margen de un ensayo: si se
    cuenta el ensayo con el archivo de velocidad defectuoso, falla el de
    falsas alarmas.
  - **Las falsas alarmas,** según un análisis posterior, parecen
    degradaciones tempranas.
- **Las bandas de velocidad no cambiaron nada en ese banco:** la vibración
  sana no varía lo bastante con la velocidad como para cruzar 2× la línea
  base. Siguen sin validar con datos reales; solo hay la prueba sintética de
  `test_alarm.py`.
- **En FEMTO y XJTU-SY** la misma regla dio 21 de 23 y 3 de 23, pero ahí se
  eligió después de ver los datos (sección 6 de
  [`analisis_fallos_v2.md`](../vigil/experiment/analisis_fallos_v2.md)).
