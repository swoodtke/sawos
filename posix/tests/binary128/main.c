/* The binary128 helpers, each called with the answers worked out for it
 * (`vectors.inc`, written by `tools/binary128_vectors.py`) in each of the four
 * rounding modes, and held to the result and to the exception flags FPSR
 * holds afterwards.
 *
 * A row names an operation, its operands, and for each rounding mode (FPCR's
 * RMode: nearest even, up, down, toward zero) the result and the flags. The
 * program sets the mode, clears FPSR, calls the helper through a pointer (so
 * that the compiler cannot fold the call), reads FPSR at once and compares.
 * Each group of rows prints `SOS binary128: GROUP: ok`, or each mismatch it
 * found (the first few) and `GROUP: failed`. The exit code is 55 when every
 * group held, as the musl smoke's is, and another otherwise.
 *
 * The program also holds the helpers to the rest of the floating-point
 * environment: FPCR is read and never written by them, and each flag they
 * raise is added to FPSR, never taken away.
 */

#include <stddef.h>
#include <stdint.h>

#include "sos.h"

#define PASS_CODE 55

typedef long double quad;
typedef unsigned __int128 u128;

#define FLAG_MASK 0x1f
#define RMODE_SHIFT 22

/* The operations of the vectors. */
enum {
	OP_ADD, OP_SUB, OP_MUL, OP_DIV,
	OP_TRUNC_SF, OP_TRUNC_DF, OP_EXT_SF, OP_EXT_DF,
	OP_FIX_SI, OP_FIX_DI, OP_FIXU_SI,
	OP_FLOAT_SI, OP_FLOAT_DI, OP_FLOATU_SI,
	OP_CMP, OP_MULSC3, OP_MULDC3, OP_MULTC3,
	OPS
};

static const char *const group_names[OPS] = {
	"add", "sub", "mul", "div",
	"trunc_sf", "trunc_df", "ext_sf", "ext_df",
	"fix_si", "fix_di", "fixu_si",
	"float_si", "float_di", "floatu_si",
	"cmp", "mulsc3", "muldc3", "multc3",
};

/* A row of the vectors, as `tools/binary128_vectors.py` encodes it: the
 * operation's number, whether each mode has its own result, the operands, the
 * results (a complex product's two parts) and the flags, little-endian, at
 * the widths below. */
struct row {
	int op;
	u128 arg[4];
	u128 res[4][2];
	unsigned char flags[4];
};

static const struct {
	unsigned char args, arg_width, res_width, parts;
} specs[OPS] = {
	[OP_ADD] = { 2, 16, 16, 1 }, [OP_SUB] = { 2, 16, 16, 1 },
	[OP_MUL] = { 2, 16, 16, 1 }, [OP_DIV] = { 2, 16, 16, 1 },
	[OP_TRUNC_SF] = { 1, 16, 4, 1 }, [OP_TRUNC_DF] = { 1, 16, 8, 1 },
	[OP_EXT_SF] = { 1, 4, 16, 1 }, [OP_EXT_DF] = { 1, 8, 16, 1 },
	[OP_FIX_SI] = { 1, 16, 4, 1 }, [OP_FIX_DI] = { 1, 16, 8, 1 },
	[OP_FIXU_SI] = { 1, 16, 4, 1 },
	[OP_FLOAT_SI] = { 1, 4, 16, 1 }, [OP_FLOAT_DI] = { 1, 8, 16, 1 },
	[OP_FLOATU_SI] = { 1, 4, 16, 1 },
	[OP_CMP] = { 2, 16, 1, 1 },
	[OP_MULSC3] = { 4, 4, 4, 2 }, [OP_MULDC3] = { 4, 8, 8, 2 },
	[OP_MULTC3] = { 4, 16, 16, 2 },
};

#include "vectors.inc"

/* The byte stream of the vectors: base64, read a byte at a time. */
static size_t stream_at;
static unsigned stream_bits, stream_have;

