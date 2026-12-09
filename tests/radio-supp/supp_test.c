// The supplicant's station crypto and the OS port, run on the part's code:
// ESP-IDF v5.4.1's `wpa_supplicant` units, built as the radio builds them
// (`drivers/svc-radio-esp32s3/Saw.toml`, the pinned files read through
// `.espressif`), against published known-answer vectors.
//
// The vectors are the standards' own. `radio_supp_mutant_*` cases corrupt one
// byte of one group's expected answer (the `mutation` argument) and require
// that group to go red:
//
//   pbkdf2     IEEE 802.11-2016 Annex J.4: the passphrase to PMK
//   prf        IEEE 802.11-2016 Annex J: the PRF-SHA1 test cases
//   ptk        `wpa_pmk_to_ptk` over the PRF: the pairwise key, with the
//              PMK of the Annex's second PBKDF2 case. The answer is the
//              Annex's PRF, taken over that PMK's inputs by an independent
//              implementation (Python's `hmac`), not a value the standard
//              prints
//   wrap       RFC 3394 section 4: AES key wrap, 128, 192 and 256-bit keys
//   unwrap     the same vectors the other way, and a corrupted wrap refused
//   hmac_sha1  RFC 2202: HMAC-SHA-1
//   hmac_md5   RFC 2202: HMAC-MD5
//   mic        `wpa_eapol_key_mic`, both key descriptor versions, over the
//              RFC 2202 construction (the expected MICs are computed with
//              Python's `hmac`)
//   ie         a WPA2-PSK CCMP RSN element and a WPA one, through the
//              supplicant's parse
//   guard      the table's parse of an element (`supplicant/parse_guard.c`):
//              what ESP-IDF's parse reads past is refused, and the PMKID count
//              is written. Its mutant takes the guard away
//   os         the OS port (`supplicant/os_port.c`): allocations from the
//              internal arena, the clock, the generator, the sleep
//
// Every group prints `SOS radiosupp: GROUP: ok`, or each check it failed and
// `GROUP: failed`. No value read from the clock is compared to more than "at
// least".

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>

#include "utils/common.h"
#include "common/defs.h"
#include "common/wpa_common.h"
#include "crypto/aes_wrap.h"
#include "crypto/crypto.h"
#include "crypto/md5.h"
#include "crypto/sha1.h"
struct wpa_sm;
#include "rsn_supp/wpa_ie.h"
#include "esp_wifi_driver.h"

#include "../../drivers/svc-radio-esp32s3/src/memory.h"
#include "../../drivers/svc-radio-esp32s3/src/platform.h"
#include "../../drivers/svc-radio-esp32s3/src/rtos.h"

// ---- Reporting ------------------------------------------------------------

extern void sos_rt_write(const char *text, size_t length);

static size_t text_length(const char *s) {
    size_t n = 0;
    while (s[n] != '\0') {
        n = n + 1;
    }
    return n;
}

static void say(const char *s) {
    sos_rt_write(s, text_length(s));
}

static uint32_t failed;
static uint32_t total_failed;

static void check(const char *what, int holds) {
    if (!holds) {
        failed = failed + 1;
        say("SOS radiosupp: FAIL ");
        say(what);
        say("\n");
    }
}

static void end_group(const char *name) {
    say("SOS radiosupp: ");
    say(name);
    say(failed == 0 ? ": ok\n" : ": failed\n");
    total_failed = total_failed + failed;
    failed = 0;
}

// ---- Hex ------------------------------------------------------------------

static uint8_t nibble(char c) {
    if (c >= '0' && c <= '9') {
        return (uint8_t)(c - '0');
    }
    if (c >= 'a' && c <= 'f') {
        return (uint8_t)(c - 'a' + 10);
    }
    return (uint8_t)(c - 'A' + 10);
}

// The bytes of a hex string, in `out`; their count.
static size_t unhex(const char *hex, uint8_t *out) {
    size_t n = 0;
    while (hex[2 * n] != '\0') {
        out[n] = (uint8_t)((nibble(hex[2 * n]) << 4) | nibble(hex[2 * n + 1]));
        n = n + 1;
    }
    return n;
}

