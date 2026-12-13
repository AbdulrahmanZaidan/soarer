/* Mica core runtime: memory, strings, collections, errors and I/O. */
#include "mica_rt.h"

#include <ctype.h>
#include <dlfcn.h>
#include <errno.h>
#include <execinfo.h>
#include <math.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

_Thread_local void *mica_err = NULL;

/* provided by generated code (prelude `Error` object) */
extern void *mica_make_error(MicaStr *msg);
extern MicaStr *mica_error_text(void *err);

static int g_argc;
static char **g_argv;

/* ------------------------------------------------------------------ memory */
/* MICA_LEAKCHECK=1 counts live reference-counted objects and reports them at exit */
static int g_leakcheck;
static int64_t g_live;

static void leak_report(void) {
    fflush(stdout);
    fprintf(stderr, "mica leakcheck: %lld reference-counted object(s) still alive at exit\n", (long long)g_live);
}

void *mica_alloc(int64_t size, mica_drop_fn drop) {
    MicaHdr *h = (MicaHdr *)calloc(1, (size_t)size);
    if (!h) mica_panic("out of memory", NULL);
    if (g_leakcheck) __atomic_fetch_add(&g_live, 1, __ATOMIC_RELAXED);
    h->rc = 1;
    h->drop = drop;
    return h;
}

void mica_retain(void *p) {
    if (!p) return;
    MicaHdr *h = (MicaHdr *)p;
    if (h->rc < 0) return;
    __atomic_fetch_add(&h->rc, 1, __ATOMIC_RELAXED);
}

void mica_release(void *p) {
    if (!p) return;
    MicaHdr *h = (MicaHdr *)p;
    if (h->rc < 0) return;
    if (__atomic_fetch_sub(&h->rc, 1, __ATOMIC_ACQ_REL) == 1) {
        if (h->drop) h->drop(p);
        if (g_leakcheck) __atomic_fetch_sub(&g_live, 1, __ATOMIC_RELAXED);
        free(p);
    }
}

void mica_drop_ptr_elem(void *slot) { mica_release(*(void **)slot); }
void mica_retain_ptr_elem(void *slot) { mica_retain(*(void **)slot); }

void *mica_raw_alloc(int64_t size) {
    void *p = calloc(1, (size_t)(size > 0 ? size : 1));
    if (!p) mica_panic("out of memory in alloc", NULL);
    return p;
}
void mica_raw_free(void *p) { free(p); }
void *mica_raw_realloc(void *p, int64_t size) { return realloc(p, (size_t)size); }
void mica_memcpy(void *d, const void *s, int64_t n) { memmove(d, s, (size_t)n); }
void mica_memset(void *d, int64_t v, int64_t n) { memset(d, (int)v, (size_t)n); }
void *mica_aligned_alloc(int64_t size, int64_t align) {
    void *p = NULL;
    if (align < (int64_t)sizeof(void *)) align = sizeof(void *);
    if (posix_memalign(&p, (size_t)align, (size_t)size) != 0) mica_panic("out of memory in aligned alloc", NULL);
    memset(p, 0, (size_t)size);
    return p;
}

/* ------------------------------------------------------------------ panics */
/* Turn a generated symbol such as `Player.move#12.cold.1` into `Player.move`. */
static void pretty_name(const char *s, char *out, size_t sz) {
    if (strncmp(s, "top.", 4) == 0) {
        if (strcmp(s + 4, "main") == 0 || strncmp(s + 4, "main.", 5) == 0) snprintf(out, sz, "<top level>");
        else snprintf(out, sz, "<module %s>", s + 4);
        char *c = strstr(out, ".cold");
        if (c) { c[0] = '>'; c[1] = 0; }
        return;
    }
    size_t n = 0;
    for (; s[n] && s[n] != '#' && n + 1 < sz; n++) out[n] = s[n];
    out[n] = 0;
    char *c = strstr(out, ".cold.");
    if (c) *c = 0;
}

static void print_trace(void) {
    if (getenv("MICA_NO_TRACE")) return;
    void *frames[64];
    int n = backtrace(frames, 64);
    int shown = 0;
    char last[256] = "";
    fprintf(stderr, "stack trace (most recent call first):\n");
    for (int i = 1; i < n && shown < 20; i++) {
        Dl_info info;
        /* return addresses point after the call; step back into the calling function */
        if (dladdr((char *)frames[i] - 1, &info) && info.dli_sname) {
            const char *s = info.dli_sname;
            if (strncmp(s, "mica_", 5) == 0 || strncmp(s, "drop.", 5) == 0 || strcmp(s, "start") == 0) continue;
            if (strcmp(s, "main") == 0) break;
            char name[256];
            pretty_name(s, name, sizeof name);
            if (strcmp(name, last) == 0) continue;
            snprintf(last, sizeof last, "%s", name);
            fprintf(stderr, "  at %s\n", name);
            shown++;
        }
    }
    if (!shown) fprintf(stderr, "  (build in debug mode for a stack trace)\n");
}

void mica_panic(const char *msg, const char *loc) {
    fflush(stdout);
    fprintf(stderr, "\npanic: %s\n", msg);
    if (loc) fprintf(stderr, "  --> %s\n", loc);
    print_trace();
    exit(101);
}

void mica_panic_str(MicaStr *msg, const char *loc) { mica_panic(msg ? msg->data : "(null)", loc); }

