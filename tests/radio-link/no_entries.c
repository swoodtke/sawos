// An entries unit that calls nothing, so every library member is dead and the
// link passes with no library in it. `radio_link_mutant_floor` links it in
// place of `entries.c`; the floor must refuse the ELF.

void radio_link_entries(void) {}

void radio_link_keep(void) {}
