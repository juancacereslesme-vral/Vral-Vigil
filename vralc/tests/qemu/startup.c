/* SPDX-License-Identifier: AGPL-3.0-only
 * Arranque mínimo para las pruebas en QEMU: mps2-an386 (Cortex-M4F) y
 * mps2-an385 (Cortex-M3, sin FPU). Tabla de vectores, .bss a cero, FPU
 * activada si la hay, y semihosting para imprimir y terminar. QEMU carga el
 * ELF en RAM, así que .data ya está en su sitio. */
#include <stdint.h>

extern uint32_t __bss_start__, __bss_end__, __stack_top__;
int main(void);

static inline int sh_call(int op, const void *arg) {
    register int r0 __asm__("r0") = op;
    register const void *r1 __asm__("r1") = arg;
    __asm__ volatile("bkpt 0xAB" : "+r"(r0) : "r"(r1) : "memory");
    return r0;
}
void sh_puts(const char *s) { sh_call(0x04, s); }          /* SYS_WRITE0 */
void sh_exit(int ok) {                                      /* SYS_EXIT   */
    sh_call(0x18, (const void *)(ok ? 0x20026u : 0x20024u));
    for (;;) {}
}

void Reset_Handler(void) {
    for (uint32_t *p = &__bss_start__; p < &__bss_end__; p++) *p = 0;
#if defined(__ARM_FP)
    *(volatile uint32_t *)0xE000ED88 |= (0xFu << 20);       /* CPACR: CP10/CP11 */
    __asm__ volatile("dsb\n isb");
#endif
    sh_exit(main() == 0);
}

void Default_Handler(void) { sh_puts("fallo: excepcion inesperada\n"); sh_exit(0); }

__attribute__((section(".vectors"), used))
const void *const vectors[16] = {
    &__stack_top__, (void *)Reset_Handler,
    (void *)Default_Handler, (void *)Default_Handler, (void *)Default_Handler,
    (void *)Default_Handler, (void *)Default_Handler, 0, 0, 0, 0,
    (void *)Default_Handler, (void *)Default_Handler, 0,
    (void *)Default_Handler, (void *)Default_Handler,
};
