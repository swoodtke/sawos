#!/usr/bin/env python3
"""The known answers of the binary128 helpers' tests (`posix/tests/binary128`).

    binary128_vectors.py [OUT]     write the vector file (default: the tree's)
    binary128_vectors.py --check   fail unless the tree's file is what this
                                   writes

Every answer is worked out here with exact rational arithmetic: the operands'
values are fractions, the operation is done on them without rounding, and the
result is rounded to the destination format by the rounding mode, with the
IEEE-754 exception flags that rounding raises. Nothing is computed with a
host's floating point, so no host's `long double` is trusted.

The reference rounds as aarch64 does: tininess is detected before rounding (a
result is tiny when its exact value is below the smallest normal number, even
if rounding then carries it up to that number), and underflow is raised when
such a result is also inexact. A NaN result is quiet; an operation
with a NaN operand returns the first NaN operand quieted, and an invalid
operation returns the default NaN, the quiet NaN of sign 0 and no payload.

The file holds every row's bytes, base64 (`Row.encode` says the layout): the
operation, the operands and, for each of the four rounding modes in
FPCR.RMode's order (nearest even, up, down, toward zero), the result (and for
a complex product its second part) and the flags raised in FPSR's bits (IOC 1,
DZC 2, OFC 4, UFC 8, IXC 16). An operation that needs no rounding mode has one
result for all four. A comparison row states the relation and carries the flags
of the ordered family in its first flag and of the quiet one in its second.
"""

import os
import random
import sys
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OUT = os.path.join(HERE, "..", "posix", "tests", "binary128",
                           "vectors.inc")

RNE, RUP, RDN, RTZ = 0, 1, 2, 3
IOC, DZC, OFC, UFC, IXC = 1, 2, 4, 8, 16

QUAD = (112, 15)
DOUBLE = (52, 11)
SINGLE = (23, 8)


def fmt_bits(fmt):
    return 1 + fmt[0] + fmt[1]


def bias_of(fmt):
    return (1 << (fmt[1] - 1)) - 1


def pack(fmt, sign, exp, frac):
    return (sign << (fmt[0] + fmt[1])) | (exp << fmt[0]) | frac


def inf_of(fmt, sign=0):
    return pack(fmt, sign, (1 << fmt[1]) - 1, 0)


def qnan_of(fmt, sign=0, payload=0):
    return pack(fmt, sign, (1 << fmt[1]) - 1, (1 << (fmt[0] - 1)) | payload)


def max_of(fmt, sign=0):
    return pack(fmt, sign, (1 << fmt[1]) - 2, (1 << fmt[0]) - 1)


def decode(fmt, bits):
    """(kind, sign, value) of a pattern: kind is zero, finite, inf, qnan or
    snan, and the value a nonnegative Fraction."""
    p, e = fmt
    sign = bits >> (p + e)
    exp = (bits >> p) & ((1 << e) - 1)
    frac = bits & ((1 << p) - 1)
    bias = bias_of(fmt)
    if exp == (1 << e) - 1:
        if frac == 0:
            return "inf", sign, None
        return ("qnan" if frac >> (p - 1) else "snan"), sign, None
    if exp == 0:
        if frac == 0:
            return "zero", sign, Fraction(0)
        return "finite", sign, Fraction(frac) * Fraction(2) ** (1 - bias - p)
    return ("finite", sign,
            Fraction((1 << p) | frac) * Fraction(2) ** (exp - bias - p))


def floor_log2(m):
    e = m.numerator.bit_length() - m.denominator.bit_length()
    if Fraction(2) ** e > m:
        e -= 1
    return e


def round_int(x, sign, mode):
    """The integer `x` (a nonnegative Fraction) rounds to, and whether it was
    inexact."""
    low = x.numerator // x.denominator
    rest = x - low
    if rest == 0:
        return low, False
    half = Fraction(1, 2)
    if mode == RNE:
        up = rest > half or (rest == half and low % 2 == 1)
    elif mode == RUP:
        up = sign == 0
    elif mode == RDN:
        up = sign == 1
    else:
        up = False
    return low + (1 if up else 0), True


