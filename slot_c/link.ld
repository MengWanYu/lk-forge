/*
 * slot_c/link.ld -- Position-independent flat binary linker script for SLTX slot modules.
 *
 * Guarantees `slot_entry` sits at offset 0x0000 and keeps all rodata/code contiguous
 * with zero writable .data/.bss inside the RO+X arena (all mutable state lives in
 * the caller-provided scratch region at base + scratch_offset).
 */
ENTRY(slot_entry)

SECTIONS
{
    . = 0x00000000;
    .text : {
        *(.text.entry)
        *(.text .text.*)
        *(.rodata .rodata.*)
    }
    .data.rel.ro : { *(.data.rel.ro*) }
    .data : { *(.data .data.*) }
    .bss : { *(.bss .bss.* COMMON) }
    ASSERT(SIZEOF(.data.rel.ro) == 0, "SLTX flat PIC forbids .data.rel.ro pointers")
    ASSERT(SIZEOF(.data) == 0, "SLTX flat PIC forbids writable .data")
    ASSERT(SIZEOF(.bss) == 0, "SLTX flat PIC forbids writable .bss")

    /DISCARD/ : {
        *(.comment)
        *(.note*)
        *(.eh_frame*)
        *(.ARM.exidx*)
        *(.ARM.attributes*)
    }
}