static int b64_value(char c)
{
	if (c >= 'A' && c <= 'Z')
		return c - 'A';
	if (c >= 'a' && c <= 'z')
		return c - 'a' + 26;
	if (c >= '0' && c <= '9')
		return c - '0' + 52;
	return c == '+' ? 62 : 63;
}

static unsigned next_byte(void)
{
	while (stream_have < 8) {
		char c = vectors_b64[stream_at++];
		if (c == '=')
			c = 'A';
		stream_bits = stream_bits << 6 | (unsigned)b64_value(c);
		stream_have += 6;
	}
	stream_have -= 8;
	return (stream_bits >> stream_have) & 0xff;
}

static u128 next_value(int width)
{
	/* In two halves: a shift of a 128-bit value by a variable count is a
	 * call to a helper this program is not written against. */
	uint64_t lo = 0, hi = 0;
	for (int i = 0; i < width; i++) {
		uint64_t byte = next_byte();
		if (i < 8)
			lo |= byte << (8 * i);
		else
			hi |= byte << (8 * (i - 8));
	}
	return (u128)hi << 64 | lo;
}

static void next_row(struct row *r)
{
	r->op = (int)next_byte();
	int same = (int)next_byte();
	for (int i = 0; i < specs[r->op].args; i++)
		r->arg[i] = next_value(specs[r->op].arg_width);
	for (int m = 0; m < (same ? 1 : 4); m++)
		for (int p = 0; p < specs[r->op].parts; p++)
			r->res[m][p] = next_value(specs[r->op].res_width);
	for (int m = 1; same && m < 4; m++)
		for (int p = 0; p < 2; p++)
			r->res[m][p] = r->res[0][p];
	for (int m = 0; m < 4; m++)
		r->flags[m] = (unsigned char)next_byte();
}

/* The helpers. */
quad __addtf3(quad, quad);
quad __subtf3(quad, quad);
quad __multf3(quad, quad);
quad __divtf3(quad, quad);
int __eqtf2(quad, quad);
int __netf2(quad, quad);
int __getf2(quad, quad);
int __gttf2(quad, quad);
int __letf2(quad, quad);
int __lttf2(quad, quad);
int __unordtf2(quad, quad);
quad __extendsftf2(float);
quad __extenddftf2(double);
float __trunctfsf2(quad);
double __trunctfdf2(quad);
int __fixtfsi(quad);
long long __fixtfdi(quad);
unsigned __fixunstfsi(quad);
quad __floatsitf(int);
quad __floatditf(long long);
quad __floatunsitf(unsigned);
_Complex float __mulsc3(float, float, float, float);
_Complex double __muldc3(double, double, double, double);
_Complex long double __multc3(quad, quad, quad, quad);

/* The functions of the environment. */
int __fe_getround(void);
int __fe_raise_inexact(void);
int __fe_raise(int);

/* Each helper through a volatile pointer: the call is made. */
#define CALL(type, name) ((type)(*(volatile void *const *)&name##_p))
#define POINTER(name) static void *const volatile name##_p = (void *)name

POINTER(__addtf3); POINTER(__subtf3); POINTER(__multf3); POINTER(__divtf3);
POINTER(__eqtf2); POINTER(__netf2); POINTER(__getf2); POINTER(__gttf2);
POINTER(__letf2); POINTER(__lttf2); POINTER(__unordtf2);
POINTER(__extendsftf2); POINTER(__extenddftf2);
POINTER(__trunctfsf2); POINTER(__trunctfdf2);
POINTER(__fixtfsi); POINTER(__fixtfdi); POINTER(__fixunstfsi);
POINTER(__floatsitf); POINTER(__floatditf); POINTER(__floatunsitf);
POINTER(__mulsc3); POINTER(__muldc3); POINTER(__multc3);

static inline uint64_t fpcr_get(void)
{
	uint64_t v;
	__asm__ volatile("mrs %0, fpcr" : "=r"(v));
	return v;
}

static inline void fpcr_set(uint64_t v)
{
	__asm__ volatile("msr fpcr, %0" : : "r"(v));
}