static int same(const uint8_t *a, const uint8_t *b, size_t n) {
    for (size_t i = 0; i < n; i = i + 1) {
        if (a[i] != b[i]) {
            return 0;
        }
    }
    return 1;
}

// Compare `got` with the hex string `want`, the expected answer of group
// `group`, which the mutant case for that group corrupts by one byte.
static int mutate;
enum { G_PBKDF2, G_PRF, G_PTK, G_WRAP, G_UNWRAP, G_HMAC_SHA1, G_HMAC_MD5,
       G_MIC, G_IE, G_OS, G_GUARD };

static int answer_is(int group, const uint8_t *got, const char *want) {
    uint8_t expected[80];
    size_t n = unhex(want, expected);
    if (group >= 0 && mutate == group) {
        expected[n / 2] = (uint8_t)(expected[n / 2] ^ 0x01);
    }
    return same(got, expected, n);
}

// ---- Groups ---------------------------------------------------------------

static void pbkdf2_group(void) {
    static const struct {
        const char *passphrase;
        const char *ssid;
        const char *pmk;
    } vectors[] = {
        {"password", "IEEE",
         "f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e"},
        {"ThisIsAPassword", "ThisIsASSID",
         "0dc0d6eb90555ed6419756b9a15ec3e3209b63df707dd508d14581f8982721af"},
    };
    for (uint32_t i = 0; i < 2; i = i + 1) {
        uint8_t pmk[32];
        const char *ssid = vectors[i].ssid;
        int rc = pbkdf2_sha1(vectors[i].passphrase, (const u8 *)ssid,
                             text_length(ssid), 4096, pmk, sizeof pmk);
        check("pbkdf2: the PMK of a passphrase and an SSID",
              rc == 0 && answer_is(i == 0 ? G_PBKDF2 : -1, pmk, vectors[i].pmk));
    }
    end_group("pbkdf2");
}

static void prf_group(void) {
    static const struct {
        const char *key;
        const char *label;
        const char *data;
        const char *out;
    } vectors[] = {
        {"0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b", "prefix", "Hi There",
         "bcd4c650b30b9684951829e0d75f9d54b862175ed9f00606e17d8da35402ffee75df78"
         "c3d31e0f889f012120c0862beb67753e7439ae242edb8373698356cf5a"},
        {"4a656665", "prefix", "what do ya want for nothing?",
         "51f4de5b33f249adf81aeb713a3c20f4fe631446fabdfa58244759ae58ef9009a99abf"
         "4eac2ca5fa87e692c440eb40023e7babb206d61de7b92f41529092b8fc"},
    };
    for (uint32_t i = 0; i < 2; i = i + 1) {
        uint8_t key[20];
        uint8_t out[64];
        size_t key_len = unhex(vectors[i].key, key);
        int rc = sha1_prf(key, key_len, vectors[i].label,
                          (const u8 *)vectors[i].data,
                          text_length(vectors[i].data), out, sizeof out);
        check("prf: PRF-512 of a key, a label and data",
              rc == 0 && answer_is(i == 0 ? G_PRF : -1, out, vectors[i].out));
    }
    end_group("prf");
}

