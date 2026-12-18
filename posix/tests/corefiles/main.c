/* The program's entry for musl's start-up: Saw cannot export `main`, so this
 * calls the Saw program's one export. */

extern int posix_corefiles_main(void);

int main(void)
{
	return posix_corefiles_main();
}
