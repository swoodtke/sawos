// The Wi-Fi table's `_nvs_*` entries over RAM: a key-value store that never
// reaches flash, so the radio's configuration is lost with the process.
//
// The libraries reach NVS only through these entries, and the initialization
// the radio gives them is to carry `nvs_enable = 0` (`RADIO_NVS_ENABLE`), which
// keeps the Wi-Fi configuration out of it; the configuration struct is laid out
// with R5a's, and until then its zero is zero-fill. A library that opens a
// namespace is served, and told: the first open and the first write each print
// a line to the log ring.
//
// What the entries answer follows ESP-IDF v5.4.1's NVS API
// (components/nvs_flash/src/nvs_api.cpp, nvs_handle_simple.cpp, nvs_page.cpp
// and the codes of include/nvs.h), so a library sees the error it would see
// from the real store (a read finds an item by key and type, so a key too long
// to exist, an empty one nobody stored and a key stored as another type are all
// `NOT_FOUND`, and a write of a key over 15 characters is `KEY_TOO_LONG`);
// where the RAM store has a limit of its own, it answers
// the code the flash store gives for a full partition
// (`ESP_ERR_NVS_NOT_ENOUGH_SPACE`) or for a blob it cannot hold
// (`ESP_ERR_NVS_VALUE_TOO_LONG`).
//
// The store's state is guarded by the section. A blob's bytes are an internal
// allocation, made before the section is entered and given back after it is
// left.

#include <stddef.h>
#include <stdint.h>

#include "platform.h"
#include "radio.h"
#include "rtos.h"

// ESP-IDF's codes (components/nvs_flash/include/nvs.h:29-56, and esp_err.h).
#define ERR_INVALID_ARG 0x102
#define ERR_NVS_NOT_FOUND 0x1102
#define ERR_NVS_TYPE_MISMATCH 0x1103
#define ERR_NVS_READ_ONLY 0x1104
#define ERR_NVS_NOT_ENOUGH_SPACE 0x1105
#define ERR_NVS_INVALID_NAME 0x1106
#define ERR_NVS_INVALID_HANDLE 0x1107
#define ERR_NVS_KEY_TOO_LONG 0x1109
#define ERR_NVS_INVALID_LENGTH 0x110c
#define ERR_NVS_VALUE_TOO_LONG 0x110e

// `NVS_READONLY`.
#define MODE_READONLY 0u

// The key and namespace name lengths (`NVS_KEY_NAME_MAX_SIZE` less the NUL).
#define NAME_MAX_CHARS 15u

enum { TYPE_I8 = 1, TYPE_U8 = 2, TYPE_U16 = 3, TYPE_BLOB = 4 };

struct entry {
    uint8_t used;
    uint8_t type;
    uint8_t ns;
    char key[NAME_MAX_CHARS + 1];
    uint32_t scalar;
    uint8_t *blob;
    uint32_t length;
};

struct handle {
    uint32_t id;
    uint8_t ns;
    uint8_t readonly;
};

static char namespaces[RADIO_NVS_NAMESPACES][NAME_MAX_CHARS + 1];
static uint32_t namespace_count;
static struct entry entries[RADIO_NVS_ENTRIES];
static struct handle handles[RADIO_NVS_HANDLES];
// Handle numbers only grow, so a closed handle is never taken for a later one.
static uint32_t next_handle = 1;
static uint8_t told_open;
static uint8_t told_write;

static uint32_t length_of(const char *text) {
    uint32_t n = 0;
    while (text[n] != '\0') {
        n = n + 1;
    }
    return n;
}

static int same(const char *a, const char *b) {
    uint32_t i = 0;
    while (a[i] == b[i]) {
        if (a[i] == '\0') {
            return 1;
        }
        i = i + 1;
    }
    return 0;
}

static void set_name(char *to, const char *from) {
    uint32_t i = 0;
    for (; from[i] != '\0'; i = i + 1) {
        to[i] = from[i];
    }
    to[i] = '\0';
}

// ---- Handles and keys (all inside the section) ----------------------------

static struct handle *find_handle(uint32_t id) {
    for (uint32_t i = 0; i < RADIO_NVS_HANDLES; i = i + 1) {
        if (handles[i].id == id && id != 0) {
            return &handles[i];
        }
    }
    return NULL;
}

static struct entry *find_entry(uint8_t ns, const char *key) {
    for (uint32_t i = 0; i < RADIO_NVS_ENTRIES; i = i + 1) {
        if (entries[i].used && entries[i].ns == ns &&
            same(entries[i].key, key)) {
            return &entries[i];
        }
    }
    return NULL;
}

static struct entry *free_entry(void) {
    for (uint32_t i = 0; i < RADIO_NVS_ENTRIES; i = i + 1) {
        if (!entries[i].used) {
            return &entries[i];
        }
    }
    return NULL;
}

enum { READING = 0, WRITING = 1, ERASING = 2 };