static void ptk_group(void) {
    uint8_t pmk[32];
    uint8_t aa[6] = {0xa0, 0xa1, 0xa1, 0xa3, 0xa4, 0xa5};
    uint8_t spa[6] = {0xb0, 0xb1, 0xb2, 0xb3, 0xb4, 0xb5};
    uint8_t anonce[32];
    uint8_t snonce[32];
    unhex("0dc0d6eb90555ed6419756b9a15ec3e3209b63df707dd508d14581f8982721af",
          pmk);
    for (uint32_t i = 0; i < 32; i = i + 1) {
        anonce[i] = (uint8_t)(0xc0 + i);
        snonce[i] = (uint8_t)(0xd0 + i);
    }
    struct wpa_ptk ptk;
    int rc = wpa_pmk_to_ptk(pmk, sizeof pmk, "Pairwise key expansion", aa, spa,
                            anonce, snonce, &ptk, WPA_KEY_MGMT_PSK,
                            WPA_CIPHER_CCMP);
    check("ptk: CCMP keys are 16 bytes each, 48 in all",
          rc == 0 && ptk.kck_len == 16 && ptk.kek_len == 16 && ptk.tk_len == 16);
    uint8_t flat[48];
    for (uint32_t i = 0; i < 16; i = i + 1) {
        flat[i] = ptk.kck[i];
        flat[16 + i] = ptk.kek[i];
        flat[32 + i] = ptk.tk[i];
    }
    check("ptk: the KCK, the KEK and the TK",
          answer_is(G_PTK, flat,
                    "651caf71c271cb55bf18d344b4f2979ef2fbe819ca281513d10cb68863"
                    "3fcef5eb57ed09d0cb6392aa44f2049520ee2e"));
    // The addresses and nonces are sorted: the same keys from the other side.
    struct wpa_ptk other;
    rc = wpa_pmk_to_ptk(pmk, sizeof pmk, "Pairwise key expansion", spa, aa,
                        snonce, anonce, &other, WPA_KEY_MGMT_PSK,
                        WPA_CIPHER_CCMP);
    check("ptk: both sides derive the same keys",
          rc == 0 && same(other.kck, ptk.kck, 16) &&
              same(other.tk, ptk.tk, 16));
    end_group("ptk");
}

static const struct {
    const char *kek;
    const char *plain;
    const char *wrapped;
} wrap_vectors[] = {
    {"000102030405060708090a0b0c0d0e0f", "00112233445566778899aabbccddeeff",
     "1fa68b0a8112b447aef34bd8fb5a7b829d3e862371d2cfe5"},
    {"000102030405060708090a0b0c0d0e0f1011121314151617",
     "00112233445566778899aabbccddeeff",
     "96778b25ae6ca435f92b5b97c050aed2468ab8a17ad84e5d"},
    {"000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f",
     "00112233445566778899aabbccddeeff",
     "64e8c3f9ce0f5ba263e9777905818a2a93c8191e7d6e8ae7"},
    {"000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f",
     "00112233445566778899aabbccddeeff000102030405060708090a0b0c0d0e0f",
     "28c9f404c4b810f4cbccb35cfb87f8263f5786e2d80ed326cbc7f0e71a99f43bfb988b9b"
     "7a02dd21"},
};

static void wrap_group(void) {
    for (uint32_t i = 0; i < 4; i = i + 1) {
        uint8_t kek[32];
        uint8_t plain[32];
        uint8_t wrapped[40];
        size_t kek_len = unhex(wrap_vectors[i].kek, kek);
        size_t plain_len = unhex(wrap_vectors[i].plain, plain);
        int rc = aes_wrap(kek, kek_len, (int)(plain_len / 8), plain, wrapped);
        check("wrap: the RFC 3394 key wrap",
              rc == 0 && answer_is(i == 0 ? G_WRAP : -1, wrapped,
                                   wrap_vectors[i].wrapped));
    }
    end_group("wrap");
}

static void unwrap_group(void) {
    for (uint32_t i = 0; i < 4; i = i + 1) {
        uint8_t kek[32];
        uint8_t wrapped[40];
        uint8_t plain[32];
        size_t kek_len = unhex(wrap_vectors[i].kek, kek);
        size_t wrapped_len = unhex(wrap_vectors[i].wrapped, wrapped);
        int rc = aes_unwrap(kek, kek_len, (int)(wrapped_len / 8 - 1), wrapped,
                            plain);
        check("unwrap: the RFC 3394 key unwrap",
              rc == 0 && answer_is(i == 0 ? G_UNWRAP : -1, plain,
                                   wrap_vectors[i].plain));
        // One bit of the wrapped key changed: the integrity check refuses.
        wrapped[3] = (uint8_t)(wrapped[3] ^ 0x80);
        rc = aes_unwrap(kek, kek_len, (int)(wrapped_len / 8 - 1), wrapped,
                        plain);
        check("unwrap: a corrupted wrap is refused", rc != 0);
    }
    end_group("unwrap");
}