void mica_panic_index(int64_t i, int64_t len, const char *loc) {
    char buf[160];
    snprintf(buf, sizeof buf, "index %lld is out of bounds (length is %lld)", (long long)i, (long long)len);
    mica_panic(buf, loc);
}

void mica_panic_div(const char *loc) { mica_panic("division by zero", loc); }
void mica_panic_overflow(const char *loc) { mica_panic("integer overflow", loc); }
void mica_panic_unwrap(const char *loc) { mica_panic("value is empty", loc); }
void mica_panic_assert(MicaStr *msg, const char *loc) {
    char buf[512];
    snprintf(buf, sizeof buf, "assertion failed%s%s", msg ? ": " : "", msg ? msg->data : "");
    mica_panic(buf, loc);
}
void mica_panic_key(const char *loc) { mica_panic("key not found in map (use .get(key) for an optional result)", loc); }

void mica_set_error(const char *msg) {
    MicaStr *s = mica_str_new(msg, (int64_t)strlen(msg));
    void *e = mica_make_error(s);
    mica_release(s);
    if (mica_err) mica_release(mica_err);
    mica_err = e;
}

void mica_set_error_obj(void *e) {
    if (mica_err) mica_release(mica_err);
    mica_err = e;
}

void mica_discard_error(void) {
    if (mica_err) { mica_release(mica_err); mica_err = NULL; }
}

/* vtable layout: { i64 id, vtable *parent, MicaStr *name, fn slots[] } */
typedef struct MicaVT { int64_t id; struct MicaVT *parent; void *name; } MicaVT;
bool mica_vt_is(void *vt, void *target) {
    for (MicaVT *v = (MicaVT *)vt; v; v = v->parent)
        if (v == target) return true;
    return false;
}

void *mica_take_error(void) {
    void *e = mica_err;
    mica_err = NULL;
    return e;
}

void mica_uncaught(void *err) {
    fflush(stdout);
    MicaStr *t = err ? mica_error_text(err) : NULL;
    fprintf(stderr, "\nerror: %s\n", t ? t->data : "unknown error");
    fprintf(stderr, "  (this error was not handled; wrap the code in `attempt ... recover err ... end`)\n");
    exit(1);
}

void mica_init(int argc, char **argv) {
    g_argc = argc;
    g_argv = argv;
    setvbuf(stdout, NULL, _IOFBF, 1 << 16);
    const char *lc = getenv("MICA_LEAKCHECK");
    if (lc && *lc && *lc != '0') {
        g_leakcheck = 1;
        atexit(leak_report);
    }
}

void mica_exit(int64_t code) {
    fflush(stdout);
    exit((int)code);
}

/* ------------------------------------------------------------------ strings */
MicaStr *mica_str_new(const char *data, int64_t len) {
    MicaStr *s = (MicaStr *)mica_alloc((int64_t)sizeof(MicaStr) + len + 1, NULL);
    s->len = len;
    if (len) memcpy(s->data, data, (size_t)len);
    s->data[len] = 0;
    return s;
}

static MicaStr *str_alloc(int64_t len) {
    MicaStr *s = (MicaStr *)mica_alloc((int64_t)sizeof(MicaStr) + len + 1, NULL);
    s->len = len;
    s->data[len] = 0;
    return s;
}

MicaStr *mica_str_from_cstr(const char *c) {
    if (!c) return str_alloc(0);
    return mica_str_new(c, (int64_t)strlen(c));
}

MicaStr *mica_str_concat(MicaStr *a, MicaStr *b) {
    MicaStr *s = str_alloc(a->len + b->len);
    memcpy(s->data, a->data, (size_t)a->len);
    memcpy(s->data + a->len, b->data, (size_t)b->len);
    return s;
}

/* Join a list of strings with a separator in one allocation. */
MicaStr *mica_str_join(MicaList *l, MicaStr *sep) {
    MicaStr **items = (MicaStr **)l->data;
    int64_t total = 0;
    for (int64_t i = 0; i < l->len; i++) total += items[i]->len;
    if (l->len > 1) total += sep->len * (l->len - 1);
    MicaStr *s = str_alloc(total);
    char *p = s->data;
    for (int64_t i = 0; i < l->len; i++) {
        if (i) { memcpy(p, sep->data, (size_t)sep->len); p += sep->len; }
        memcpy(p, items[i]->data, (size_t)items[i]->len);
        p += items[i]->len;
    }
    return s;
}

bool mica_str_eq(MicaStr *a, MicaStr *b) {
    if (a == b) return true;
    return a->len == b->len && memcmp(a->data, b->data, (size_t)a->len) == 0;
}

int64_t mica_str_cmp(MicaStr *a, MicaStr *b) {
    int64_t n = a->len < b->len ? a->len : b->len;
    int c = memcmp(a->data, b->data, (size_t)n);
    if (c) return c < 0 ? -1 : 1;
    return a->len < b->len ? -1 : (a->len > b->len ? 1 : 0);
}

uint64_t mica_hash_bytes(const void *p, int64_t n) {
    const unsigned char *b = (const unsigned char *)p;
    uint64_t h = 1469598103934665603ULL;
    for (int64_t i = 0; i < n; i++) {
        h ^= b[i];
        h *= 1099511628211ULL;
    }
    h ^= h >> 29;
    h *= 0xbf58476d1ce4e5b9ULL;
    h ^= h >> 32;
    return h;
}