// The state a call that names `id` and `key` needs checked first: the handle
// and, for a write or an erase, that it may write, and the key's length: too
// long to store is `KEY_TOO_LONG` for a write, and for a read or an erase a key
// that is not there. Answers 0 with `*out` the handle, or the code.
static int check(uint32_t id, const char *key, int mode, struct handle **out) {
    struct handle *h = find_handle(id);
    if (h == NULL) {
        return ERR_NVS_INVALID_HANDLE;
    }
    if (mode != READING && h->readonly) {
        return ERR_NVS_READ_ONLY;
    }
    if (key == NULL) {
        return ERR_INVALID_ARG;
    }
    if (length_of(key) > NAME_MAX_CHARS) {
        return mode == WRITING ? ERR_NVS_KEY_TOO_LONG : ERR_NVS_NOT_FOUND;
    }
    *out = h;
    return 0;
}

// ---- The entries ----------------------------------------------------------

int radio_wifi_nvs_open(const char *name, unsigned int mode,
                        uint32_t *out_handle) {
    RADIO_ENTRY();
    if (name == NULL || out_handle == NULL) {
        return ERR_INVALID_ARG;
    }
    uint32_t n = length_of(name);
    if (n == 0 || n > NAME_MAX_CHARS) {
        return ERR_NVS_INVALID_NAME;
    }
    radio_cs_enter();
    int found = -1;
    for (uint32_t i = 0; i < namespace_count; i = i + 1) {
        if (same(namespaces[i], name)) {
            found = (int)i;
        }
    }
    int code = 0;
    if (found < 0 && mode == MODE_READONLY) {
        code = ERR_NVS_NOT_FOUND;
    } else if (found < 0 && namespace_count == RADIO_NVS_NAMESPACES) {
        code = ERR_NVS_NOT_ENOUGH_SPACE;
    }
    struct handle *slot = NULL;
    if (code == 0) {
        for (uint32_t i = 0; i < RADIO_NVS_HANDLES; i = i + 1) {
            if (handles[i].id == 0) {
                slot = &handles[i];
                break;
            }
        }
        if (slot == NULL) {
            code = ERR_NVS_NOT_ENOUGH_SPACE;
        }
    }
    int first = 0;
    if (code == 0) {
        if (found < 0) {
            found = (int)namespace_count;
            set_name(namespaces[namespace_count], name);
            namespace_count = namespace_count + 1;
        }
        slot->id = next_handle;
        slot->ns = (uint8_t)found;
        slot->readonly = mode == MODE_READONLY;
        *out_handle = next_handle;
        next_handle = next_handle + 1;
        first = !told_open;
        told_open = 1;
    }
    radio_cs_leave();
    if (first) {
        radio_logf("radio: nvs: namespace %s opened; the store is RAM and "
                   "nothing reaches flash (nvs_enable is %d)",
                   name, RADIO_NVS_ENABLE);
    }
    return code;
}

void radio_wifi_nvs_close(uint32_t id) {
    RADIO_ENTRY();
    radio_cs_enter();
    struct handle *h = find_handle(id);
    if (h != NULL) {
        h->id = 0;
    }
    radio_cs_leave();
}

int radio_wifi_nvs_commit(uint32_t id) {
    RADIO_ENTRY();
    radio_cs_enter();
    struct handle *h = find_handle(id);
    radio_cs_leave();
    return h == NULL ? ERR_NVS_INVALID_HANDLE : 0;
}

static void tell_first_write(const char *key) {
    radio_cs_enter();
    int first = !told_write;
    told_write = 1;
    radio_cs_leave();
    if (first) {
        radio_logf("radio: nvs: first write, %s, kept in RAM only", key);
    }
}

// Store a scalar of `type` under `key`, replacing whatever the key held.
static int set_scalar(uint32_t id, const char *key, uint8_t type,
                      uint32_t value) {
    radio_cs_enter();
    struct handle *h;
    int code = check(id, key, WRITING, &h);
    uint8_t *old = NULL;
    if (code == 0) {
        struct entry *e = find_entry(h->ns, key);
        if (e == NULL) {
            e = free_entry();
            if (e == NULL) {
                code = ERR_NVS_NOT_ENOUGH_SPACE;
            } else {
                e->used = 1;
                e->ns = h->ns;
                set_name(e->key, key);
            }
        }
        if (code == 0) {
            old = e->blob;
            e->blob = NULL;
            e->length = 0;
            e->type = type;
            e->scalar = value;
        }
    }
    radio_cs_leave();
    radio_free(old);
    if (code == 0) {
        tell_first_write(key);
    }
    return code;
}

// Read the scalar of `type` under `key` into `*value`.
static int get_scalar(uint32_t id, const char *key, uint8_t type,
                      uint32_t *value) {
    radio_cs_enter();
    struct handle *h;
    int code = check(id, key, READING, &h);
    if (code == 0) {
        struct entry *e = find_entry(h->ns, key);
        if (e == NULL || e->type != type) {
            code = ERR_NVS_NOT_FOUND;
        } else {
            *value = e->scalar;
        }
    }
    radio_cs_leave();
    return code;
}