static inline uint64_t fpsr_get(void)
{
	uint64_t v;
	__asm__ volatile("mrs %0, fpsr" : "=r"(v));
	return v;
}

static inline void fpsr_set(uint64_t v)
{
	__asm__ volatile("msr fpsr, %0" : : "r"(v));
}

/* Hex, as the vectors write it. */
static u128 parse(const char *s)
{
	u128 v = 0;
	for (; *s; s++) {
		unsigned d = (unsigned char)*s;
		d = d <= '9' ? d - '0' : d - 'a' + 10;
		v = v << 4 | d;
	}
	return v;
}

static void put_hex(u128 v)
{
	char buf[33];
	int i = 32;
	buf[i] = 0;
	do {
		buf[--i] = "0123456789abcdef"[(unsigned)(v & 15)];
		v >>= 4;
	} while (v);
	sos_puts(buf + i);
}

static void put_dec(unsigned v)
{
	char buf[12];
	int i = 11;
	buf[i] = 0;
	do {
		buf[--i] = '0' + v % 10;
		v /= 10;
	} while (v);
	sos_puts(buf + i);
}

static quad as_quad(u128 v)
{
	union { u128 i; quad f; } u = { .i = v };
	return u.f;
}

static u128 of_quad(quad f)
{
	union { quad f; u128 i; } u = { .f = f };
	return u.i;
}

static float as_float(u128 v)
{
	union { uint32_t i; float f; } u = { .i = (uint32_t)v };
	return u.f;
}

static u128 of_float(float f)
{
	union { float f; uint32_t i; } u = { .f = f };
	return u.i;
}

static double as_double(u128 v)
{
	union { uint64_t i; double f; } u = { .i = (uint64_t)v };
	return u.f;
}

static u128 of_double(double f)
{
	union { double f; uint64_t i; } u = { .f = f };
	return u.i;
}

/* One row in one mode: what the helper answered. `second` is the second part
 * of a complex product. */
struct got {
	u128 result;
	u128 second;
	unsigned flags;
};

static struct got run(const struct row *r, int mode)
{
	u128 a = r->arg[0], b = r->arg[1];
	struct got g = { 0, 0, 0 };
	uint64_t fpcr = (fpcr_get() & ~(3ull << RMODE_SHIFT)) |
	                (uint64_t)mode << RMODE_SHIFT;
	fpcr_set(fpcr);