def round_to(fmt, sign, m, mode):
    """The pattern and flags of the positive value `m`, with the sign `sign`,
    rounded to `fmt`, and whether the exact value was tiny."""
    p, e = fmt
    bias = bias_of(fmt)
    emin = 1 - bias
    emax = bias
    assert m > 0
    ex = floor_log2(m)
    scale = Fraction(2) ** (ex - p)
    mi, inexact = round_int(m / scale, sign, mode)
    tiny = m < Fraction(2) ** emin
    if ex >= emin:
        if mi == 1 << (p + 1):
            mi >>= 1
            ex += 1
        if ex > emax:
            return overflow(fmt, sign, mode), OFC | IXC, tiny
        bits = pack(fmt, sign, ex + bias, mi - (1 << p))
        return bits, IXC if inexact else 0, tiny
    mi2, inexact = round_int(m / (Fraction(2) ** (emin - p)), sign, mode)
    bits = pack(fmt, sign, 0, 0) + mi2
    flags = 0
    if inexact:
        flags = IXC | UFC
    return bits, flags, tiny


def overflow(fmt, sign, mode):
    if mode == RNE or (mode == RUP and not sign) or (mode == RDN and sign):
        return inf_of(fmt, sign)
    return max_of(fmt, sign)


def default_nan(fmt):
    return qnan_of(fmt)


def propagate(fmt, a_bits, b_bits):
    """The result of an operation with a NaN operand, and its flags: the first
    NaN operand, quieted; a signaling one is invalid."""
    flags = 0
    first = None
    for bits in (a_bits, b_bits):
        kind, _, _ = decode(fmt, bits)
        if kind == "snan":
            flags = IOC
        if first is None and kind in ("qnan", "snan"):
            first = bits
    return first | (1 << (fmt[0] - 1)), flags


def signed_zero(fmt, sign):
    return pack(fmt, sign, 0, 0)


def arith(op, fmt, a, b, mode):
    """(result, flags) of `op` (add, sub, mul, div) on patterns."""
    ka, sa, va = decode(fmt, a)
    kb, sb, vb = decode(fmt, b)
    if op == "sub":
        b ^= 1 << (fmt[0] + fmt[1])
        sb ^= 1
        op = "add"
    if ka in ("qnan", "snan") or kb in ("qnan", "snan"):
        return propagate(fmt, a, b)
    if op == "add":
        if ka == "inf" and kb == "inf":
            if sa != sb:
                return default_nan(fmt), IOC
            return a, 0
        if ka == "inf":
            return a, 0
        if kb == "inf":
            return b, 0
        total = (-va if sa else va) + (-vb if sb else vb)
        if total == 0:
            if ka == "zero" and kb == "zero" and sa == sb:
                return signed_zero(fmt, sa), 0
            return signed_zero(fmt, 1 if mode == RDN else 0), 0
        sign = 1 if total < 0 else 0
        bits, flags, _ = round_to(fmt, sign, abs(total), mode)
        return bits, flags
    sign = sa ^ sb
    if op == "mul":
        if ka == "inf" or kb == "inf":
            if ka == "zero" or kb == "zero":
                return default_nan(fmt), IOC
            return inf_of(fmt, sign), 0
        if ka == "zero" or kb == "zero":
            return signed_zero(fmt, sign), 0
        bits, flags, _ = round_to(fmt, sign, va * vb, mode)
        return bits, flags
    # div
    if ka == "inf":
        if kb == "inf":
            return default_nan(fmt), IOC
        return inf_of(fmt, sign), 0
    if kb == "inf":
        return signed_zero(fmt, sign), 0
    if kb == "zero":
        if ka == "zero":
            return default_nan(fmt), IOC
        return inf_of(fmt, sign), DZC
    if ka == "zero":
        return signed_zero(fmt, sign), 0
    bits, flags, _ = round_to(fmt, sign, va / vb, mode)
    return bits, flags


