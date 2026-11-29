/* SPDX-License-Identifier: AGPL-3.0-only
 * MPS2 AN386 (Cortex-M4) en QEMU: código en SSRAM1 (0x0), datos y pila en
 * SSRAM2/3 (0x20000000). */
MEMORY {
    CODE (rx)  : ORIGIN = 0x00000000, LENGTH = 4M
    RAM  (rwx) : ORIGIN = 0x20000000, LENGTH = 4M
}
ENTRY(Reset_Handler)
SECTIONS {
    .text : {
        KEEP(*(.vectors))
        *(.text*) *(.rodata*)
        . = ALIGN(4);
    } > CODE
    .ARM.exidx : { *(.ARM.exidx*) } > CODE
    .data : { *(.data*) . = ALIGN(4); } > RAM
    .bss (NOLOAD) : {
        __bss_start__ = .;
        *(.bss*) *(COMMON)
        . = ALIGN(4);
        __bss_end__ = .;
    } > RAM
    __stack_top__ = ORIGIN(RAM) + LENGTH(RAM);
}
