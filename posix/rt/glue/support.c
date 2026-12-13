/* The runtime's C support, for an image that links musl.
 *
 * `rt/common_c/support.c` is what every image's Saw runtime needs of C: the
 * arena's extent and the word atomics. It also defines `memcpy`, `memmove` and
 * `memset`, which the compiler calls and which win over the language's own at
 * the link; musl defines them too, and an image links both whole, so they
 * would be defined twice. A POSIX image takes the support file through here
 * with those three renamed away: musl's are the image's, and the renamed ones
 * are code nothing calls, which the link drops.
 */

#define memcpy sos_support_memcpy
#define memmove sos_support_memmove
#define memset sos_support_memset

#include "../../../rt/common_c/support.c"
