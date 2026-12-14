/* A core glue file that calls a function musl defines. */

extern char *getenv(const char *name);

char *sosposix_home(void)
{
	return getenv("HOME");
}