int radio_wifi_nvs_set_i8(uint32_t id, const char *key, int8_t value) {
    RADIO_ENTRY();
    return set_scalar(id, key, TYPE_I8, (uint32_t)(uint8_t)value);
}

int radio_wifi_nvs_get_i8(uint32_t id, const char *key, int8_t *out) {
    RADIO_ENTRY();
    uint32_t value = 0;
    int code = out == NULL ? ERR_INVALID_ARG
                           : get_scalar(id, key, TYPE_I8, &value);
    if (code == 0) {
        *out = (int8_t)(uint8_t)value;
    }
    return code;
}

int radio_wifi_nvs_set_u8(uint32_t id, const char *key, uint8_t value) {
    RADIO_ENTRY();
    return set_scalar(id, key, TYPE_U8, value);
}

int radio_wifi_nvs_get_u8(uint32_t id, const char *key, uint8_t *out) {
    RADIO_ENTRY();
    uint32_t value = 0;
    int code = out == NULL ? ERR_INVALID_ARG
                           : get_scalar(id, key, TYPE_U8, &value);
    if (code == 0) {
        *out = (uint8_t)value;
    }
    return code;
}

int radio_wifi_nvs_set_u16(uint32_t id, const char *key, uint16_t value) {
    RADIO_ENTRY();
    return set_scalar(id, key, TYPE_U16, value);
}

int radio_wifi_nvs_get_u16(uint32_t id, const char *key, uint16_t *out) {
    RADIO_ENTRY();
    uint32_t value = 0;
    int code = out == NULL ? ERR_INVALID_ARG
                           : get_scalar(id, key, TYPE_U16, &value);
    if (code == 0) {
        *out = (uint16_t)value;
    }
    return code;
}

int radio_wifi_nvs_set_blob(uint32_t id, const char *key, const void *value,
                            size_t length) {
    RADIO_ENTRY();
    if (value == NULL) {
        return ERR_INVALID_ARG;
    }
    if (length > RADIO_NVS_BLOB_MAX) {
        return ERR_NVS_VALUE_TOO_LONG;
    }
    // The checks that need the handle come first, so a bad handle is the
    // answer before any allocation is made for it.
    radio_cs_enter();
    struct handle *h;
    int code = check(id, key, WRITING, &h);
    radio_cs_leave();
    if (code != 0) {
        return code;
    }
    uint8_t *copy = NULL;
    if (length != 0) {
        copy = radio_malloc_internal(length);
        if (copy == NULL) {
            return ERR_NVS_NOT_ENOUGH_SPACE;
        }
        const uint8_t *from = value;
        for (size_t i = 0; i < length; i = i + 1) {
            copy[i] = from[i];
        }
    }
    uint8_t *old = NULL;
    radio_cs_enter();
    code = check(id, key, WRITING, &h);
    if (code == 0) {
        struct entry *e = find_entry(h->ns, key);
        if (e == NULL) {
            e = free_entry();
            if (e == NULL) {
                code = ERR_NVS_NOT_ENOUGH_SPACE;
            } else {
                e->used = 1;
                e->ns = h->ns;
                set_name(e->key, key);
            }
        }
        if (code == 0) {
            old = e->blob;
            e->blob = copy;
            e->length = (uint32_t)length;
            e->type = TYPE_BLOB;
            e->scalar = 0;
        }
    }
    radio_cs_leave();
    if (code != 0) {
        radio_free(copy);
        return code;
    }
    radio_free(old);
    tell_first_write(key);
    return 0;
}

int radio_wifi_nvs_get_blob(uint32_t id, const char *key, void *out,
                            size_t *length) {
    RADIO_ENTRY();
    radio_cs_enter();
    struct handle *h;
    int code = check(id, key, READING, &h);
    if (code == 0) {
        struct entry *e = find_entry(h->ns, key);
        if (e == NULL || e->type != TYPE_BLOB) {
            code = ERR_NVS_NOT_FOUND;
        } else if (length == NULL) {
            code = ERR_NVS_INVALID_LENGTH;
        } else if (out == NULL) {
            *length = e->length;
        } else if (*length < e->length) {
            *length = e->length;
            code = ERR_NVS_INVALID_LENGTH;
        } else {
            uint8_t *to = out;
            for (uint32_t i = 0; i < e->length; i = i + 1) {
                to[i] = e->blob[i];
            }
            *length = e->length;
        }
    }
    radio_cs_leave();
    return code;
}

int radio_wifi_nvs_erase_key(uint32_t id, const char *key) {
    RADIO_ENTRY();
    radio_cs_enter();
    struct handle *h;
    int code = check(id, key, ERASING, &h);
    uint8_t *old = NULL;
    if (code == 0) {
        struct entry *e = find_entry(h->ns, key);
        if (e == NULL) {
            code = ERR_NVS_NOT_FOUND;
        } else {
            old = e->blob;
            e->blob = NULL;
            e->used = 0;
            e->length = 0;
        }
    }
    radio_cs_leave();
    radio_free(old);
    return code;
}
