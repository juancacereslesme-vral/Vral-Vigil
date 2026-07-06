// SPDX-License-Identifier: AGPL-3.0-only
//
// Benchmark: VRAL .so (dinámica, dlopen) vs VRAL .o estático+LTO vs C
// escrito a mano (mismo binario, mismos parámetros calibrados reales
// CWRU 2D). Responde el claim del paper (§ Comparison with hand-written C):
// "static linking with LTO ... recovers the hand-written baseline" —
// hasta este benchmark, esa frase no tenía ningún test que la respaldara.
//
// FIX METODOLÓGICO IMPORTANTE (no repetir este error): el payload debe
// VARIAR por iteración. La primera versión usaba un payload constante en
// las 10^6 iteraciones — con LTO real, el optimizador prueba que todo el
// cálculo es invariante de loop y lo saca completo, midiendo ~0.3 ns/tick
// (menos de un ciclo de reloj, sin sentido físico). Acá se usa una tabla
// determinista de 64 payloads (sin RNG, Mandato 3: reproducible bit a bit)
// para forzar que cada iteración recalcule de verdad.
//
// Build (requiere el .so y el .o LTO de VRAL ya generados, ver más abajo):
//
//   # 1) IR del dominio en formato librería (ABI con punteros planos)
//   python3 vralc/src/compiler.py vigil/motor_health_cwru.vral \
//       --emit-lib --emit-ir > /tmp/mh_cwru_lib.ll
//
//   # 2) .so dinámica (el mecanismo de despliegue actual, sin LTO)
//   clang -shared -fPIC -O3 /tmp/mh_cwru_lib.ll -o mh_cwru.so
//
//   # 3) .o de VRAL con LTO + referencia en C con LTO + este harness
//   clang -c -O3 -flto /tmp/mh_cwru_lib.ll -o mh_cwru_lto.o
//   clang -c -O3 -flto vigil/tests/handwritten_cwru.c -o handwritten_lto.o
//   clang -c -O3 -flto vigil/tests/bench_cwru_lto.c -o bench_cwru_lto.o
//
//   # 4) link final CON LTO (clave: -flto también en el paso de enlazado,
//   #    es lo que dispara la optimización inter-módulo real)
//   clang -O3 -flto bench_cwru_lto.o mh_cwru_lto.o handwritten_lto.o \
//       -o bench_cwru_lto -ldl -lm
//
//   ./bench_cwru_lto ./mh_cwru.so
//
// Resultados medidos (2026-07-06, notebook HP 14-dk1xxx, AMD Athlon Silver
// 3050U — 2 núcleos físicos, 4GB RAM; NO un servidor dedicado como el Xeon
// del paper — los números absolutos no son comparables, la RELACIÓN entre
// los tres sí). 4 corridas independientes:
//
//   VRAL .so (dlopen)     vs C a mano:  1.32x – 1.58x más lento
//   VRAL .o estático+LTO  vs C a mano:  0.65x – 1.00x  (empata o gana por ruido)
//
// Confirma el claim: LTO recupera el baseline de C escrito a mano. El
// cuello de botella medido es específicamente el límite de biblioteca
// dinámica (dlopen), no el código generado por vralc en sí.
#include <stdio.h>
#include <stdint.h>
#include <time.h>
#include <dlfcn.h>
#include <math.h>
#include <stdlib.h>

typedef int8_t (*transition_fn)(float*, float*, float*, float, float, float, float*);

extern int8_t motorhealthcwru_transition(float*, float*, float*, float, float, float, float*);
extern int8_t handwritten_transition(float*, float*, float*, float, float, float, float*);

#define N_WARMUP 100000
#define N_ITER   1000000
#define N_ROUNDS 7
#define N_SAMPLES 64

static inline long long now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

// tabla determinista de payloads (perturbación fija alrededor del punto
// calibrado, sin RNG -- Mandato 3: reproducible bit a bit)
static void build_samples(float samples[N_SAMPLES][2]) {
    float base0 = 0.072861f, base1 = 0.083779f;
    for (int i = 0; i < N_SAMPLES; i++) {
        float delta = 0.0005f * (float)(i - N_SAMPLES/2);
        samples[i][0] = base0 + delta;
        samples[i][1] = base1 - delta * 0.7f;
    }
}

static double bench_via_ptr(transition_fn fn, float samples[N_SAMPLES][2]) {
    float mean[2]     = { 0.072861f, 0.083779f };
    float inv_cov[4]  = { 141863.6022f, -34066.7030f, -34066.7030f, 93859.3678f };
    float k = 0.710347f, h = 33.959328f, decay = 0.99f, state = 0.0f;
    for (int i=0;i<N_WARMUP;i++) fn(samples[i % N_SAMPLES], mean, inv_cov, k, h, decay, &state);
    state = 0.0f;
    long long t0 = now_ns();
    for (int i=0;i<N_ITER;i++) {
        volatile int8_t v = fn(samples[i % N_SAMPLES], mean, inv_cov, k, h, decay, &state);
        (void)v;
        if (state > h) state = 0.0f;
    }
    long long t1 = now_ns();
    return (double)(t1-t0)/N_ITER;
}