uint64_t mica_str_hash(MicaStr *s) { return mica_hash_bytes(s->data, s->len); }

uint8_t mica_str_byte(MicaStr *s, int64_t i, const char *loc) {
    if ((uint64_t)i >= (uint64_t)s->len) mica_panic_index(i, s->len, loc);
    return (uint8_t)s->data[i];
}

MicaStr *mica_str_slice(MicaStr *s, int64_t lo, int64_t hi, const char *loc) {
    if (lo < 0 || hi > s->len || lo > hi) {
        char buf[160];
        snprintf(buf, sizeof buf, "text slice %lld..<%lld is out of bounds (length is %lld)", (long long)lo,
                 (long long)hi, (long long)s->len);
        mica_panic(buf, loc);
    }
    return mica_str_new(s->data + lo, hi - lo);
}

MicaStr *mica_str_upper(MicaStr *s) {
    MicaStr *r = mica_str_new(s->data, s->len);
    for (int64_t i = 0; i < r->len; i++) r->data[i] = (char)toupper((unsigned char)r->data[i]);
    return r;
}
MicaStr *mica_str_lower(MicaStr *s) {
    MicaStr *r = mica_str_new(s->data, s->len);
    for (int64_t i = 0; i < r->len; i++) r->data[i] = (char)tolower((unsigned char)r->data[i]);
    return r;
}
static MicaStr *trim_impl(MicaStr *s, int left, int right) {
    int64_t a = 0, b = s->len;
    if (left) while (a < b && isspace((unsigned char)s->data[a])) a++;
    if (right) while (b > a && isspace((unsigned char)s->data[b - 1])) b--;
    return mica_str_new(s->data + a, b - a);
}
MicaStr *mica_str_trim(MicaStr *s) { return trim_impl(s, 1, 1); }
MicaStr *mica_str_trimStart(MicaStr *s) { return trim_impl(s, 1, 0); }
MicaStr *mica_str_trimEnd(MicaStr *s) { return trim_impl(s, 0, 1); }

static int64_t find_impl(MicaStr *s, const char *needle, int64_t n, int64_t from) {
    if (n == 0) return from <= s->len ? from : -1;
    for (int64_t i = from; i + n <= s->len; i++)
        if (s->data[i] == needle[0] && memcmp(s->data + i, needle, (size_t)n) == 0) return i;
    return -1;
}
int64_t mica_str_find(MicaStr *s, MicaStr *t) { return find_impl(s, t->data, t->len, 0); }
bool mica_str_contains(MicaStr *s, MicaStr *t) { return find_impl(s, t->data, t->len, 0) >= 0; }
bool mica_str_contains_char(MicaStr *s, int32_t c) {
    char buf[4];
    int n;
    if (c < 0x80) { buf[0] = (char)c; n = 1; }
    else if (c < 0x800) { buf[0] = (char)(0xC0 | (c >> 6)); buf[1] = (char)(0x80 | (c & 63)); n = 2; }
    else if (c < 0x10000) { buf[0] = (char)(0xE0 | (c >> 12)); buf[1] = (char)(0x80 | ((c >> 6) & 63)); buf[2] = (char)(0x80 | (c & 63)); n = 3; }
    else { buf[0] = (char)(0xF0 | (c >> 18)); buf[1] = (char)(0x80 | ((c >> 12) & 63)); buf[2] = (char)(0x80 | ((c >> 6) & 63)); buf[3] = (char)(0x80 | (c & 63)); n = 4; }
    return find_impl(s, buf, n, 0) >= 0;
}
bool mica_str_startsWith(MicaStr *s, MicaStr *t) { return t->len <= s->len && memcmp(s->data, t->data, (size_t)t->len) == 0; }
bool mica_str_endsWith(MicaStr *s, MicaStr *t) {
    return t->len <= s->len && memcmp(s->data + s->len - t->len, t->data, (size_t)t->len) == 0;
}

MicaStr *mica_str_replace(MicaStr *s, MicaStr *a, MicaStr *b) {
    if (a->len == 0) return mica_str_new(s->data, s->len);
    MicaSB sb;
    mica_sb_init(&sb);
    int64_t i = 0;
    for (;;) {
        int64_t j = find_impl(s, a->data, a->len, i);
        if (j < 0) break;
        mica_sb_cstr(&sb, s->data + i, j - i);
        mica_sb_cstr(&sb, b->data, b->len);
        i = j + a->len;
    }
    mica_sb_cstr(&sb, s->data + i, s->len - i);
    return mica_sb_finish(&sb);
}

MicaList *mica_str_split(MicaStr *s, MicaStr *sep) {
    MicaList *l = mica_list_new(sizeof(void *), mica_drop_ptr_elem, 4);
    int64_t i = 0;
    if (sep->len == 0) {
        for (int64_t k = 0; k < s->len; k++) {
            MicaStr *p = mica_str_new(s->data + k, 1);
            mica_list_push(l, &p);
        }
        return l;
    }
    for (;;) {
        int64_t j = find_impl(s, sep->data, sep->len, i);
        int64_t end = j < 0 ? s->len : j;
        MicaStr *p = mica_str_new(s->data + i, end - i);
        mica_list_push(l, &p);
        if (j < 0) break;
        i = j + sep->len;
    }
    return l;
}