def convert_narrow(dst, a, mode):
    """A quad pattern narrowed to `dst`."""
    kind, sign, v = decode(QUAD, a)
    if kind in ("qnan", "snan"):
        p_src = QUAD[0]
        p_dst = dst[0]
        tail = p_src - p_dst
        payload = ((a & ((1 << (p_src - 1)) - 1)) >> tail) & ((1 << (p_dst - 1)) - 1)
        return (qnan_of(dst, sign, payload),
                IOC if kind == "snan" else 0)
    if kind == "inf":
        return inf_of(dst, sign), 0
    if kind == "zero":
        return signed_zero(dst, sign), 0
    bits, flags, _ = round_to(dst, sign, v, mode)
    return bits, flags


def convert_extend(src, a):
    """A single or double pattern extended to quad."""
    kind, sign, v = decode(src, a)
    if kind in ("qnan", "snan"):
        p_src = src[0]
        payload = (a & ((1 << (p_src - 1)) - 1)) << (QUAD[0] - p_src)
        return (qnan_of(QUAD, sign, payload),
                IOC if kind == "snan" else 0)
    if kind == "inf":
        return inf_of(QUAD, sign), 0
    if kind == "zero":
        return signed_zero(QUAD, sign), 0
    bits, flags, _ = round_to(QUAD, sign, v, RNE)
    assert flags == 0
    return bits, flags


def convert_fix(a, width, signed):
    """A quad pattern to an integer of `width` bits, truncating; an invalid
    one saturates (a NaN converts to zero). Answers the pattern of the
    integer in `width` bits."""
    kind, sign, v = decode(QUAD, a)
    mask = (1 << width) - 1
    if kind in ("qnan", "snan"):
        return 0, IOC
    if kind == "inf":
        v = Fraction(1 << 200)
    whole = v.numerator // v.denominator
    inexact = whole != v
    if signed:
        low = -(1 << (width - 1))
        high = (1 << (width - 1)) - 1
        n = -whole if sign else whole
        if n < low:
            return low & mask, IOC
        if n > high:
            return high & mask, IOC
        return n & mask, IXC if inexact else 0
    if whole == 0:
        return 0, IXC if inexact else 0
    if sign:
        return 0, IOC
    if whole > mask:
        return mask, IOC
    return whole, IXC if inexact else 0


def convert_float(n, width, signed):
    """An integer given as a pattern of `width` bits to quad."""
    if signed and n >> (width - 1):
        n -= 1 << width
    if n == 0:
        return 0, 0
    sign = 1 if n < 0 else 0
    bits, flags, _ = round_to(QUAD, sign, Fraction(abs(n)), RNE)
    assert flags == 0
    return bits, flags


def compare(a, b):
    """(relation, ordered-family flags, quiet-family flags): the relation is
    0 less, 1 equal, 2 greater, 3 unordered."""
    ka, sa, va = decode(QUAD, a)
    kb, sb, vb = decode(QUAD, b)
    nans = [k for k in (ka, kb) if k in ("qnan", "snan")]
    ordered = IOC if nans else 0
    quiet = IOC if "snan" in (ka, kb) else 0
    if nans:
        return 3, ordered, quiet

    def key(k, s, v):
        if k == "inf":
            return float("inf") if not s else float("-inf")
        return -v if s else v

    ra, rb = key(ka, sa, va), key(kb, sb, vb)
    return (0 if ra < rb else 1 if ra == rb else 2), ordered, quiet


# --- operands -------------------------------------------------------------

def quad(sign, exp, frac):
    return pack(QUAD, sign, exp, frac)