// RFC 2202's test cases 1 to 3 of each of the two functions.
static void hmac_group(const char *name, int group, int sha1) {
    static const struct {
        const char *key;
        const char *data;
        const char *md5;
        const char *sha1;
    } vectors[] = {
        {"0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b", "4869205468657265",
         "9294727a3638bb1c13f48ef8158bfc9d",
         "b617318655057264e28bc0b6fb378c8ef146be00"},
        {"4a656665",
         "7768617420646f2079612077616e7420666f72206e6f7468696e673f",
         "750c783e6ab0b503eaa86e310a5db738",
         "effcdf6ae5eb2fa2d27416d5f184df9c259a7c79"},
        {"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
         "dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd"
         "dddddddddddddddddddddddddddddddd",
         "56be34521d144c88dbb8c733f0e8b3f6",
         "125d7342b9ac11cd91a39af48aa17b4f63f175d3"},
    };
    for (uint32_t i = 0; i < 3; i = i + 1) {
        uint8_t key[20];
        uint8_t data[64];
        uint8_t mac[20];
        size_t key_len = unhex(vectors[i].key, key);
        size_t data_len = unhex(vectors[i].data, data);
        const u8 *elements[1] = {data};
        size_t lengths[1] = {data_len};
        int rc;
        if (sha1) {
            rc = hmac_sha1_vector(key, key_len, 1, elements, lengths, mac);
        } else {
            // Case 1 and 3's MD5 keys are the first 16 bytes of the SHA-1
            // keys, as RFC 2202 gives them.
            rc = hmac_md5_vector(key, key_len == 20 ? 16 : key_len, 1, elements,
                                 lengths, mac);
        }
        check("hmac: an RFC 2202 test case",
              rc == 0 && answer_is(i == 0 ? group : -1, mac,
                                   sha1 ? vectors[i].sha1 : vectors[i].md5));
    }
    end_group(name);
}

static void mic_group(void) {
    // An EAPOL-Key frame of 99 bytes of the pattern 0, 1, 2, ..., the MIC
    // over it with the KCK 0x10, 0x11, ...: key descriptor version 1 is
    // HMAC-MD5, version 2 HMAC-SHA-1 truncated to 16 bytes.
    uint8_t frame[99];
    uint8_t kck[16];
    for (uint32_t i = 0; i < sizeof frame; i = i + 1) {
        frame[i] = (uint8_t)i;
    }
    for (uint32_t i = 0; i < sizeof kck; i = i + 1) {
        kck[i] = (uint8_t)(0x10 + i);
    }
    uint8_t mic[16];
    int rc = wpa_eapol_key_mic(kck, sizeof kck, WPA_KEY_MGMT_PSK,
                               WPA_KEY_INFO_TYPE_HMAC_MD5_RC4, frame,
                               sizeof frame, mic);
    check("mic: key descriptor version 1, HMAC-MD5",
          rc == 0 && answer_is(G_MIC, mic, "2461494421a605f1bf6a872994952660"));
    rc = wpa_eapol_key_mic(kck, sizeof kck, WPA_KEY_MGMT_PSK,
                           WPA_KEY_INFO_TYPE_HMAC_SHA1_AES, frame, sizeof frame,
                           mic);
    check("mic: key descriptor version 2, HMAC-SHA-1",
          rc == 0 && answer_is(-1, mic, "05b3c0299dded621e053a355a9824a7b"));
    end_group("mic");
}

// `esp_wifi_get_config_sae_pwe_h2e_internal` is the library's; the parse of an
// RSNXE asks it, and no element here has one.
static uint8_t sae_pwe_setting;

uint8_t esp_wifi_get_config_sae_pwe_h2e_internal(uint8_t interface) {
    (void)interface;
    return sae_pwe_setting;
}

// `rsn_supp/wpa.c`'s `cipher_type_map_supp_to_public`, which the library's
// entry maps the ciphers with, is not one of this program's units: the ciphers
// are passed through, and the groups look at the supplicant's own bits.
// An unset cipher maps to the public `UNKNOWN` (12), as the real one's
// default does, so a result copied from an element the guard did not answer
// shows in the cipher fields.
int cipher_type_map_supp_to_public(unsigned cipher) {
    return cipher == 0 ? 12 : (int)cipher;
}