MicaList *mica_str_lines(MicaStr *s) {
    MicaList *l = mica_list_new(sizeof(void *), mica_drop_ptr_elem, 4);
    int64_t i = 0;
    while (i < s->len) {
        int64_t j = i;
        while (j < s->len && s->data[j] != '\n') j++;
        int64_t end = j;
        if (end > i && s->data[end - 1] == '\r') end--;
        MicaStr *p = mica_str_new(s->data + i, end - i);
        mica_list_push(l, &p);
        i = j + 1;
    }
    return l;
}

MicaStr *mica_str_repeat(MicaStr *s, int64_t n) {
    if (n <= 0) return str_alloc(0);
    MicaStr *r = str_alloc(s->len * n);
    for (int64_t i = 0; i < n; i++) memcpy(r->data + i * s->len, s->data, (size_t)s->len);
    return r;
}

MicaStr *mica_str_reverse(MicaStr *s) {
    MicaStr *r = str_alloc(s->len);
    for (int64_t i = 0; i < s->len; i++) r->data[i] = s->data[s->len - 1 - i];
    return r;
}

static MicaStr *pad_impl(MicaStr *s, int64_t w, int left) {
    if (s->len >= w) return mica_str_new(s->data, s->len);
    MicaStr *r = str_alloc(w);
    int64_t pad = w - s->len;
    if (left) { memset(r->data, ' ', (size_t)pad); memcpy(r->data + pad, s->data, (size_t)s->len); }
    else { memcpy(r->data, s->data, (size_t)s->len); memset(r->data + s->len, ' ', (size_t)pad); }
    return r;
}
MicaStr *mica_str_padLeft(MicaStr *s, int64_t w) { return pad_impl(s, w, 1); }
MicaStr *mica_str_padRight(MicaStr *s, int64_t w) { return pad_impl(s, w, 0); }

/* UTF-8 decoding: returns code point, advances *i */
int32_t mica_utf8_next(MicaStr *s, int64_t *i) {
    const unsigned char *d = (const unsigned char *)s->data;
    int64_t k = *i;
    unsigned c = d[k];
    int32_t cp;
    int n;
    if (c < 0x80) { cp = (int32_t)c; n = 1; }
    else if ((c >> 5) == 6 && k + 1 < s->len) { cp = (int32_t)(((c & 31) << 6) | (d[k + 1] & 63)); n = 2; }
    else if ((c >> 4) == 14 && k + 2 < s->len) { cp = (int32_t)(((c & 15) << 12) | ((d[k + 1] & 63) << 6) | (d[k + 2] & 63)); n = 3; }
    else if ((c >> 3) == 30 && k + 3 < s->len) { cp = (int32_t)(((c & 7) << 18) | ((d[k + 1] & 63) << 12) | ((d[k + 2] & 63) << 6) | (d[k + 3] & 63)); n = 4; }
    else { cp = 0xFFFD; n = 1; }
    *i = k + n;
    return cp;
}

int64_t mica_str_charCount(MicaStr *s) {
    int64_t n = 0;
    for (int64_t i = 0; i < s->len; i++)
        if (((unsigned char)s->data[i] & 0xC0) != 0x80) n++;
    return n;
}

MicaList *mica_str_chars(MicaStr *s) {
    MicaList *l = mica_list_new(4, NULL, s->len);
    int64_t i = 0;
    while (i < s->len) {
        int32_t c = mica_utf8_next(s, &i);
        mica_list_push(l, &c);
    }
    return l;
}

MicaList *mica_str_bytes(MicaStr *s) {
    MicaList *l = mica_list_new(1, NULL, s->len);
    for (int64_t i = 0; i < s->len; i++) mica_list_push(l, &s->data[i]);
    return l;
}

MicaStr *mica_str_from_char(int32_t c) {
    MicaSB sb;
    mica_sb_init(&sb);
    mica_sb_char(&sb, c);
    return mica_sb_finish(&sb);
}

MicaStr *mica_str_from_bytes(MicaList *l) { return mica_str_new(l->data, l->len); }

int64_t mica_str_toInt(MicaStr *s) {
    const char *p = s->data;
    while (isspace((unsigned char)*p)) p++;
    if (!*p) { mica_set_error("cannot convert empty text to a number"); return 0; }
    char *end;
    errno = 0;
    long long v = strtoll(p, &end, 10);
    while (isspace((unsigned char)*end)) end++;
    if (*end || errno) {
        char buf[300];
        snprintf(buf, sizeof buf, "cannot convert \"%.200s\" to an integer", s->data);
        mica_set_error(buf);
        return 0;
    }
    return v;
}

double mica_str_toFloat(MicaStr *s) {
    const char *p = s->data;
    while (isspace((unsigned char)*p)) p++;
    char *end;
    double v = strtod(p, &end);
    while (isspace((unsigned char)*end)) end++;
    if (*end || end == p) {
        char buf[300];
        snprintf(buf, sizeof buf, "cannot convert \"%.200s\" to a number", s->data);
        mica_set_error(buf);
        return 0;
    }
    return v;
}

const char *mica_str_cstr(MicaStr *s) { return s ? s->data : ""; }

/* ------------------------------------------------------------------ string builder */
void mica_sb_init(MicaSB *sb) {
    sb->cap = 64;
    sb->len = 0;
    sb->buf = (char *)malloc((size_t)sb->cap);
}