QB = bias_of(QUAD)
SPECIALS = [
    quad(0, 0, 0), quad(1, 0, 0),                         # +0, -0
    quad(0, 0x7FFF, 0), quad(1, 0x7FFF, 0),               # +inf, -inf
    qnan_of(QUAD, 0, 0x1234), qnan_of(QUAD, 1, 0),        # quiet NaNs
    quad(0, 0x7FFF, 1),                                   # signaling NaN
    quad(0, QB, 0), quad(1, QB, 0),                       # 1, -1
    quad(0, QB + 1, 0), quad(0, QB + 1, 1 << 111),        # 2, 3
    quad(0, QB - 1, 0),                                   # 0.5
    quad(0, QB, 1),                                       # 1 + 2^-112
    quad(0, QB - 1, (1 << 112) - 1),                      # 1 - 2^-113
    quad(0, QB - 113, 0), quad(0, QB - 114, 0),           # 2^-113, 2^-114
    quad(0, 0x7FFE, (1 << 112) - 1),                      # largest finite
    quad(1, 0x7FFE, (1 << 112) - 1),
    quad(0, 1, 0), quad(0, 0, (1 << 112) - 1),            # min normal, max sub
    quad(0, 0, 1), quad(1, 0, 1),                         # least subnormal
]

# The specials the full grid of pairs uses: the NaNs, infinities, zeros and a
# few finite numbers.
GRID = [SPECIALS[i] for i in (0, 1, 2, 3, 4, 6, 7, 8, 11, 12, 16, 19)]


def shaped(rng, exp_range=None):
    """A random quad with a significand of few or many bits, so that the
    sums and products of two meet ties and halves often, at an exponent
    anywhere in `exp_range`."""
    lo, hi = exp_range or (QB - 30, QB + 30)
    exp = rng.randint(lo, hi)
    bits = rng.choice([2, 9, 30, 56, 80, 112])
    frac = rng.getrandbits(bits) << (112 - bits)
    return quad(rng.getrandbits(1), exp, frac)


def pairs_for(op, rng, count):
    out = []
    for a in GRID:
        for b in GRID:
            out.append((a, b))
    for _ in range(count):
        kind = rng.randint(0, 6)
        if kind == 0:
            out.append((shaped(rng), shaped(rng)))
        elif kind == 1:
            # a sum that is a tie or near one: b is a power of two below a's
            a = shaped(rng)
            exp_a = (a >> 112) & 0x7FFF
            drop = rng.choice([112, 113, 114, 115, 3, 1])
            b = quad(rng.getrandbits(1), max(1, exp_a - drop),
                     rng.choice([0, 0, 1 << 111]))
            out.append((a, b))
        elif kind == 2:
            # near the top of the range
            out.append((shaped(rng, (0x7FFE - 8, 0x7FFE)),
                        shaped(rng, (QB - 4, QB + 4))))
        elif kind == 3:
            # near and below the bottom
            out.append((shaped(rng, (1, 40)), shaped(rng, (1, 40))))
        elif kind == 4:
            out.append((shaped(rng, (0, 6)), shaped(rng, (QB - 8, QB + 8))))
        elif kind == 5:
            # operands whose result lands in the subnormal range
            out.append((shaped(rng, (1, 60)), shaped(rng, (QB - 60, QB + 60))))
        else:
            out.append((shaped(rng, (0x7FFE - 40, 0x7FFE)),
                        shaped(rng, (0x7FFE - 40, 0x7FFE))))
    return out


# --- rows -----------------------------------------------------------------

def hexs(width, value):
    return f"{value:0{(width + 3) // 4}x}"


OPS = ["OP_ADD", "OP_SUB", "OP_MUL", "OP_DIV", "OP_TRUNC_SF", "OP_TRUNC_DF",
       "OP_EXT_SF", "OP_EXT_DF", "OP_FIX_SI", "OP_FIX_DI", "OP_FIXU_SI",
       "OP_FLOAT_SI", "OP_FLOAT_DI", "OP_FLOATU_SI", "OP_CMP", "OP_MULSC3",
       "OP_MULDC3", "OP_MULTC3"]