static void ie_group(void) {
    // The RSN element of a WPA2-PSK network with CCMP: version 1, the group
    // and pairwise cipher CCMP, the key management PSK (IEEE 802.11-2016
    // 9.4.2.24).
    static const uint8_t rsn[] = {
        0x30, 0x14, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f,
        0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02, 0x00, 0x00,
    };
    struct wpa_ie_data data;
    int rc = wpa_parse_wpa_ie(rsn, sizeof rsn, &data);
    check("ie: a WPA2-PSK CCMP element parses", rc == 0);
    check("ie: as RSN, CCMP both ways, PSK",
          data.proto == WPA_PROTO_RSN && data.pairwise_cipher == WPA_CIPHER_CCMP &&
              data.group_cipher == WPA_CIPHER_CCMP &&
              data.key_mgmt == WPA_KEY_MGMT_PSK);
    uint8_t bad[sizeof rsn];
    for (uint32_t i = 0; i < sizeof bad; i = i + 1) {
        bad[i] = rsn[i];
    }
    bad[2] = 0x02;
    check("ie: an RSN version that is not 1 is refused",
          wpa_parse_wpa_ie(bad, sizeof bad, &data) != 0);
    // The WPA element: the vendor element of the WPA OUI, type 1, version 1,
    // TKIP group, TKIP pairwise, PSK.
    static const uint8_t wpa[] = {
        0xdd, 0x16, 0x00, 0x50, 0xf2, 0x01, 0x01, 0x00, 0x00, 0x50, 0xf2, 0x02,
        0x01, 0x00, 0x00, 0x50, 0xf2, 0x02, 0x01, 0x00, 0x00, 0x50, 0xf2, 0x02,
    };
    rc = wpa_parse_wpa_ie(wpa, sizeof wpa, &data);
    check("ie: a WPA-PSK TKIP element parses as WPA",
          rc == 0 && data.proto == WPA_PROTO_WPA &&
              data.pairwise_cipher == WPA_CIPHER_TKIP &&
              data.group_cipher == WPA_CIPHER_TKIP &&
              data.key_mgmt == WPA_KEY_MGMT_PSK);
    if (mutate == G_IE) {
        // One byte of the element wrong: the parse must no longer answer
        // what it did.
        static uint8_t wrong[sizeof rsn];
        for (uint32_t i = 0; i < sizeof wrong; i = i + 1) {
            wrong[i] = rsn[i];
        }
        wrong[7] = 0x02;
        rc = wpa_parse_wpa_ie(wrong, sizeof wrong, &data);
        check("ie: a different cipher is not CCMP",
              rc == 0 && data.group_cipher == WPA_CIPHER_CCMP);
    }
    end_group("ie");
}

// ---- The OS port -----------------------------------------------------------

static uint32_t scripted_calls;

static uintptr_t scripted(uint32_t *out) {
    scripted_calls = scripted_calls + 1;
    *out = 0x03020100u + 0x04040404u * (scripted_calls - 1);
    return 0;
}