static double bench_direct_lto(float samples[N_SAMPLES][2]) {
    float mean[2]     = { 0.072861f, 0.083779f };
    float inv_cov[4]  = { 141863.6022f, -34066.7030f, -34066.7030f, 93859.3678f };
    float k = 0.710347f, h = 33.959328f, decay = 0.99f, state = 0.0f;
    for (int i=0;i<N_WARMUP;i++) motorhealthcwru_transition(samples[i % N_SAMPLES], mean, inv_cov, k, h, decay, &state);
    state = 0.0f;
    long long t0 = now_ns();
    for (int i=0;i<N_ITER;i++) {
        volatile int8_t v = motorhealthcwru_transition(samples[i % N_SAMPLES], mean, inv_cov, k, h, decay, &state);
        (void)v;
        if (state > h) state = 0.0f;
    }
    long long t1 = now_ns();
    return (double)(t1-t0)/N_ITER;
}

static double bench_direct_handwritten(float samples[N_SAMPLES][2]) {
    float mean[2]     = { 0.072861f, 0.083779f };
    float inv_cov[4]  = { 141863.6022f, -34066.7030f, -34066.7030f, 93859.3678f };
    float k = 0.710347f, h = 33.959328f, decay = 0.99f, state = 0.0f;
    for (int i=0;i<N_WARMUP;i++) handwritten_transition(samples[i % N_SAMPLES], mean, inv_cov, k, h, decay, &state);
    state = 0.0f;
    long long t0 = now_ns();
    for (int i=0;i<N_ITER;i++) {
        volatile int8_t v = handwritten_transition(samples[i % N_SAMPLES], mean, inv_cov, k, h, decay, &state);
        (void)v;
        if (state > h) state = 0.0f;
    }
    long long t1 = now_ns();
    return (double)(t1-t0)/N_ITER;
}

static int cmp_double(const void* a, const void* b) {
    double da = *(const double*)a, db = *(const double*)b;
    return (da>db)-(da<db);
}
static double median(double* arr, int n) {
    qsort(arr, n, sizeof(double), cmp_double);
    return arr[n/2];
}

int main(int argc, char** argv) {
    const char* so_path = argc > 1 ? argv[1] : "./mh_cwru.so";

    void* handle = dlopen(so_path, RTLD_NOW);
    if (!handle) { fprintf(stderr, "dlopen: %s\n", dlerror()); return 1; }
    transition_fn so_fn = (transition_fn)dlsym(handle, "motorhealthcwru_transition");
    if (!so_fn) { fprintf(stderr, "dlsym: %s\n", dlerror()); return 1; }

    float samples[N_SAMPLES][2];
    build_samples(samples);

    double so_rounds[N_ROUNDS], lto_rounds[N_ROUNDS], hw_rounds[N_ROUNDS];
    for (int r=0;r<N_ROUNDS;r++) so_rounds[r]  = bench_via_ptr(so_fn, samples);
    for (int r=0;r<N_ROUNDS;r++) lto_rounds[r] = bench_direct_lto(samples);
    for (int r=0;r<N_ROUNDS;r++) hw_rounds[r]  = bench_direct_handwritten(samples);

    double so_ns  = median(so_rounds, N_ROUNDS);
    double lto_ns = median(lto_rounds, N_ROUNDS);
    double hw_ns  = median(hw_rounds, N_ROUNDS);

    printf("=== Benchmark LTO vs .so dinamica vs C a mano (2D CWRU, payload variable) ===\n");
    printf("N_ITER=%d, N_ROUNDS=%d, N_SAMPLES=%d, mediana reportada\n\n", N_ITER, N_ROUNDS, N_SAMPLES);
    printf("VRAL .so (dlopen, dinamica):        %.3f ns/tick  (%.1f M ticks/s)\n", so_ns, 1000.0/so_ns);
    printf("VRAL .o estatico + LTO:              %.3f ns/tick  (%.1f M ticks/s)\n", lto_ns, 1000.0/lto_ns);
    printf("C escrito a mano (misma LTO group):  %.3f ns/tick  (%.1f M ticks/s)\n", hw_ns, 1000.0/hw_ns);
    printf("\nOverhead .so vs C a mano:  %.3fx\n", so_ns/hw_ns);
    printf("Overhead LTO vs C a mano:  %.3fx\n", lto_ns/hw_ns);

    dlclose(handle);
    return 0;
}