# (operand widths, result width, parts of a result) in bytes.
OPSPEC = {
    "OP_ADD": ([16, 16], 16, 1), "OP_SUB": ([16, 16], 16, 1),
    "OP_MUL": ([16, 16], 16, 1), "OP_DIV": ([16, 16], 16, 1),
    "OP_TRUNC_SF": ([16], 4, 1), "OP_TRUNC_DF": ([16], 8, 1),
    "OP_EXT_SF": ([4], 16, 1), "OP_EXT_DF": ([8], 16, 1),
    "OP_FIX_SI": ([16], 4, 1), "OP_FIX_DI": ([16], 8, 1),
    "OP_FIXU_SI": ([16], 4, 1),
    "OP_FLOAT_SI": ([4], 16, 1), "OP_FLOAT_DI": ([8], 16, 1),
    "OP_FLOATU_SI": ([4], 16, 1),
    "OP_CMP": ([16, 16], 1, 1),
    "OP_MULSC3": ([4, 4, 4, 4], 4, 2), "OP_MULDC3": ([8, 8, 8, 8], 8, 2),
    "OP_MULTC3": ([16, 16, 16, 16], 16, 2),
}


class Row:
    def __init__(self, op, args, results, flags):
        self.op = op
        self.args = args
        self.results = results      # four (r, s) pairs, strings
        self.flags = flags          # four ints

    def encode(self):
        """The row's bytes: the operation's number, whether every mode has
        the same result (1) or each has its own (0), the operands, each
        result (a complex product's two parts, the real one first) and the
        four flags, all little-endian at the operation's widths."""
        arg_w, res_w, parts = OPSPEC[self.op]
        same = all(r == self.results[0] for r in self.results)
        out = bytearray([OPS.index(self.op), 1 if same else 0])
        for w, x in zip(arg_w, self.args):
            out += int(x, 16).to_bytes(w, "little")
        for r in (self.results[:1] if same else self.results):
            for part in range(parts):
                out += int(r[part], 16).to_bytes(res_w, "little")
        out += bytes(self.flags)
        return bytes(out)


def mode_rows(op, args_bits, fn, widths=(128, 128, 128, 128), rwidth=128):
    """A row of `op` with its result from `fn(mode)` -> (result, flags)."""
    results, flags = [], []
    for mode in range(4):
        r, f = fn(mode)
        results.append((hexs(rwidth, r), ""))
        flags.append(f)
    args = [hexs(w, x) for w, x in zip(widths, args_bits)]
    return Row(op, args, results, flags)