	/* The operands are made before FPSR is cleared and the answer is
	 * taken apart after it is read: only the helper runs between. */
	switch (r->op) {
	case OP_ADD: case OP_SUB: case OP_MUL: case OP_DIV: {
		quad x = as_quad(a), y = as_quad(b), z;
		quad (*f)(quad, quad) =
		    r->op == OP_ADD ? CALL(quad (*)(quad, quad), __addtf3)
		    : r->op == OP_SUB ? CALL(quad (*)(quad, quad), __subtf3)
		    : r->op == OP_MUL ? CALL(quad (*)(quad, quad), __multf3)
		    : CALL(quad (*)(quad, quad), __divtf3);
		fpsr_set(0);
		z = f(x, y);
		g.flags = fpsr_get();
		g.result = of_quad(z);
		break;
	}
	case OP_TRUNC_SF: {
		quad x = as_quad(a);
		float z;
		fpsr_set(0);
		z = CALL(float (*)(quad), __trunctfsf2)(x);
		g.flags = fpsr_get();
		g.result = of_float(z);
		break;
	}
	case OP_TRUNC_DF: {
		quad x = as_quad(a);
		double z;
		fpsr_set(0);
		z = CALL(double (*)(quad), __trunctfdf2)(x);
		g.flags = fpsr_get();
		g.result = of_double(z);
		break;
	}
	case OP_EXT_SF: {
		float x = as_float(a);
		quad z;
		fpsr_set(0);
		z = CALL(quad (*)(float), __extendsftf2)(x);
		g.flags = fpsr_get();
		g.result = of_quad(z);
		break;
	}
	case OP_EXT_DF: {
		double x = as_double(a);
		quad z;
		fpsr_set(0);
		z = CALL(quad (*)(double), __extenddftf2)(x);
		g.flags = fpsr_get();
		g.result = of_quad(z);
		break;
	}
	case OP_FIX_SI: {
		quad x = as_quad(a);
		int z;
		fpsr_set(0);
		z = CALL(int (*)(quad), __fixtfsi)(x);
		g.flags = fpsr_get();
		g.result = (uint32_t)z;
		break;
	}
	case OP_FIX_DI: {
		quad x = as_quad(a);
		long long z;
		fpsr_set(0);
		z = CALL(long long (*)(quad), __fixtfdi)(x);
		g.flags = fpsr_get();
		g.result = (uint64_t)z;
		break;
	}
	case OP_FIXU_SI: {
		quad x = as_quad(a);
		unsigned z;
		fpsr_set(0);
		z = CALL(unsigned (*)(quad), __fixunstfsi)(x);
		g.flags = fpsr_get();
		g.result = z;
		break;
	}
	case OP_FLOAT_SI: {
		quad z;
		fpsr_set(0);
		z = CALL(quad (*)(int), __floatsitf)((int)(uint32_t)a);
		g.flags = fpsr_get();
		g.result = of_quad(z);
		break;
	}
	case OP_FLOAT_DI: {
		quad z;
		fpsr_set(0);
		z = CALL(quad (*)(long long), __floatditf)((long long)(uint64_t)a);
		g.flags = fpsr_get();
		g.result = of_quad(z);
		break;
	}
	case OP_FLOATU_SI: {
		quad z;
		fpsr_set(0);
		z = CALL(quad (*)(unsigned), __floatunsitf)((unsigned)a);
		g.flags = fpsr_get();
		g.result = of_quad(z);
		break;
	}
	case OP_MULSC3: {
		float p = as_float(a), q = as_float(b);
		float s = as_float(r->arg[2]), t = as_float(r->arg[3]);
		_Complex float z;
		fpsr_set(0);
		z = CALL(_Complex float (*)(float, float, float, float),
		         __mulsc3)(p, q, s, t);
		g.flags = fpsr_get();
		g.result = of_float(__real__ z);
		g.second = of_float(__imag__ z);
		break;
	}
	case OP_MULDC3: {
		double p = as_double(a), q = as_double(b);
		double s = as_double(r->arg[2]), t = as_double(r->arg[3]);
		_Complex double z;
		fpsr_set(0);
		z = CALL(_Complex double (*)(double, double, double, double),
		         __muldc3)(p, q, s, t);
		g.flags = fpsr_get();
		g.result = of_double(__real__ z);
		g.second = of_double(__imag__ z);
		break;
	}
	case OP_MULTC3: {
		quad p = as_quad(a), q = as_quad(b);
		quad s = as_quad(r->arg[2]), t = as_quad(r->arg[3]);
		_Complex long double z;
		fpsr_set(0);
		z = CALL(_Complex long double (*)(quad, quad, quad, quad),
		         __multc3)(p, q, s, t);
		g.flags = fpsr_get();
		g.result = of_quad(__real__ z);
		g.second = of_quad(__imag__ z);
		break;
	}
	}
	g.flags &= FLAG_MASK;
	fpcr_set(fpcr & ~(3ull << RMODE_SHIFT));
	return g;
}

/* The seven comparisons against a row's relation (0 less, 1 equal, 2
 * greater, 3 unordered): each answers by its own sign convention, and the
 * ordered four raise Invalid on any NaN, the others on a signaling one.
 * Returns the number of mismatches; reports them. */
