// An object that defines a name the ROM script `PROVIDE`s: its definition
// wins, so the symbol is no longer the ROM's. `radio_link_mutant_provide`
// links it into the radio; the PROVIDE check must refuse it, the package
// listing no override.

void ets_delay_us(unsigned us) { (void)us; }
