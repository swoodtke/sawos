/* The user database, `/etc/passwd` of the archive (`passwd` beside this file),
 * and a name it does not have, for which the library goes on to ask a name
 * service there is none of.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <pwd.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include "seam.h"

static void hold(const struct passwd *pw, const char *who, const char *name, unsigned uid, unsigned gid,
                 const char *gecos, const char *dir, const char *shell)
{
	CHECK(pw, "%s is not found: %s", who, strerror(errno));
	if (!pw)
		return;
	CHECK(!strcmp(pw->pw_name, name) && pw->pw_uid == uid && pw->pw_gid == gid, "%s is %s, %u, %u", who,
	      pw->pw_name, (unsigned)pw->pw_uid, (unsigned)pw->pw_gid);
	CHECK(!strcmp(pw->pw_gecos, gecos) && !strcmp(pw->pw_dir, dir) && !strcmp(pw->pw_shell, shell),
	      "%s is %s, %s, %s", who, pw->pw_gecos, pw->pw_dir, pw->pw_shell);
}

void passwd_lookup(void)
{
	static const char *names[] = { "root", "daemon", "user", "last" };
	struct passwd *pw, one, *found = 0;
	char big[256], small[8];
	int i, err;

	hold(getpwnam("root"), "root", "root", 0, 0, "root", "/", "/bin/sh");
	hold(getpwuid(getuid()), "this user", "root", 0, 0, "root", "/", "/bin/sh");
	hold(getpwnam("daemon"), "daemon", "daemon", 1, 1, "", "/", "/bin/false");
	hold(getpwuid(1000), "1000", "user", 1000, 100, "A User,,,", "/tmp/home", "/bin/sh");
	hold(getpwuid(65534), "65534", "last", 65534, 65534, "The last line", "/", "");

	err = getpwnam_r("user", &one, big, sizeof big, &found);
	CHECK(err == 0 && found == &one, "%d, %s", err, found ? "found" : "not found");
	if (found)
		hold(found, "getpwnam_r", "user", 1000, 100, "A User,,,", "/tmp/home", "/bin/sh");
	err = getpwuid_r(1000, &one, small, sizeof small, &found);
	CHECK(err == ERANGE && !found, "%d in eight bytes", err);

	/* The file from its top, twice. */
	for (i = 0; i < 8; i++) {
		if (i == 4)
			setpwent();
		pw = getpwent();
		CHECK(pw && !strcmp(pw->pw_name, names[i % 4]), "entry %d is %s", i, pw ? pw->pw_name : "none");
	}
	CHECK(!getpwent(), "an entry after the last");
	endpwent();
}

void passwd_missing(void)
{
	struct passwd one, *found = &one;
	char big[256];
	int before = open("/dev/null", O_RDONLY), after, i, err;

	close(before);
	for (i = 0; i < 3; i++) {
		struct passwd *pw;

		errno = 0;
		pw = getpwnam("nobody-here");
		CHECK(!pw && errno == 0, "%s: %s", pw ? pw->pw_name : "none", strerror(errno));
		errno = 0;
		pw = getpwuid(4242);
		CHECK(!pw && errno == 0, "%s: %s", pw ? pw->pw_name : "none", strerror(errno));
	}
	err = getpwnam_r("nobody-here", &one, big, sizeof big, &found);
	CHECK(err == 0 && !found, "%s", strerror(err));

	/* A name is not found by its beginning, and nothing stays open. */
	CHECK(!getpwnam("roo") && !getpwnam("rooty") && !getpwnam(""), "part of a name");
	after = open("/dev/null", O_RDONLY);
	CHECK(after == before, "the lowest free descriptor was %d and is %d", before, after);
	close(after);
}