static void sb_grow(MicaSB *sb, int64_t extra) {
    if (sb->len + extra + 1 <= sb->cap) return;
    while (sb->len + extra + 1 > sb->cap) sb->cap *= 2;
    sb->buf = (char *)realloc(sb->buf, (size_t)sb->cap);
}

void mica_sb_cstr(MicaSB *sb, const char *s, int64_t n) {
    sb_grow(sb, n);
    memcpy(sb->buf + sb->len, s, (size_t)n);
    sb->len += n;
}

void mica_sb_str(MicaSB *sb, MicaStr *s) { mica_sb_cstr(sb, s->data, s->len); }

void mica_sb_str_quoted(MicaSB *sb, MicaStr *s) {
    mica_sb_cstr(sb, "\"", 1);
    for (int64_t i = 0; i < s->len; i++) {
        char c = s->data[i];
        if (c == '"') mica_sb_cstr(sb, "\\\"", 2);
        else if (c == '\\') mica_sb_cstr(sb, "\\\\", 2);
        else if (c == '\n') mica_sb_cstr(sb, "\\n", 2);
        else if (c == '\t') mica_sb_cstr(sb, "\\t", 2);
        else mica_sb_cstr(sb, &c, 1);
    }
    mica_sb_cstr(sb, "\"", 1);
}

void mica_sb_i64(MicaSB *sb, int64_t v) {
    char buf[32];
    int n = snprintf(buf, sizeof buf, "%lld", (long long)v);
    mica_sb_cstr(sb, buf, n);
}

void mica_sb_u64(MicaSB *sb, uint64_t v) {
    char buf[32];
    int n = snprintf(buf, sizeof buf, "%llu", (unsigned long long)v);
    mica_sb_cstr(sb, buf, n);
}

static int fmt_double(char *buf, size_t sz, double v, int maxprec) {
    if (isnan(v)) return snprintf(buf, sz, "nan");
    if (isinf(v)) return snprintf(buf, sz, v < 0 ? "-inf" : "inf");
    int n = 0;
    for (int p = 1; p <= maxprec; p++) {
        n = snprintf(buf, sz, "%.*g", p, v);
        if (maxprec <= 9 ? (float)strtod(buf, NULL) == (float)v : strtod(buf, NULL) == v) {
            /* like Python: plain notation for exponents in [-5, 16) */
            char *e = strchr(buf, 'e');
            if (e) {
                int ex = atoi(e + 1);
                if (ex >= -5 && ex < 16) {
                    int dec = p - 1 - ex;
                    if (dec < 0) dec = 0;
                    n = snprintf(buf, sz, "%.*f", dec, v);
                }
            }
            break;
        }
    }
    int has = 0;
    for (int i = 0; i < n; i++)
        if (buf[i] == '.' || buf[i] == 'e' || buf[i] == 'n' || buf[i] == 'i') has = 1;
    if (!has) { buf[n++] = '.'; buf[n++] = '0'; buf[n] = 0; }
    return n;
}

void mica_sb_f64(MicaSB *sb, double v) {
    char buf[64];
    int n = fmt_double(buf, sizeof buf, v, 17);
    mica_sb_cstr(sb, buf, n);
}

void mica_sb_f32(MicaSB *sb, float v) {
    char buf[64];
    int n = fmt_double(buf, sizeof buf, (double)v, 9);
    mica_sb_cstr(sb, buf, n);
}

void mica_sb_char(MicaSB *sb, int32_t c) {
    char b[4];
    int n;
    uint32_t u = (uint32_t)c;
    if (u < 0x80) { b[0] = (char)u; n = 1; }
    else if (u < 0x800) { b[0] = (char)(0xC0 | (u >> 6)); b[1] = (char)(0x80 | (u & 63)); n = 2; }
    else if (u < 0x10000) { b[0] = (char)(0xE0 | (u >> 12)); b[1] = (char)(0x80 | ((u >> 6) & 63)); b[2] = (char)(0x80 | (u & 63)); n = 3; }
    else { b[0] = (char)(0xF0 | (u >> 18)); b[1] = (char)(0x80 | ((u >> 12) & 63)); b[2] = (char)(0x80 | ((u >> 6) & 63)); b[3] = (char)(0x80 | (u & 63)); n = 4; }
    mica_sb_cstr(sb, b, n);
}

void mica_sb_char_quoted(MicaSB *sb, int32_t c) {
    mica_sb_cstr(sb, "'", 1);
    if (c == '\n') mica_sb_cstr(sb, "\\n", 2);
    else if (c == '\'') mica_sb_cstr(sb, "\\'", 2);
    else mica_sb_char(sb, c);
    mica_sb_cstr(sb, "'", 1);
}

void mica_sb_bool(MicaSB *sb, bool b) {
    if (b) mica_sb_cstr(sb, "true", 4);
    else mica_sb_cstr(sb, "false", 5);
}

void mica_sb_ptr(MicaSB *sb, void *p) {
    char buf[32];
    int n = snprintf(buf, sizeof buf, "%p", p);
    mica_sb_cstr(sb, buf, n);
}

MicaStr *mica_sb_finish(MicaSB *sb) {
    MicaStr *s = mica_str_new(sb->buf, sb->len);
    free(sb->buf);
    sb->buf = NULL;
    return s;
}