def make_rows():
    rng = random.Random(0x5A3B128)
    rows = []
    for op, name in (("add", "ADD"), ("sub", "SUB"), ("mul", "MUL"),
                     ("div", "DIV")):
        for a, b in pairs_for(op, rng, 70):
            rows.append(mode_rows("OP_" + name, [a, b],
                                  lambda m, a=a, b=b, op=op:
                                  arith(op, QUAD, a, b, m)))
    # narrowing
    for dst, name in ((SINGLE, "TRUNC_SF"), (DOUBLE, "TRUNC_DF")):
        values = list(SPECIALS)
        p, e = dst
        bias = bias_of(dst)
        for _ in range(70):
            kind = rng.randint(0, 3)
            if kind == 0:
                values.append(shaped(rng, (QB - 30, QB + 30)))
            elif kind == 1:
                # near the destination's top and bottom
                values.append(shaped(rng, (QB + bias - 3, QB + bias + 2)))
            elif kind == 2:
                values.append(shaped(rng, (QB - bias - p - 4, QB - bias + 2)))
            else:
                # a tie or near-tie at the destination's last place
                exp = rng.randint(QB - 10, QB + 10)
                frac = rng.getrandbits(p) << (112 - p)
                frac |= rng.choice([0, 1 << (112 - p - 1),
                                    (1 << (112 - p - 1)) | 1,
                                    (1 << (112 - p - 1)) - 1])
                values.append(quad(rng.getrandbits(1), exp, frac))
        # exact subnormal and tie values at the destination's bottom
        for k in range(-3, 4):
            exp = QB - bias - p + 1 + k
            if exp > 0:
                values.append(quad(0, exp, 1 << 111))
                values.append(quad(1, exp, (1 << 111) | (1 << 80)))
        for a in values:
            rows.append(mode_rows("OP_" + name, [a],
                                  lambda m, a=a, dst=dst:
                                  convert_narrow(dst, a, m),
                                  widths=(128,), rwidth=fmt_bits(dst)))
    # widening
    for src, name in ((SINGLE, "EXT_SF"), (DOUBLE, "EXT_DF")):
        p, e = src
        bias = bias_of(src)
        values = []
        for sign in (0, 1):
            values += [pack(src, sign, 0, 0), pack(src, sign, (1 << e) - 1, 0),
                       pack(src, sign, 1, 0), pack(src, sign, 0, 1),
                       pack(src, sign, 0, (1 << p) - 1),
                       pack(src, sign, bias, 0), pack(src, sign, bias, 5),
                       max_of(src, sign), qnan_of(src, sign, 0x2A),
                       pack(src, sign, (1 << e) - 1, 1),
                       pack(src, sign, (1 << e) - 1, (1 << (p - 1)) - 1)]
        for _ in range(20):
            values.append(rng.getrandbits(fmt_bits(src)))
        for a in values:
            rows.append(mode_rows("OP_" + name, [a],
                                  lambda m, a=a, src=src:
                                  convert_extend(src, a),
                                  widths=(fmt_bits(src),)))
    # to integers
    for name, width, signed in (("FIX_SI", 32, True), ("FIX_DI", 64, True),
                                ("FIXU_SI", 32, False)):
        values = list(SPECIALS)
        for _ in range(50):
            kind = rng.randint(0, 2)
            if kind == 0:
                values.append(shaped(rng, (QB - 3, QB + width + 2)))
            elif kind == 1:
                values.append(shaped(rng, (QB + width - 3, QB + width + 1)))
            else:
                values.append(quad(rng.getrandbits(1),
                                   rng.randint(QB - 2, QB + width + 1),
                                   rng.getrandbits(112)))
        edge = 1 << (width - 1) if signed else 1 << width
        for n in (edge - 1, edge, edge + 1, edge // 2, 1, 2, 3):
            for frac in (0, Fraction(1, 2), Fraction(1, 4) * 3):
                for sign in (0, 1):
                    v = Fraction(n) + frac
                    if v == 0:
                        continue
                    values.append(fraction_to_quad(v, sign))
        for a in values:
            rows.append(mode_rows("OP_" + name, [a],
                                  lambda m, a=a, w=width, s=signed:
                                  convert_fix(a, w, s), widths=(128,),
                                  rwidth=width))
    # from integers
    for name, width, signed in (("FLOAT_SI", 32, True), ("FLOAT_DI", 64, True),
                                ("FLOATU_SI", 32, False)):
        values = [0, 1, 2, 3, (1 << width) - 1, 1 << (width - 1),
                  (1 << (width - 1)) - 1, (1 << (width - 1)) + 1,
                  (1 << width) - 2]
        for _ in range(30):
            values.append(rng.getrandbits(width))
        for a in values:
            rows.append(mode_rows("OP_" + name, [a],
                                  lambda m, a=a, w=width, s=signed:
                                  convert_float(a, w, s), widths=(width,)))
    # comparisons
    cmp_values = list(SPECIALS) + [shaped(rng) for _ in range(6)]
    cmp_pairs = [(a, b) for a in GRID for b in GRID]
    cmp_pairs += [(rng.choice(cmp_values), rng.choice(cmp_values))
                  for _ in range(60)]
    for a, b in cmp_pairs:
        rel, ordered, quiet = compare(a, b)
        r = (hexs(8, rel), "")
        rows.append(Row("OP_CMP", [hexs(128, a), hexs(128, b), "", ""],
                        [r] * 4, [ordered, quiet, 0, 0]))
    rows += edge_rows()
    # complex products
    rows += complex_rows(rng)
    return rows


def edge_rows():
    """Results at the edge of the normal range, which are tiny and inexact
    although rounding carries them up to the smallest normal number: a product
    just below it (the two factors' product is 1 - 2^-114, scaled), and a
    narrowing of a value just below the destination's smallest normal."""
    rows = []
    # (1 - 2^-57) * 2^-8191 times (1 + 2^-57) * 2^-8191, which is
    # (1 - 2^-114) * 2^-16382.
    a = quad(0, QB - 8192, (1 << 112) - (1 << 56))
    b = quad(0, QB - 8191, 1 << 55)
    for x, y in ((a, b), (a ^ (1 << 127), b)):
        rows.append(mode_rows("OP_MUL", [x, y],
                              lambda m, x=x, y=y: arith("mul", QUAD, x, y, m)))
    for dst, name in ((SINGLE, "OP_TRUNC_SF"), (DOUBLE, "OP_TRUNC_DF")):
        p, e = dst
        bias = bias_of(dst)
        emin = 1 - bias
        for k in range(0, 6):
            for sign in (0, 1):
                # (1 - 2^-(p + 1 + k)) * 2^emin, at binary128's precision
                v = (Fraction(1) - Fraction(1, 1 << (p + 1 + k))) * \
                    Fraction(2) ** emin
                bits = round_to(QUAD, sign, v, RNE)[0]
                rows.append(mode_rows(name, [bits],
                                      lambda m, bits=bits, dst=dst:
                                      convert_narrow(dst, bits, m),
                                      widths=(128,),
                                      rwidth=fmt_bits(dst)))
    return rows


def fraction_to_quad(v, sign):
    bits, flags, _ = round_to(QUAD, sign, v, RNE)
    assert flags == 0
    return bits


def complex_rows(rng):
    rows = []
    for fmt, name, tiny_safe in ((SINGLE, "MULSC3", True),
                                 (DOUBLE, "MULDC3", True),
                                 (QUAD, "MULTC3", False)):
        count = 0
        width = fmt_bits(fmt)
        p, e = fmt
        bias = bias_of(fmt)
        while count < 50:
            vals = []
            for _ in range(4):
                if fmt == QUAD:
                    vals.append(shaped(rng, (QB - 40, QB + 40)))
                else:
                    exp = rng.randint(bias - 20, bias + 20)
                    bits = rng.choice([2, 9, 20, p])
                    frac = rng.getrandbits(bits) << (p - bits)
                    vals.append(pack(fmt, rng.getrandbits(1), exp, frac))
            results, flags = [], []
            skip = False
            for mode in range(4):
                a, b, c, d = vals
                ac, f1 = arith("mul", fmt, a, c, mode)
                bd, f2 = arith("mul", fmt, b, d, mode)
                ad, f3 = arith("mul", fmt, a, d, mode)
                bc, f4 = arith("mul", fmt, b, c, mode)
                re, f5 = arith("sub", fmt, ac, bd, mode)
                im, f6 = arith("add", fmt, ad, bc, mode)
                f = f1 | f2 | f3 | f4 | f5 | f6
                if any(decode(fmt, x)[0] in ("qnan", "snan")
                       for x in (re, im)):
                    skip = True
                results.append((hexs(width, re), hexs(width, im)))
                flags.append(f)
            if skip:
                continue
            rows.append(Row("OP_" + name, [hexs(width, v) for v in vals],
                            results, flags))
            count += 1
    return rows


def render(rows):
    """The C text of the vectors: every row's bytes in one base64 string, the
    rows one after another."""
    import base64
    data = base64.b64encode(b"".join(r.encode() for r in rows)).decode()
    out = ["// The known answers of the binary128 helpers' tests, written by",
           "// tools/binary128_vectors.py: edit that, never this. The rows'",
           "// bytes, base64, one row after another.",
           "static const char vectors_b64[] ="]
    for i in range(0, len(data), 76):
        out.append('    "%s"' % data[i:i + 76])
    out[-1] += ";"
    out.append("#define VECTOR_ROWS %d" % len(rows))
    return "\n".join(out) + "\n"


def main():
    args = sys.argv[1:]
    text = render(make_rows())
    if args == ["--check"]:
        with open(DEFAULT_OUT) as f:
            if f.read() != text:
                print("binary128_vectors: %s is not what the generator "
                      "writes" % os.path.normpath(DEFAULT_OUT))
                return 1
        return 0
    out = args[0] if args else DEFAULT_OUT
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w") as f:
        f.write(text)
    print("wrote the vectors to %s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
