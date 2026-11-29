#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Benchmark VRAL vs C escrito a mano vs Rust, todo con el mismo LLVM.
# Metodología y resultados: docs/BENCHMARK.md
#
#   CLANG=clang-23 LLD=ld.lld-23 vigil/tests/bench_xlang/run.sh
#
# Requisitos: Linux x86-64, python3, rustc y un clang + ld.lld cuya versión
# mayor de LLVM sea >= la de rustc (el LTO entre lenguajes lee el bitcode que
# emite rustc). Variables: CLANG, LLD, REPS (repeticiones, 3), CPU (núcleo
# para taskset, 1) y REQUIRE_INLINE=1 (fallar si LTO deja alguna llamada a un
# kernel). Todo se genera en build/ junto a este script.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../../.." && pwd)
CLANG=${CLANG:-clang}; LLD=${LLD:-ld.lld}; REPS=${REPS:-3}
B="$HERE/build"
rm -rf "$B"; mkdir -p "$B/bin"

PIN=""
if command -v taskset >/dev/null && [ "$(nproc)" -gt 1 ]; then PIN="taskset -c ${CPU:-1}"; fi

RUST_LLVM=$(rustc -vV | sed -n 's/^LLVM version: \([0-9]*\).*/\1/p')
CLANG_LLVM=$("$CLANG" --version | sed -n 's/.*clang version \([0-9]*\).*/\1/p' | head -1)
echo "rustc: $(rustc -vV | sed -n 's/^release: //p') (LLVM $RUST_LLVM)"
echo "clang: $("$CLANG" --version | head -1)"
echo "cpu:   $(grep -m1 'model name' /proc/cpuinfo | cut -d: -f2- | sed 's/^ *//')"
if [ "$CLANG_LLVM" -lt "$RUST_LLVM" ]; then
  echo "error: $CLANG usa LLVM $CLANG_LLVM y rustc LLVM $RUST_LLVM: el LTO no podría leer el bitcode de Rust" >&2
  exit 1
fi

HAND="$ROOT/vigil/tests/handwritten_cwru.c"
RUST="$HERE/rust_kernel.rs"
CF="-O3 -march=native -fno-math-errno"   # C justo: sin la rama de errno de sqrtf
VF="-O3 -march=native"                   # lo que pasa vralc, más el mismo -march
RF="-C opt-level=3 -C target-cpu=native -C panic=abort --edition 2021"
NATIVE=$(rustc $RF --crate-type=staticlib "$RUST" -o "$B/probe.a" --print native-static-libs 2>&1 \
         | sed -n 's/.*native-static-libs: //p')
LLD_PATH=$(command -v "$LLD")

# C escrito a mano y Rust: se compilan una vez para las dos variantes de VRAL.
"$CLANG" $CF -fPIC -shared "$HAND" -o "$B/libhand.so"
"$CLANG" $CF -c "$HAND" -o "$B/hand.o"
"$CLANG" $CF -flto=thin -c "$HAND" -o "$B/hand_lto.o"
rustc $RF --crate-type=cdylib "$RUST" -o "$B/librust.so"
rustc $RF --crate-type=staticlib "$RUST" -o "$B/librust_static.a"
rustc $RF -Clinker-plugin-lto --crate-type=staticlib "$RUST" -o "$B/librust_lto.a"

# vralc resuelve '--cpu native' invocando 'clang': que sea el mismo $CLANG.
ln -sf "$(command -v "$CLANG")" "$B/bin/clang"

label_of() { if [ "$1" = fp-contract ]; then echo "VRAL+contract"; else echo "VRAL"; fi; }

# VRAL: IEEE estricto (por defecto) y con --fp-contract (FMA, como hace clang
# con el C). --cpu native emite los mismos target-cpu/features que el C: sin
# ellos el inliner de LTO rechaza la transition ("conflicting target features").
for variant in default fp-contract; do
  D="$B/$variant"; mkdir -p "$D"
  cp "$ROOT/vigil/motor_health_cwru.vral" "$D/cwru.vral"
  extra=""; [ "$variant" = fp-contract ] && extra="--fp-contract"
  PATH="$B/bin:$PATH" python3 "$ROOT/vralc/src/compiler.py" "$D/cwru.vral" \
      --emit-lib --emit-ir --cpu native $extra > /dev/null
  "$CLANG" $VF -fPIC -shared "$D/cwru.ll" -o "$D/libvral.so"
  "$CLANG" $VF -c "$D/cwru.ll" -o "$D/vral.o"
  "$CLANG" $VF -flto=thin -c "$D/cwru.ll" -o "$D/vral_lto.o"
  ln -sf ../libhand.so "$D/libhand.so"; ln -sf ../librust.so "$D/librust.so"

  "$CLANG" $CF -DMODE_DLL "$HERE/harness.c" -ldl -o "$D/bench_dll"
  "$CLANG" $CF "$HERE/harness.c" "$B/hand.o" "$D/vral.o" "$B/librust_static.a" $NATIVE -o "$D/bench_static"
  "$CLANG" $CF -flto=thin -fuse-ld="$LLD_PATH" "$HERE/harness.c" "$B/hand_lto.o" "$D/vral_lto.o" \
      "$B/librust_lto.a" $NATIVE -o "$D/bench_lto" 2> >(grep -v "different target triples" >&2)

  left=$(objdump -d "$D/bench_lto" | grep -cE 'call.*<(handwritten|motorhealthcwru|rust|rust_fma)_transition>' || true)
  echo "[$(label_of "$variant")] llamadas a kernels tras LTO: $left (0 = los cuatro inlineados)"
  if [ "$left" != 0 ] && [ "${REQUIRE_INLINE:-0}" = 1 ]; then
    echo "error: LTO no inlineó todos los kernels (REQUIRE_INLINE=1)" >&2; exit 1
  fi
done

for i in $(seq "$REPS"); do
  for variant in default fp-contract; do
    label=$(label_of "$variant")
    for mode in dll static lto; do
      (cd "$B/$variant" && $PIN "./bench_$mode" "$mode, $label, corrida $i" "$label")
    done
  done
done