void mica_sb_println(MicaSB *sb) {
    sb_grow(sb, 1);
    sb->buf[sb->len++] = '\n';
    fwrite(sb->buf, 1, (size_t)sb->len, stdout);
    free(sb->buf);
    sb->buf = NULL;
}

void mica_print_cstr(const char *s, int64_t n) {
    fwrite(s, 1, (size_t)n, stdout);
    fputc('\n', stdout);
}

void mica_write_str(MicaStr *s) { fwrite(s->data, 1, (size_t)s->len, stdout); }
void mica_flush(void) { fflush(stdout); }

/* ------------------------------------------------------------------ input */
MicaStr *mica_read_line(MicaStr *prompt) {
    if (prompt && prompt->len) {
        fwrite(prompt->data, 1, (size_t)prompt->len, stdout);
        if (prompt->data[prompt->len - 1] != ' ') fputc(' ', stdout);
    }
    fflush(stdout);
    char *line = NULL;
    size_t cap = 0;
    ssize_t n = getline(&line, &cap, stdin);
    if (n < 0) {
        free(line);
        return str_alloc(0);
    }
    while (n > 0 && (line[n - 1] == '\n' || line[n - 1] == '\r')) n--;
    MicaStr *s = mica_str_new(line, n);
    free(line);
    return s;
}

int64_t mica_ask_int(MicaStr *prompt) {
    for (int tries = 0; tries < 100; tries++) {
        MicaStr *s = mica_read_line(prompt);
        if (s->len == 0 && feof(stdin)) { mica_release(s); return 0; }
        char *end;
        long long v = strtoll(s->data, &end, 10);
        int ok = s->len > 0 && *end == 0;
        mica_release(s);
        if (ok) return v;
        fputs("Please enter a whole number.\n", stdout);
    }
    return 0;
}

double mica_ask_float(MicaStr *prompt) {
    for (int tries = 0; tries < 100; tries++) {
        MicaStr *s = mica_read_line(prompt);
        if (s->len == 0 && feof(stdin)) { mica_release(s); return 0; }
        char *end;
        double v = strtod(s->data, &end);
        int ok = s->len > 0 && *end == 0;
        mica_release(s);
        if (ok) return v;
        fputs("Please enter a number.\n", stdout);
    }
    return 0;
}

/* ------------------------------------------------------------------ lists */
static void list_drop(void *p) {
    MicaList *l = (MicaList *)p;
    if (l->edrop)
        for (int64_t i = 0; i < l->len; i++) l->edrop(l->data + i * l->esize);
    free(l->data);
}

MicaList *mica_list_new(int64_t esize, mica_drop_fn edrop, int64_t cap) {
    MicaList *l = (MicaList *)mica_alloc(sizeof(MicaList), list_drop);
    l->esize = esize;
    l->edrop = edrop;
    l->cap = cap > 0 ? cap : 0;
    l->data = l->cap ? (char *)malloc((size_t)(l->cap * (esize ? esize : 1))) : NULL;
    return l;
}

void mica_list_reserve(MicaList *l, int64_t n) {
    if (n <= l->cap) return;
    int64_t c = l->cap ? l->cap : 4;
    while (c < n) c *= 2;
    l->data = (char *)realloc(l->data, (size_t)(c * (l->esize ? l->esize : 1)));
    if (!l->data) mica_panic("out of memory growing a list", NULL);
    l->cap = c;
}

void mica_list_push(MicaList *l, const void *elem) {
    if (l->len == l->cap) mica_list_reserve(l, l->len + 1);
    memcpy(l->data + l->len * l->esize, elem, (size_t)l->esize);
    l->len++;
}

void mica_list_pop(MicaList *l, void *out, const char *loc) {
    if (l->len == 0) mica_panic("pop() on an empty list", loc);
    l->len--;
    memcpy(out, l->data + l->len * l->esize, (size_t)l->esize);
}

void mica_list_insert(MicaList *l, int64_t i, const void *elem, const char *loc) {
    if (i < 0 || i > l->len) mica_panic_index(i, l->len, loc);
    if (l->len == l->cap) mica_list_reserve(l, l->len + 1);
    memmove(l->data + (i + 1) * l->esize, l->data + i * l->esize, (size_t)((l->len - i) * l->esize));
    memcpy(l->data + i * l->esize, elem, (size_t)l->esize);
    l->len++;
}

void mica_list_remove(MicaList *l, int64_t i, void *out, const char *loc) {
    if (i < 0 || i >= l->len) mica_panic_index(i, l->len, loc);
    memcpy(out, l->data + i * l->esize, (size_t)l->esize);
    memmove(l->data + i * l->esize, l->data + (i + 1) * l->esize, (size_t)((l->len - i - 1) * l->esize));
    l->len--;
}

void mica_list_clear(MicaList *l) {
    if (l->edrop)
        for (int64_t i = 0; i < l->len; i++) l->edrop(l->data + i * l->esize);
    l->len = 0;
}

MicaList *mica_list_slice(MicaList *l, int64_t lo, int64_t hi, mica_drop_fn eretain, const char *loc) {
    if (lo < 0 || hi > l->len || lo > hi) {
        char buf[160];
        snprintf(buf, sizeof buf, "slice %lld..<%lld is out of bounds (length is %lld)", (long long)lo,
                 (long long)hi, (long long)l->len);
        mica_panic(buf, loc);
    }
    MicaList *r = mica_list_new(l->esize, l->edrop, hi - lo);
    if (hi > lo) memcpy(r->data, l->data + lo * l->esize, (size_t)((hi - lo) * l->esize));
    r->len = hi - lo;
    if (eretain)
        for (int64_t i = 0; i < r->len; i++) eretain(r->data + i * r->esize);
    return r;
}

