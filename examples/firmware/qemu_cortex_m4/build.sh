#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Compila y ejecuta la demo Cortex-M4F en QEMU con datos de NASA IMS.
#
#   IMS_OUT=/ruta/a/out IMS_RAW2=/ruta/a/2nd_test ./build.sh
#
# IMS_OUT: carpeta de ims_validation.py (ims_features_2.npz y vral_2d.so).
# Requisitos: python3 (numpy, scipy, pandas), clang, arm-none-eabi-gcc
# (con newlib) y qemu-system-arm. Todo se genera en build/.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../../.." && pwd)
B="$HERE/build"; mkdir -p "$B"
PY=${PYTHON:-python3}

"$PY" "$HERE/gen_data.py" --features "$IMS_OUT/ims_features_2.npz" --raw "$IMS_RAW2" \
      --kernel "$IMS_OUT/vral_2d.so" -o "$B/data.h"

# Kernel: el mismo .vral, compilado por vralc para Cortex-M4F (.o + .h)
cp "$ROOT/vigil/motor_health_cwru.vral" "$B/motor_health_cwru.vral"
"$PY" "$ROOT/vralc/src/compiler.py" "$B/motor_health_cwru.vral" --target thumbv7em-none-eabihf \
      -o "$B/motor_health_cwru.o" > /dev/null

CFLAGS="-mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard -O2 -ffunction-sections"
arm-none-eabi-gcc $CFLAGS -I"$B" -c "$HERE/main.c" -o "$B/main.o"
arm-none-eabi-gcc $CFLAGS -c "$HERE/startup.c" -o "$B/startup.o"
arm-none-eabi-gcc $CFLAGS -nostartfiles -T "$HERE/link.ld" --specs=nano.specs --specs=nosys.specs \
      "$B/startup.o" "$B/main.o" "$B/motor_health_cwru.o" -lm -Wl,--gc-sections -o "$B/demo.elf"

echo "== Tamaños =="
arm-none-eabi-size "$B/motor_health_cwru.o" | sed 's/^/  kernel VRAL: /'
echo "  instrucciones de motorhealthcwru_transition (camino único, sin saltos):" \
     "$(arm-none-eabi-objdump -d "$B/motor_health_cwru.o" | awk '/<motorhealthcwru_transition>:/{p=1;next} p&&/^$/{exit} p&&/^ +[0-9a-f]+:/{n++} END{print n}')"
arm-none-eabi-objdump -d "$B/motor_health_cwru.o" | awk '/<motorhealthcwru_transition>:/{p=1;next} p&&/^$/{exit} p' \
      | grep -oE '\b(b(eq|ne|lt|gt|le|ge|lo|hi|ls|hs|mi|pl|vs|vc)(\.w)?|cbn?z)\b' | sort | uniq -c \
      | sed 's/^/  salto condicional: /' || echo "  saltos condicionales en la transición: 0"

echo "== QEMU mps2-an386 (Cortex-M4F) =="
# QEMU escribe la salida de semihosting por stderr
timeout 120 qemu-system-arm -M mps2-an386 -nographic -semihosting-config enable=on,target=native \
      -kernel "$B/demo.elf" 2>&1 | tee "$B/run.log"
grep -q "RESULTADO: OK" "$B/run.log"