static int check_compare(const struct row *r, int mode)
{
	u128 a = r->arg[0], b = r->arg[1];
	int rel = (int)r->res[mode][0];
	int bad = 0;
	static const char *const names[7] = { "__eqtf2", "__netf2", "__lttf2",
	                                      "__letf2", "__gttf2", "__getf2",
	                                      "__unordtf2" };
	uint64_t fpcr = (fpcr_get() & ~(3ull << RMODE_SHIFT)) |
	                (uint64_t)mode << RMODE_SHIFT;
	fpcr_set(fpcr);
	for (int k = 0; k < 7; k++) {
		int (*f)(quad, quad) =
		    k == 0 ? CALL(int (*)(quad, quad), __eqtf2)
		    : k == 1 ? CALL(int (*)(quad, quad), __netf2)
		    : k == 2 ? CALL(int (*)(quad, quad), __lttf2)
		    : k == 3 ? CALL(int (*)(quad, quad), __letf2)
		    : k == 4 ? CALL(int (*)(quad, quad), __gttf2)
		    : k == 5 ? CALL(int (*)(quad, quad), __getf2)
		    : CALL(int (*)(quad, quad), __unordtf2);
		quad x = as_quad(a), y = as_quad(b);
		int v;
		unsigned flags;
		fpsr_set(0);
		v = f(x, y);
		flags = (unsigned)fpsr_get() & FLAG_MASK;
		/* The sign contract of each name, where an unordered pair is
		 * the one the name leaves it at. */
		int want;
		switch (k) {
		case 0: want = v == 0 ? rel == 1 : rel != 1; break;
		case 1: want = v != 0 ? rel != 1 : rel == 1; break;
		case 2: want = v < 0 ? rel == 0 : rel != 0; break;
		case 3: want = v <= 0 ? (rel == 0 || rel == 1)
		                      : (rel == 2 || rel == 3); break;
		case 4: want = v > 0 ? rel == 2 : rel != 2; break;
		case 5: want = v >= 0 ? (rel == 2 || rel == 1)
		                      : (rel == 0 || rel == 3); break;
		default: want = v != 0 ? rel == 3 : rel != 3; break;
		}
		/* __getf2 and __gttf2 answer -1 for an unordered pair, and
		 * __letf2, __lttf2 and the others 1: the contract above is
		 * the only part of that the callers may rely on. */
		unsigned expect = r->flags[k == 0 || k == 1 || k == 6 ? 1 : 0];
		if (!want || flags != expect) {
			if (bad < 3) {
				sos_puts("SOS binary128: FAIL ");
				sos_puts(names[k]);
				sos_puts(" a=");
				put_hex(a);
				sos_puts(" b=");
				put_hex(b);
				sos_puts(" answered ");
				put_dec((unsigned)v);
				sos_puts(" flags ");
				put_dec(flags);
				sos_puts(" want relation ");
				put_dec((unsigned)rel);
				sos_puts(" flags ");
				put_dec(expect);
				sos_puts("\n");
			}
			bad++;
		}
	}
	fpcr_set(fpcr & ~(3ull << RMODE_SHIFT));
	return bad;
}

static int failed;
static unsigned group_rows[OPS];
static unsigned group_bad[OPS];

static void report_row(const struct row *r, int mode, const struct got *g)
{
	sos_puts("SOS binary128: FAIL ");
	sos_puts(group_names[r->op]);
	sos_puts(" mode=");
	put_dec((unsigned)mode);
	for (int i = 0; i < specs[r->op].args; i++) {
		sos_puts(i ? " " : " a=");
		put_hex(r->arg[i]);
	}
	sos_puts(" got ");
	put_hex(g->result);
	if (specs[r->op].parts == 2) {
		sos_puts(",");
		put_hex(g->second);
	}
	sos_puts(" flags ");
	put_dec(g->flags);
	sos_puts(" want ");
	put_hex(r->res[mode][0]);
	if (specs[r->op].parts == 2) {
		sos_puts(",");
		put_hex(r->res[mode][1]);
	}
	sos_puts(" flags ");
	put_dec(r->flags[mode]);
	sos_puts("\n");
}

