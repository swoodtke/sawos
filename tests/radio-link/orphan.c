// An allocated section no rule of `user.ld` names, kept past --gc-sections.
// `radio_link_mutant_orphan` links it into the radio; the linker makes it an
// output section of its own, which the sections check must refuse.

__attribute__((section(".sos_orphan"), used, retain))
const int radio_orphan = 5;
