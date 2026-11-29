# Demo Cortex-M4F (QEMU) con datos reales de NASA IMS

De extremo a extremo en un microcontrolador emulado (QEMU `mps2-an386`,
Cortex-M4 con FPU), con el ensayo 2, rodamiento 1 de NASA IMS, que falla
por pista exterior:

1. **Variables en el MCU.** RMS y log(curtosis) de dos capturas crudas de
   20 480 muestras, calculados en float32 (`main.c`) y comparados con los
   del host.
2. **Detector.** El kernel de VRAL (`vigil/motor_health_cwru.vral`,
   compilado por `vralc --target thumbv7em-none-eabihf`) recorre las 840
   capturas posteriores a la calibración. Cada veredicto debe ser idéntico al
   de la `.so` de Linux con los mismos datos.

## Resultado (29-11-2026)

```
captura inicial: RMS=0.07418 log(curtosis)=1.2889  (host: 0.07418, 1.2889)
captura final:   RMS=0.00153 log(curtosis)=0.3297  (host: 0.00153, 0.3295)
ticks: 840  veredictos distintos de la .so de Linux: 0  alarmas: 347
primera alarma: captura 405 (h 91.5 desde el inicio del ensayo)
RESULTADO: OK
```

- **Kernel de VRAL** (`motor_health_cwru.o`): 192 bytes de código, sin datos
  y sin `.bss`. No necesita libc, libm ni heap.
- **`motorhealthcwru_transition`**: 41 instrucciones en un único camino, sin
  saltos condicionales; usa ejecución predicada (`it`/`movgt`). Son 10
  `vldr`, 7 `vmul`, 4 `vadd`, 3 `vsub`, 3 `vcmp`/`vmrs` y 1 `vsqrt`. Según
  la tabla de tiempos del Cortex-M4 son unos 60–70 ciclos por tick, unos
  0.4 µs a 168 MHz. Es una **estimación**, no una medición: QEMU no es
  preciso en ciclos.
- **Veredictos:** idénticos bit a bit entre x86-64 y Cortex-M4F, con la
  aritmética IEEE estricta (sin `--fp-contract`).
- **El binario de la demo** (~177 KB) lo ocupan casi entero las dos capturas
  crudas embebidas. No es la huella de una aplicación real.

## Cómo ejecutarlo

Necesita los datos de IMS ya procesados por la validación:

```sh
python3 vigil/experiment/ims_validation.py --data /ruta/IMS --out-dir /ruta/out
IMS_OUT=/ruta/out IMS_RAW2=/ruta/IMS/2nd_test examples/firmware/qemu_cortex_m4/build.sh
```

Requisitos: Linux, `python3` con numpy, scipy y pandas, `clang`,
`arm-none-eabi-gcc` con newlib y `qemu-system-arm`. `data.h` se genera en
`build/` y no se versiona, porque contiene datos de IMS.

## Lo que esta demo no es

- **No es una medición en hardware real.** Ciclos, consumo y jitter hay que
  medirlos en una placa (por ejemplo una STM32F4, con el contador DWT).
- **No adquiere datos de un sensor.** Las capturas vienen embebidas.