static void os_group(void) {
    // Memory: the internal arena, zeroed by `os_zalloc`, grown by `os_realloc`
    // without losing what it held.
    uint8_t *block = os_malloc(100);
    check("os: os_malloc is a block of the internal arena",
          block != NULL && radio_block_arena(block) == RADIO_ARENA_INTERNAL);
    uint8_t *zeroed = os_zalloc(64);
    int zero = zeroed != NULL;
    for (uint32_t i = 0; zero && i < 64; i = i + 1) {
        zero = zeroed[i] == 0;
    }
    check("os: os_zalloc is zeroed", zero);
    for (uint32_t i = 0; block != NULL && i < 100; i = i + 1) {
        block[i] = (uint8_t)(i * 3);
    }
    uint8_t *grown = os_realloc(block, 4000);
    int kept = grown != NULL;
    for (uint32_t i = 0; kept && i < 100; i = i + 1) {
        kept = grown[i] == (uint8_t)(i * 3);
    }
    check("os: os_realloc keeps the bytes it held, in the internal arena",
          kept && radio_block_arena(grown) == RADIO_ARENA_INTERNAL);
    os_free(grown);
    os_free(zeroed);

    // Random numbers: the radio's generator, which a test replaces by a
    // script (the real one is the kernel's).
    scripted_calls = 0;
    radio_random_set_source(scripted);
    uint8_t buf[8];
    int rc = os_get_random(buf, sizeof buf);
    check("os: os_get_random draws the generator's words, in order",
          rc == 0 && buf[0] == (mutate == G_OS ? 0x01 : 0x00) && buf[1] == 0x01 && buf[2] == 0x02 &&
              buf[3] == 0x03 && buf[4] == 0x04 && buf[5] == 0x05 &&
              buf[6] == 0x06 && buf[7] == 0x07);
    unsigned long word = os_random();
    check("os: os_random is one word of it", word == 0x0b0a0908ul);
    radio_random_set_source(NULL);
    uint8_t first[16];
    uint8_t second[16];
    rc = os_get_random(first, sizeof first);
    int rc2 = os_get_random(second, sizeof second);
    check("os: and from the kernel's generator two draws differ",
          rc == 0 && rc2 == 0 && !same(first, second, sizeof first));

    // The clock: os_get_time is the radio's, as seconds and microseconds.
    uint64_t before = radio_now_us();
    struct os_time now;
    check("os: os_get_time answers 0", os_get_time(&now) == 0);
    uint64_t after = radio_now_us();
    uint64_t read = (uint64_t)now.sec * 1000000u + (uint64_t)now.usec;
    check("os: it is the radio's clock, microseconds below a million",
          now.usec >= 0 && now.usec < 1000000 && read >= (before / 1000000u) *
                                                           1000000u &&
              read <= after);
    // A sleep is at least what it was asked for, and a sleep of nothing
    // returns.
    os_sleep(0, 0);
    uint64_t slept_from = radio_now_us();
    os_sleep(0, 30000);
    check("os: os_sleep takes at least the time asked",
          radio_now_us() - slept_from >= 30000u);
    end_group("os");
}

// ---- The table's parse of an element ---------------------------------------

int radio_wpa_parse_wpa_ie(const u8 *wpa_ie, size_t wpa_ie_len,
                           wifi_wpa_ie_t *data);

// What the library calls (`wpa_funcs.wpa_parse_wpa_ie`), or, in the mutant,
// ESP-IDF's parse with no guard in front of it.
static int table_parse(const uint8_t *ie, size_t len, wifi_wpa_ie_t *out) {
    if (mutate == G_GUARD) {
        struct wpa_ie_data raw;
        return wpa_parse_wpa_ie(ie, len, &raw);
    }
    return radio_wpa_parse_wpa_ie(ie, len, out);
}

// Leaves 0xee in the stack below its caller, so a copy of a local that was
// never written shows it every time.
__attribute__((noinline)) static void dirty_stack(void) {
    volatile uint8_t filler[1024];
    for (uint32_t i = 0; i < sizeof filler; i = i + 1) {
        filler[i] = 0xee;
    }
}

static int zeroed(const uint8_t *bytes, size_t n) {
    for (size_t i = 0; i < n; i = i + 1) {
        if (bytes[i] != 0) {
            return 0;
        }
    }
    return 1;
}

// The supplicant's own init (esp_wpa_main.c), as far as the table: a table
// whose parse is ESP-IDF's, which reads `ie[2]` of an RSNXE whatever its
// length.
struct wpa_funcs *wpa_cb;

static int unguarded_parse(const u8 *ie, size_t len, wifi_wpa_ie_t *data) {
    struct wpa_ie_data parsed;
    (void)data;
    return wpa_parse_wpa_ie(ie, len, &parsed);
}

int esp_supplicant_init(void) {
    static struct wpa_funcs table;
    table.wpa_parse_wpa_ie = unguarded_parse;
    wpa_cb = &table;
    return 0;
}

int radio_supplicant_init(void);

