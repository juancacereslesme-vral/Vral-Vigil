// SPDX-License-Identifier: AGPL-3.0-only
// Benchmark VRAL vs C escrito a mano vs Rust, con un solo harness en C para
// todos (Linux). Lo compila y ejecuta run.sh; metodología en docs/BENCHMARK.md.
//   -DMODE_DLL : cada kernel desde su propia .so (dlopen), como usa la API
//   (sin macro): enlazados en el ejecutable; con -flto=thin (y rustc
//                -Clinker-plugin-lto) el enlazador puede inlinear todos
// Uso: ./bench_<modo> "<título>" "<nombre de la variante VRAL>"
#define _GNU_SOURCE
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#ifdef MODE_DLL
#include <dlfcn.h>
#endif

typedef int8_t (*transition_fn)(float*, float*, float*, float, float, float, float*);

#define N_WARMUP  200000
#define N_ITER    20000000
#define N_ROUNDS  11
#define N_SAMPLES 64

// Modelo CWRU calibrado (mismos valores que vigil/tests/bench_cwru_lto.c).
static float samples[N_SAMPLES][2];
static const float mean[2]    = { 0.072861f, 0.083779f };
static const float inv_cov[4] = { 141863.6022f, -34066.7030f, -34066.7030f, 93859.3678f };
static const float K = 0.710347f, H = 33.959328f, DECAY = 0.99f;
static volatile int sink;

static double now_ns(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec * 1e9 + (double)t.tv_nsec;
}

#ifdef MODE_DLL
static transition_fn f_vral, f_c, f_rust, f_rust_fma;
#define K_VRAL(...)     f_vral(__VA_ARGS__)
#define K_C(...)        f_c(__VA_ARGS__)
#define K_RUST(...)     f_rust(__VA_ARGS__)
#define K_RUST_FMA(...) f_rust_fma(__VA_ARGS__)
#else
int8_t motorhealthcwru_transition(float*, float*, float*, float, float, float, float*);
int8_t handwritten_transition(float*, float*, float*, float, float, float, float*);
int8_t rust_transition(float*, float*, float*, float, float, float, float*);
int8_t rust_fma_transition(float*, float*, float*, float, float, float, float*);
#define K_VRAL(...)     motorhealthcwru_transition(__VA_ARGS__)
#define K_C(...)        handwritten_transition(__VA_ARGS__)
#define K_RUST(...)     rust_transition(__VA_ARGS__)
#define K_RUST_FMA(...) rust_fma_transition(__VA_ARGS__)
#endif

// Un bucle por kernel (macro): en estático/LTO cada llamada es directa y el
// compilador decide si inlinea; en modo DLL siempre es por puntero.
// 'state' encadena un tick con el siguiente, como en uso real: el bucle queda
// limitado por la latencia de la recurrencia CUSUM, no por el throughput.
#define BENCH(NAME, CALL)                                                          \
static double NAME(void) {                                                         \
    float state = 0.0f; int8_t acc = 0;                                            \
    for (int i = 0; i < N_WARMUP; i++)                                             \
        acc += CALL(samples[i & 63], (float*)mean, (float*)inv_cov, K, H, DECAY, &state); \
    state = 0.0f;                                                                  \
    double t0 = now_ns();                                                          \
    for (int i = 0; i < N_ITER; i++) {                                             \
        acc += CALL(samples[i & 63], (float*)mean, (float*)inv_cov, K, H, DECAY, &state); \
        if (state > H) state = 0.0f;                                               \
    }                                                                              \
    double t1 = now_ns();                                                          \
    sink += acc;                                                                   \
    return (t1 - t0) / N_ITER;                                                     \
}
BENCH(bench_vral, K_VRAL)
BENCH(bench_c, K_C)
BENCH(bench_rust, K_RUST)
BENCH(bench_rust_fma, K_RUST_FMA)

static int cmp(const void* a, const void* b) {
    double x = *(const double*)a, y = *(const double*)b; return (x > y) - (x < y);
}

// Antes de medir: mismos veredictos y (con tolerancia relativa 1e-3, por la
// FMA) mismo estado que el C en 10^5 ticks con payloads variados.
#define CHECK(NAME, CALL) do {                                                     \
    float sx = 0, sc = 0;                                                          \
    for (int i = 0; i < 100000; i++) {                                             \
        float p[2] = { samples[i & 63][0] * (1.0f + (i % 97) * 0.01f), samples[i & 63][1] }; \
        int8_t a = CALL(p, (float*)mean, (float*)inv_cov, K, H, DECAY, &sx);       \
        int8_t b = K_C(p, (float*)mean, (float*)inv_cov, K, H, DECAY, &sc);        \
        float tol = 1e-3f * (sc > 1 ? sc : 1);                                     \
        if (a != b || sx - sc > tol || sc - sx > tol) {                            \
            fprintf(stderr, "%s difiere del C en el tick %d: %d/%g vs %d/%g\n",    \
                    NAME, i, a, sx, b, sc); return 2; }                            \
    } } while (0)

int main(int argc, char** argv) {
    const char* title = argc > 1 ? argv[1] : "";
    const char* vral_name = argc > 2 ? argv[2] : "VRAL";
    for (int i = 0; i < N_SAMPLES; i++) {
        float d = 0.0005f * (float)(i - N_SAMPLES / 2);
        samples[i][0] = 0.072861f + d;  samples[i][1] = 0.083779f - d * 0.7f;
    }
#ifdef MODE_DLL
    void *hv = dlopen("./libvral.so", RTLD_NOW), *hc = dlopen("./libhand.so", RTLD_NOW),
         *hr = dlopen("./librust.so", RTLD_NOW);
    if (!hv || !hc || !hr) { fprintf(stderr, "dlopen: %s\n", dlerror()); return 1; }
    f_vral     = (transition_fn)dlsym(hv, "motorhealthcwru_transition");
    f_c        = (transition_fn)dlsym(hc, "handwritten_transition");
    f_rust     = (transition_fn)dlsym(hr, "rust_transition");
    f_rust_fma = (transition_fn)dlsym(hr, "rust_fma_transition");
    if (!f_vral || !f_c || !f_rust || !f_rust_fma) { fprintf(stderr, "dlsym falló\n"); return 1; }
#endif
    CHECK(vral_name, K_VRAL); CHECK("Rust", K_RUST); CHECK("Rust+mul_add", K_RUST_FMA);

    double r[4][N_ROUNDS];
    for (int i = 0; i < N_ROUNDS; i++) {   // intercalado: la deriva afecta a todos por igual
        r[0][i] = bench_c(); r[1][i] = bench_vral(); r[2][i] = bench_rust(); r[3][i] = bench_rust_fma();
    }
    const char* names[4] = { "C", vral_name, "Rust", "Rust+mul_add" };
    for (int j = 0; j < 4; j++) qsort(r[j], N_ROUNDS, sizeof(double), cmp);
    const int m = N_ROUNDS / 2, lo = N_ROUNDS / 4, hi = N_ROUNDS - 1 - N_ROUNDS / 4;
    printf("== %s ==\n", title);
    for (int j = 0; j < 4; j++)
        printf("  %-14s %6.3f ns/tick  (IQR %6.3f-%6.3f)  /C = %.2fx\n",
               names[j], r[j][m], r[j][lo], r[j][hi], r[j][m] / r[0][m]);
    return 0;
}
