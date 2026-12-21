/* The Linux front end's hand-off to musl's start-up.
 *
 * `__sos_crt_entry` is what the backend's `_start` calls, on the new stack,
 * with the argument block laid above `argv` (`sosposix.core.start`): `argv`
 * and `envp` are one run of pointers, each ending in a null, with zeroed room
 * after the end of `envp` (`sosposix_aux_bytes` says how long). This writes
 * the auxiliary vector there, which makes the block the Linux initial stack
 * `__libc_start_main` reads, and calls it.
 *
 * `sosposix_init` is the one constructor of the backend's, at priority 100:
 * below every constructor of the program's (101 and up), and the link script
 * sorts `.init_array` by priority, so it runs after musl has its thread
 * pointer and before any constructor of the program's.
 */

typedef unsigned long word;

#define AT_NULL    0
#define AT_PHDR    3
#define AT_PHENT   4
#define AT_PHNUM   5
#define AT_PAGESZ  6
#define AT_UID     11
#define AT_EUID    12
#define AT_GID     13
#define AT_EGID    14
#define AT_SECURE  23
#define AT_RANDOM  25

#define PT_TLS      7
#define PAGE_BYTES  4096
#define RANDOM_LEN  16

/* The entries below, and the random bytes after them, are what the room after
 * envp must hold. How long the room is, the core says (`sosposix_aux_bytes`),
 * so there is one copy of the number. */
#define AUX_ENTRIES 11
#define AUX_NEEDED  (AUX_ENTRIES * 2 * sizeof(word) + RANDOM_LEN)

/* An ELF64 program header. */
struct phdr {
	unsigned p_type, p_flags;
	word p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_align;
};

/* The thread-local image, from the link script. The sizes and the alignment
 * are absolute symbols: their addresses are the numbers. */
extern char __sos_tls_image[];
extern char __sos_tls_filesz[];
extern char __sos_tls_memsz[];
extern char __sos_tls_align[];

extern int main(int, char **, char **);
extern int __libc_start_main(int (*)(int, char **, char **), int, char **,
                             void (*)(void), void (*)(void), void (*)(void));
extern word sosposix_random(word at, word len);
extern word sosposix_aux_bytes(void);
extern void sosposix_init(void);
extern void sosposix_set_frame_writer(word at);
extern unsigned long long sosposix_frame_writer(word handler, word flags, unsigned long long blocked,
                                                const void *info);

/* The one program header table musl reads, which a static image has no ELF
 * header to find. */
static struct phdr tls_phdr;

void __sos_crt_entry(long argc, char **argv, char **envp)
{
	char **end = envp;
	word *aux;
	unsigned char *random;
	word n = 0;

	while (*end)
		end++;
	aux = (word *)(end + 1);
	if (sosposix_aux_bytes() < AUX_NEEDED)
		__builtin_trap();
	random = (unsigned char *)aux + sosposix_aux_bytes() - RANDOM_LEN;
	if (sosposix_random((word)random, RANDOM_LEN) != 0)
		__builtin_trap();

	sosposix_set_frame_writer((word)sosposix_frame_writer);

	tls_phdr.p_type = PT_TLS;
	tls_phdr.p_flags = 4;
	tls_phdr.p_vaddr = (word)__sos_tls_image;
	tls_phdr.p_paddr = (word)__sos_tls_image;
	tls_phdr.p_filesz = (word)__sos_tls_filesz;
	tls_phdr.p_memsz = (word)__sos_tls_memsz;
	tls_phdr.p_align = (word)__sos_tls_align;

#define ENTRY(key, value) (aux[n++] = (key), aux[n++] = (word)(value))
	ENTRY(AT_PHDR, &tls_phdr);
	ENTRY(AT_PHENT, sizeof tls_phdr);
	ENTRY(AT_PHNUM, 1);
	ENTRY(AT_PAGESZ, PAGE_BYTES);
	ENTRY(AT_UID, 0);
	ENTRY(AT_EUID, 0);
	ENTRY(AT_GID, 0);
	ENTRY(AT_EGID, 0);
	ENTRY(AT_SECURE, 0);
	ENTRY(AT_RANDOM, random);
	ENTRY(AT_NULL, 0);
#undef ENTRY

	__libc_start_main(main, (int)argc, argv, 0, 0, 0);
	__builtin_trap();
}

static void sosposix_init_call(void)
{
	sosposix_init();
}

/* The entry is placed by hand in `.init_array.00100`, where the compiler would
 * put a `constructor(100)`: that attribute is a warning under
 * `-Wprio-ctor-dtor`, which reserves the priorities below 101 for the
 * implementation, as this is. The linker script sorts the sections by their
 * number. */
__attribute__((section(".init_array.00100"), used))
static void (*sosposix_init_entry)(void) = sosposix_init_call;
