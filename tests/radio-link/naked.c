// A hand-assembled function with no `entry`: windowed in its `retw`, and
// nothing the call0 checks would see. `radio_link_mutant_not_entry` links it
// into the radio; the windowed check must refuse the object.

__attribute__((naked)) void radio_naked(void) {
    __asm__ volatile("nop\n    retw");
}
