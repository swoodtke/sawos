// What a thread on core 1 meets in the radio adapter: its first call. The
// adapter's objects are kept apart by the section, which excludes only the
// threads of one core, so a thread of the radio on any other core stops the
// radio (`radio_core_check`).

#include <stdint.h>

#include "../../drivers/svc-radio-esp32s3/src/rtos.h"
#include "../../drivers/svc-radio-esp32s3/src/sys.h"

int32_t radio_on_this_core(void) {
    // The adapter learns of a thread the first time it calls in.
    radio_self();
    return 0;
}