MicaList *mica_list_copy(MicaList *l, mica_drop_fn eretain) { return mica_list_slice(l, 0, l->len, eretain, NULL); }

void mica_list_extend(MicaList *l, MicaList *o, mica_drop_fn eretain) {
    int64_t n = o->len, old = l->len;
    mica_list_reserve(l, l->len + n);
    memmove(l->data + l->len * l->esize, o->data, (size_t)(n * l->esize));
    l->len += n;
    if (eretain)
        for (int64_t i = old; i < l->len; i++) eretain(l->data + i * l->esize);
}

MicaList *mica_list_concat(MicaList *a, MicaList *b, mica_drop_fn eretain) {
    MicaList *r = mica_list_copy(a, eretain);
    mica_list_extend(r, b, eretain);
    return r;
}

void mica_list_reverse(MicaList *l) {
    char tmp[256];
    char *t = l->esize <= 256 ? tmp : (char *)malloc((size_t)l->esize);
    for (int64_t i = 0, j = l->len - 1; i < j; i++, j--) {
        memcpy(t, l->data + i * l->esize, (size_t)l->esize);
        memcpy(l->data + i * l->esize, l->data + j * l->esize, (size_t)l->esize);
        memcpy(l->data + j * l->esize, t, (size_t)l->esize);
    }
    if (t != tmp) free(t);
}

void mica_list_swap(MicaList *l, int64_t i, int64_t j, const char *loc) {
    if ((uint64_t)i >= (uint64_t)l->len) mica_panic_index(i, l->len, loc);
    if ((uint64_t)j >= (uint64_t)l->len) mica_panic_index(j, l->len, loc);
    char tmp[256];
    char *t = l->esize <= 256 ? tmp : (char *)malloc((size_t)l->esize);
    memcpy(t, l->data + i * l->esize, (size_t)l->esize);
    memcpy(l->data + i * l->esize, l->data + j * l->esize, (size_t)l->esize);
    memcpy(l->data + j * l->esize, t, (size_t)l->esize);
    if (t != tmp) free(t);
}

void mica_list_resize(MicaList *l, int64_t n, const void *fill, mica_drop_fn eretain) {
    if (n < 0) n = 0;
    if (n < l->len) {
        if (l->edrop)
            for (int64_t i = n; i < l->len; i++) l->edrop(l->data + i * l->esize);
        l->len = n;
        return;
    }
    mica_list_reserve(l, n);
    for (int64_t i = l->len; i < n; i++) {
        if (fill) {
            memcpy(l->data + i * l->esize, fill, (size_t)l->esize);
            if (eretain) eretain(l->data + i * l->esize);
        } else
            memset(l->data + i * l->esize, 0, (size_t)l->esize);
    }
    l->len = n;
}

void mica_list_check(MicaList *l, const char *loc) {
    if (l->len == 0) mica_panic("the list is empty", loc);
}

/* ------------------------------------------------------------------ maps */
static void map_drop(void *p) {
    MicaMap *m = (MicaMap *)p;
    for (int64_t i = 0; i < m->cap; i++)
        if (m->state[i] == 1) {
            if (m->kdrop) m->kdrop(m->slots + i * m->slot);
            if (m->vdrop) m->vdrop(m->slots + i * m->slot + m->ksize);
        }
    free(m->slots);
    free(m->state);
    free(m->hashes);
}

static uint64_t key_hash(MicaMap *m, const void *key) {
    if (m->kkind == 1) {
        MicaStr *s = *(MicaStr **)key;
        return mica_hash_bytes(s->data, s->len);
    }
    return mica_hash_bytes(key, m->ksize);
}

static bool key_eq(MicaMap *m, const void *a, const void *b) {
    if (m->kkind == 1) return mica_str_eq(*(MicaStr **)a, *(MicaStr **)b);
    return memcmp(a, b, (size_t)m->ksize) == 0;
}

MicaMap *mica_map_new(int32_t kkind, int64_t ksize, int64_t vsize, mica_drop_fn kdrop, mica_drop_fn vdrop) {
    MicaMap *m = (MicaMap *)mica_alloc(sizeof(MicaMap), map_drop);
    m->kkind = kkind;
    m->ksize = ksize;
    m->vsize = vsize;
    int64_t align = 8;
    m->slot = ((ksize + vsize) + align - 1) / align * align;
    if (m->slot == 0) m->slot = 8;
    m->kdrop = kdrop;
    m->vdrop = vdrop;
    return m;
}

static void map_rehash(MicaMap *m, int64_t ncap) {
    char *os = m->slots;
    uint8_t *ost = m->state;
    uint64_t *oh = m->hashes;
    int64_t oc = m->cap;
    m->slots = (char *)calloc((size_t)ncap, (size_t)m->slot);
    m->state = (uint8_t *)calloc((size_t)ncap, 1);
    m->hashes = (uint64_t *)calloc((size_t)ncap, sizeof(uint64_t));
    m->cap = ncap;
    m->tomb = 0;
    for (int64_t i = 0; i < oc; i++)
        if (ost[i] == 1) {
            uint64_t h = oh[i];
            int64_t j = (int64_t)(h & (uint64_t)(ncap - 1));
            while (m->state[j]) j = (j + 1) & (ncap - 1);
            m->state[j] = 1;
            m->hashes[j] = h;
            memcpy(m->slots + j * m->slot, os + i * m->slot, (size_t)m->slot);
        }
    free(os);
    free(ost);
    free(oh);
}