static void guard_group(void) {
    // Each element sits in a buffer whose next byte is what an over-read finds:
    // 0x20 is the RSNXE capability bit of SAE's hash-to-element, and 0x44 the
    // WAPI element's id.
    wifi_wpa_ie_t out;
    uint8_t *raw = (uint8_t *)&out;
    // The data the caller hands over is junk; a refusal and the WAPI element
    // leave it cleared.
#define JUNK() for (uint32_t j = 0; j < sizeof out; j = j + 1) { raw[j] = 0xee; }
#define CLEARED() (zeroed(raw, sizeof out))
    static const uint8_t rsnxe_h2e[] = {0xf4, 0x00, 0x20, 0x20};
    if (mutate != G_GUARD) {
        JUNK();
        check("guard: no element at all is refused, and the data cleared",
              table_parse(NULL, 0, &out) == -1 && CLEARED());
    }
    static const uint8_t wapi_next[] = {0x44, 0x00};
    JUNK();
    check("guard: a zero-length element is refused, whatever follows it",
          table_parse(wapi_next, 0, &out) == -1 && CLEARED());
    int refused = 1;
    for (uint8_t pwe = 0; pwe < 2; pwe = pwe + 1) {
        sae_pwe_setting = pwe;
        JUNK();
        refused = refused && table_parse(rsnxe_h2e, 1, &out) == -1 && CLEARED();
    }
    check("guard: an RSNXE of one byte is refused", refused);
    refused = 1;
    for (uint8_t pwe = 0; pwe < 2; pwe = pwe + 1) {
        sae_pwe_setting = pwe;
        JUNK();
        refused = refused && table_parse(rsnxe_h2e, 2, &out) == -1 && CLEARED();
    }
    check("guard: an RSNXE of two bytes is refused", refused);
    // A whole RSNXE: with the capability the station wants at either setting,
    // and without it only where it is not required.
    static const uint8_t rsnxe_none[] = {0xf4, 0x01, 0x00};
    sae_pwe_setting = 0;
    int whole = table_parse(rsnxe_h2e, 3, &out) == 0 &&
                table_parse(rsnxe_none, 3, &out) == 0;
    sae_pwe_setting = 1;
    whole = whole && table_parse(rsnxe_h2e, 3, &out) == 0 &&
            table_parse(rsnxe_none, 3, &out) == -1;
    sae_pwe_setting = 0;
    check("guard: a whole RSNXE is read as ESP-IDF reads it", whole);
    // The WAPI element answers 0 with the caller's data cleared.
    JUNK();
    dirty_stack();
    check("guard: the WAPI element is 0 and clears the data",
          table_parse(wapi_next, 2, &out) == 0 && CLEARED());
    // An RSN element with one PMKID: the count is written, with the PMKID.
    static const uint8_t rsn_pmkid[] = {
        0x30, 0x26, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f,
        0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02, 0x00, 0x00, 0x01, 0x00,
        0xa0, 0xa1, 0xa2, 0xa3, 0xa4, 0xa5, 0xa6, 0xa7, 0xa8, 0xa9, 0xaa, 0xab,
        0xac, 0xad, 0xae, 0xaf,
    };
    JUNK();
    dirty_stack();
    int rc = table_parse(rsn_pmkid, sizeof rsn_pmkid, &out);
    check("guard: the PMKID count and the PMKID are written",
          rc == 0 && out.num_pmkid == 1 && out.pmkid == &rsn_pmkid[24]);
    // The library calls the member of the table the supplicant registered:
    // `radio_supplicant_init` puts the guard there, over what ESP-IDF's
    // `esp_supplicant_init` (here a stand-in that leaves ESP-IDF's unguarded
    // parse in it) made.
    check("guard: the table is made by esp_supplicant_init",
          radio_supplicant_init() == 0 && wpa_cb != NULL);
    check("guard: its parse is the guard",
          wpa_cb->wpa_parse_wpa_ie == radio_wpa_parse_wpa_ie);
    sae_pwe_setting = 1;
    JUNK();
    check("guard: called through the table, a one-byte RSNXE is refused",
          wpa_cb->wpa_parse_wpa_ie(rsnxe_h2e, 1, &out) == -1 && CLEARED());
    sae_pwe_setting = 0;
    end_group("guard");
}

int radio_supp_test(int mutation) {
    mutate = mutation;
    pbkdf2_group();
    prf_group();
    ptk_group();
    wrap_group();
    unwrap_group();
    hmac_group("hmac_sha1", G_HMAC_SHA1, 1);
    hmac_group("hmac_md5", G_HMAC_MD5, 0);
    mic_group();
    ie_group();
    os_group();
    guard_group();
    return total_failed == 0 ? 0 : 1;
}