static void run_vectors(void)
{
	for (size_t i = 0; i < VECTOR_ROWS; i++) {
		struct row row;
		const struct row *r = &row;
		next_row(&row);
		group_rows[r->op]++;
		if (r->op == OP_CMP) {
			for (int mode = 0; mode < 4; mode++) {
				int bad = check_compare(r, mode);
				group_bad[r->op] += bad;
			}
			continue;
		}
		for (int mode = 0; mode < 4; mode++) {
			struct got g = run(r, mode);
			int ok = g.result == r->res[mode][0] &&
			         g.flags == r->flags[mode];
			if (ok && specs[r->op].parts == 2)
				ok = g.second == r->res[mode][1];
			if (!ok) {
				if (group_bad[r->op] < 3)
					report_row(r, mode, &g);
				group_bad[r->op]++;
			}
		}
	}
	for (int op = 0; op < OPS; op++) {
		sos_puts("SOS binary128: ");
		sos_puts(group_names[op]);
		if (group_rows[op] && !group_bad[op]) {
			sos_puts(": ok\n");
		} else {
			sos_puts(": failed\n");
			failed++;
		}
	}
}

/* The helpers' view of the environment. */
static int expect(int ok, const char *what)
{
	if (!ok) {
		sos_puts("SOS binary128: FAIL ");
		sos_puts(what);
		sos_puts("\n");
	}
	return ok;
}

static void run_environment(void)
{
	int ok = 1;
	uint64_t keep = fpcr_get() & ~(3ull << RMODE_SHIFT);

	/* __fe_getround reads FPCR.RMode: 0 nearest, 1 up, 2 down, 3 zero, as
	 * the enum of <fp_mode.h> numbers them (nearest, down, up, zero). */
	static const int enum_of[4] = { 0, 2, 1, 3 };
	for (int mode = 0; mode < 4; mode++) {
		fpcr_set(keep | (uint64_t)mode << RMODE_SHIFT);
		ok &= expect(__fe_getround() == enum_of[mode], "__fe_getround");
	}
	fpcr_set(keep);

	/* Each flag raised alone, and the flags only ever added. */
	static const int flag[5] = { 1, 2, 4, 8, 16 };
	for (int i = 0; i < 5; i++) {
		fpsr_set(0);
		__fe_raise(flag[i]);
		ok &= expect((fpsr_get() & FLAG_MASK) == (unsigned)flag[i],
		             "__fe_raise raises its flag alone");
		__fe_raise(flag[(i + 1) % 5]);
		ok &= expect((fpsr_get() & FLAG_MASK) ==
		                 (unsigned)(flag[i] | flag[(i + 1) % 5]),
		             "__fe_raise keeps the flags already raised");
	}
	fpsr_set(0);
	__fe_raise_inexact();
	ok &= expect((fpsr_get() & FLAG_MASK) == 16, "__fe_raise_inexact");
	fpsr_set(0);
	__fe_raise(0);
	ok &= expect((fpsr_get() & FLAG_MASK) == 0, "__fe_raise of no flag");

	/* A helper keeps a flag raised before it, and FPCR as it was. */
	fpcr_set(keep | 1ull << RMODE_SHIFT);
	fpsr_set(1 | 8);
	quad one = as_quad(parse("3fff0000000000000000000000000000"));
	quad two = CALL(quad (*)(quad, quad), __addtf3)(one, one);
	ok &= expect((fpsr_get() & FLAG_MASK) == 9,
	             "a helper keeps the flags raised before it");
	ok &= expect(of_quad(two) == parse("40000000000000000000000000000000"),
	             "1 + 1");
	ok &= expect((fpcr_get() & ~0ull) == (keep | 1ull << RMODE_SHIFT),
	             "a helper leaves FPCR alone");
	fpcr_set(keep);
	fpsr_set(0);

	sos_puts(ok ? "SOS binary128: environment: ok\n"
	            : "SOS binary128: environment: failed\n");
	if (!ok)
		failed++;
}

int main(void)
{
	run_environment();
	run_vectors();
	sos_puts("SOS binary128: done\n");
	return failed ? 100 + failed : PASS_CODE;
}