static int64_t map_find(MicaMap *m, const void *key, uint64_t h) {
    if (m->cap == 0) return -1;
    int64_t j = (int64_t)(h & (uint64_t)(m->cap - 1));
    for (int64_t n = 0; n < m->cap; n++) {
        if (m->state[j] == 0) return -1;
        if (m->state[j] == 1 && m->hashes[j] == h && key_eq(m, m->slots + j * m->slot, key)) return j;
        j = (j + 1) & (m->cap - 1);
    }
    return -1;
}

void *mica_map_get(MicaMap *m, const void *key) {
    int64_t j = map_find(m, key, key_hash(m, key));
    return j < 0 ? NULL : m->slots + j * m->slot + m->ksize;
}

void *mica_map_slot(MicaMap *m, const void *key, bool *inserted) {
    uint64_t h = key_hash(m, key);
    int64_t j = map_find(m, key, h);
    if (j >= 0) {
        *inserted = false;
        return m->slots + j * m->slot + m->ksize;
    }
    if ((m->len + m->tomb + 1) * 4 > m->cap * 3) map_rehash(m, m->cap ? (m->len * 2 >= m->cap ? m->cap * 2 : m->cap) : 8);
    j = (int64_t)(h & (uint64_t)(m->cap - 1));
    while (m->state[j] == 1) j = (j + 1) & (m->cap - 1);
    if (m->state[j] == 2) m->tomb--;
    m->state[j] = 1;
    m->hashes[j] = h;
    memcpy(m->slots + j * m->slot, key, (size_t)m->ksize);
    memset(m->slots + j * m->slot + m->ksize, 0, (size_t)m->vsize);
    m->len++;
    *inserted = true;
    return m->slots + j * m->slot + m->ksize;
}

bool mica_map_remove(MicaMap *m, const void *key) {
    int64_t j = map_find(m, key, key_hash(m, key));
    if (j < 0) return false;
    if (m->kdrop) m->kdrop(m->slots + j * m->slot);
    if (m->vdrop) m->vdrop(m->slots + j * m->slot + m->ksize);
    m->state[j] = 2;
    m->len--;
    m->tomb++;
    return true;
}

int64_t mica_map_next(MicaMap *m, int64_t i) {
    for (; i < m->cap; i++)
        if (m->state[i] == 1) return i;
    return -1;
}

void *mica_map_key_at(MicaMap *m, int64_t i) { return m->slots + i * m->slot; }
void *mica_map_val_at(MicaMap *m, int64_t i) { return m->slots + i * m->slot + m->ksize; }

void mica_map_clear(MicaMap *m) {
    for (int64_t i = 0; i < m->cap; i++)
        if (m->state[i] == 1) {
            if (m->kdrop) m->kdrop(m->slots + i * m->slot);
            if (m->vdrop) m->vdrop(m->slots + i * m->slot + m->ksize);
        }
    if (m->cap) memset(m->state, 0, (size_t)m->cap);
    m->len = 0;
    m->tomb = 0;
}

MicaList *mica_map_keys(MicaMap *m, mica_drop_fn kretain) {
    MicaList *l = mica_list_new(m->ksize, m->kdrop, m->len);
    for (int64_t i = 0; i < m->cap; i++)
        if (m->state[i] == 1) {
            mica_list_push(l, m->slots + i * m->slot);
            if (kretain) kretain(l->data + (l->len - 1) * l->esize);
        }
    return l;
}

MicaList *mica_map_values(MicaMap *m, mica_drop_fn vretain) {
    MicaList *l = mica_list_new(m->vsize, m->vdrop, m->len);
    for (int64_t i = 0; i < m->cap; i++)
        if (m->state[i] == 1) {
            mica_list_push(l, m->slots + i * m->slot + m->ksize);
            if (vretain) vretain(l->data + (l->len - 1) * l->esize);
        }
    return l;
}

/* ------------------------------------------------------------------ numbers */
int64_t mica_ipow(int64_t b, int64_t e, const char *loc) {
    if (e < 0) mica_panic("negative exponent for an integer power (use floats)", loc);
    int64_t r = 1;
    while (e) {
        if (e & 1) r *= b;
        b *= b;
        e >>= 1;
    }
    return r;
}

double mica_fmod(double a, double b) { return fmod(a, b); }

/* ------------------------------------------------------------------ process */
MicaList *mica_args(void) {
    MicaList *l = mica_list_new(sizeof(void *), mica_drop_ptr_elem, g_argc);
    for (int i = 0; i < g_argc; i++) {
        MicaStr *s = mica_str_from_cstr(g_argv[i]);
        mica_list_push(l, &s);
    }
    return l;
}

MicaStr *mica_getenv(MicaStr *name) { return mica_str_from_cstr(getenv(name->data)); }
int64_t mica_system(MicaStr *cmd) {
    fflush(stdout);
    return system(cmd->data);
}
