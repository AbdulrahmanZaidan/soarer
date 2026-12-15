/* Soarer core runtime: memory, strings, collections, errors and I/O. */
/* glibc declares dladdr, pthread_getattr_np, accept4 etc. only with _GNU_SOURCE */
#if defined(__linux__) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif
#include "soar_rt.h"

#include <ctype.h>
#include <errno.h>
#include <math.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include "soar_win.h"
#include <dbghelp.h>
#include <shellapi.h>
#else
#include <dlfcn.h>
#include <execinfo.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <unistd.h>
#endif

_Thread_local void *soar_err = NULL;

/* provided by generated code (prelude `Error` object) */
extern void *soar_make_error(SoarStr *msg);
extern SoarStr *soar_error_text(void *err);

static int g_argc;
static char **g_argv;

/* ------------------------------------------------------------------ memory */
/* SOARER_LEAKCHECK=1 counts live reference-counted objects and reports them at exit */
static int g_leakcheck;

/* ------------------------------------------------------------------ reference counting
 * Every heap object starts with SoarHdr { rc, drop }. A negative rc marks an immortal
 * object (string literals). Bit 62 of rc is set once the object has been referred to
 * by a Weak<T>; only then does freeing it look in the weak table, so objects that are
 * never weakly referenced pay nothing. */
#define RC_WEAK (1LL << 62)
/* Bits 52-56 hold the size class of a small object (see soar_alloc), 0 for others. */
#define RC_CLASS_SHIFT 52
#define RC_COUNT(x) ((x) & ((1LL << RC_CLASS_SHIFT) - 1))
static void weak_object_dying(void *obj);

/* A tiny spinlock for very short critical sections (a hash-table probe). It is
 * zero-initialised, so tables of them cost no initialised data in the binary. */
typedef struct { int v; } SpinLock;
static inline void spin_lock(SpinLock *l) {
    for (int n = 0; __atomic_exchange_n(&l->v, 1, __ATOMIC_ACQUIRE); n++) {
        while (__atomic_load_n(&l->v, __ATOMIC_RELAXED)) {
            if (++n > 64) { sched_yield(); n = 0; }
#if defined(__aarch64__) || defined(__arm64__)
            __asm__ volatile("yield");
#elif defined(__x86_64__)
            __asm__ volatile("pause");
#endif
        }
    }
}
static inline void spin_unlock(SpinLock *l) { __atomic_store_n(&l->v, 0, __ATOMIC_RELEASE); }

/* leak check (SOARER_LEAKCHECK=1): count live objects and, at exit, list them by type */
static SpinLock leak_mu;
static void **leak_set;
static int64_t leak_cap, leak_used;
#define LEAK_TOMB ((void *)1)
static uint64_t ptr_hash(const void *p) {
    uint64_t x = (uint64_t)(uintptr_t)p;
    x ^= x >> 33; x *= 0xff51afd7ed558ccdULL; x ^= x >> 33;
    return x;
}
static void leak_add(void *p) {
    spin_lock(&leak_mu);
    if ((leak_used + 1) * 2 > leak_cap) {
        int64_t oc = leak_cap;
        void **old = leak_set;
        leak_cap = oc ? oc * 2 : 1024;
        leak_set = (void **)calloc((size_t)leak_cap, sizeof(void *));
        leak_used = 0;
        for (int64_t i = 0; i < oc; i++)
            if (old[i] && old[i] != LEAK_TOMB) {
                int64_t j = (int64_t)(ptr_hash(old[i]) & (uint64_t)(leak_cap - 1));
                while (leak_set[j]) j = (j + 1) & (leak_cap - 1);
                leak_set[j] = old[i];
                leak_used++;
            }
        free(old);
    }
    int64_t j = (int64_t)(ptr_hash(p) & (uint64_t)(leak_cap - 1));
    while (leak_set[j] && leak_set[j] != LEAK_TOMB) j = (j + 1) & (leak_cap - 1);
    if (!leak_set[j]) leak_used++;
    leak_set[j] = p;
    spin_unlock(&leak_mu);
}
static void leak_remove(void *p) {
    spin_lock(&leak_mu);
    if (leak_cap) {
        int64_t j = (int64_t)(ptr_hash(p) & (uint64_t)(leak_cap - 1));
        while (leak_set[j]) {
            if (leak_set[j] == p) { leak_set[j] = LEAK_TOMB; break; }
            j = (j + 1) & (leak_cap - 1);
        }
    }
    spin_unlock(&leak_mu);
}
/* The name of the function that holds ADDR, or NULL (no symbol, or none for this build).
   On Windows the names come from the debug information (a PDB), so only debug builds
   have them. */
#ifdef _WIN32
static SRWLOCK sym_mu = SRWLOCK_INIT;
static const char *addr_name(void *addr, char *buf, size_t n) {
    static int ready = 0;
    AcquireSRWLockExclusive(&sym_mu);
    if (!ready) {
        SymSetOptions(SYMOPT_UNDNAME | SYMOPT_DEFERRED_LOADS);
        ready = SymInitialize(GetCurrentProcess(), NULL, TRUE) ? 1 : -1;
    }
    const char *res = NULL;
    if (ready == 1) {
        char space[sizeof(SYMBOL_INFO) + 512];
        SYMBOL_INFO *si = (SYMBOL_INFO *)space;
        memset(si, 0, sizeof(SYMBOL_INFO));
        si->SizeOfStruct = sizeof(SYMBOL_INFO);
        si->MaxNameLen = 511;
        DWORD64 off = 0;
        if (SymFromAddr(GetCurrentProcess(), (DWORD64)(uintptr_t)addr, &off, si)) {
            snprintf(buf, n, "%s", si->Name);
            res = buf;
        }
    }
    ReleaseSRWLockExclusive(&sym_mu);
    return res;
}
#else
static const char *addr_name(void *addr, char *buf, size_t n) {
    Dl_info info;
    if (!dladdr(addr, &info) || !info.dli_sname) return NULL;
    snprintf(buf, n, "%s", info.dli_sname);
    return buf;
}
#endif

static void leak_type_name(soar_drop_fn d, char *out, size_t n) {
    char symbuf[512];
    const char *s = d ? addr_name((void *)d, symbuf, sizeof symbuf) : NULL;
    if (!s) { snprintf(out, n, "%s", d ? "object" : "value (string, list or map buffer)"); return; }
    if (strncmp(s, "objdrop.", 8) == 0) s += 8;
    else if (strncmp(s, "soar_", 5) == 0) s += 5;
    else if (strncmp(s, "drop.", 5) == 0) s += 5;
    snprintf(out, n, "%s", s);
    char *h = strchr(out, '#');
    if (h) *h = 0;
    if (strcmp(out, "weak_block_drop") == 0) { snprintf(out, n, "Weak reference"); return; }
    if (strcmp(out, "soar.gen.drop") == 0 || strcmp(out, "gen.drop") == 0) { snprintf(out, n, "Generator"); return; }
    size_t L = strlen(out);
    if (L > 5 && strcmp(out + L - 5, "_drop") == 0) out[L - 5] = 0;
}
static void (*g_globals_drop)(void);
void soar_set_globals_drop(void (*fn)(void)) { g_globals_drop = fn; }

static void leak_report(void) {
    fflush(stdout);
    /* release top-level variables first, so only real leaks remain */
    if (g_globals_drop) {
        void (*f)(void) = g_globals_drop;
        g_globals_drop = NULL;
        f();
        fflush(stdout);
    }
    int64_t live = 0;
    for (int64_t i = 0; i < leak_cap; i++) if (leak_set[i] && leak_set[i] != LEAK_TOMB) live++;
    fprintf(stderr, "soarer leakcheck: %lld reference-counted object(s) still alive at exit (top-level variables released first)\n", (long long)live);
    if (!live) return;
    /* tally by drop function (one per type) */
    enum { MAXT = 64 };
    soar_drop_fn kinds[MAXT];
    int64_t counts[MAXT];
    int nk = 0;
    for (int64_t i = 0; i < leak_cap; i++) {
        void *p = leak_set[i];
        if (!p || p == LEAK_TOMB) continue;
        soar_drop_fn d = ((SoarHdr *)p)->drop;
        int k = 0;
        while (k < nk && kinds[k] != d) k++;
        if (k == nk && nk < MAXT) { kinds[nk] = d; counts[nk++] = 0; }
        if (k < MAXT) counts[k]++;
    }
    for (int k = 0; k < nk; k++) {
        char name[128];
        leak_type_name(kinds[k], name, sizeof name);
        fprintf(stderr, "  %6lld  %s\n", (long long)counts[k], name);
    }
    fprintf(stderr, "  (objects that outlive the program are usually in a reference cycle: make the back\n"
                    "   reference a `Weak<T>`, or clear it before dropping. Objects still used by a\n"
                    "   running thread are counted too.)\n");
}

/* Small objects (up to 256 bytes, in 16-byte classes) are kept when freed, in a short list
 * per class and thread, and handed out again by the next allocation of that class. Programs
 * that make and drop many small objects (strings, list headers, objects) mostly skip
 * malloc and free. The blocks are ordinary malloc blocks: a block freed by another thread
 * just joins that thread's list, and each list holds at most SMALL_KEEP blocks; beyond
 * that, blocks go back to free(). Kept blocks are ones the program had allocated anyway,
 * so the cache never raises its peak memory; a large limit lets a program that frees a
 * big structure and builds another (binary trees) reuse all of it. */
#define SMALL_CLASSES 16
#define SMALL_KEEP 8192
typedef struct SmallList {
    void *head;
    int64_t n;
} SmallList;
static _Thread_local SmallList small_lists[SMALL_CLASSES + 1];

/* ZERO: whether the bytes after the header must be zero (strings write all of theirs) */
static inline void *alloc_obj(int64_t size, soar_drop_fn drop, int zero) {
    int64_t cls = (size + 15) >> 4;
    SoarHdr *h;
    if (cls <= SMALL_CLASSES) {
        SmallList *l = &small_lists[cls];
        h = (SoarHdr *)l->head;
        if (h) {
            l->head = *(void **)h;
            l->n--;
            if (zero) memset(h, 0, (size_t)(cls << 4));
        } else {
            h = (SoarHdr *)(zero ? calloc(1, (size_t)(cls << 4)) : malloc((size_t)(cls << 4)));
            if (!h) soar_panic("out of memory", NULL);
        }
        h->rc = 1 | (cls << RC_CLASS_SHIFT);
    } else {
        h = (SoarHdr *)(zero ? calloc(1, (size_t)size) : malloc((size_t)size));
        if (!h) soar_panic("out of memory", NULL);
        h->rc = 1;
    }
    h->drop = drop;
    if (g_leakcheck) leak_add(h);
    return h;
}

void *soar_alloc(int64_t size, soar_drop_fn drop) { return alloc_obj(size, drop, 1); }

static void obj_free(void *p, int64_t rc) {
    int64_t cls = (rc >> RC_CLASS_SHIFT) & 0x1F;
    if (cls) {
        SmallList *l = &small_lists[cls];
        if (l->n < SMALL_KEEP) {
            *(void **)p = l->head;
            l->head = p;
            l->n++;
            return;
        }
    }
    free(p);
}

/* gives the blocks this thread keeps back to free() (called when a thread ends) */
void soar_small_flush(void) {
    for (int c = 1; c <= SMALL_CLASSES; c++) {
        SmallList *l = &small_lists[c];
        while (l->head) {
            void *p = l->head;
            l->head = *(void **)p;
            free(p);
        }
        l->n = 0;
    }
}

/* Where an atomic add is a function call or a locked instruction (x86-64, and ARM64
 * without the LSE atomics, as on Linux), reference counts are updated with plain loads and
 * stores until the program starts its first thread, and atomically from then on. The flag
 * is set by the only running thread, before pthread_create (which orders it for the new
 * thread), and is never cleared. Where atomics are single cheap instructions (Apple ARM64)
 * the test costs more than it saves (measured: 1-5% slower), so the counts stay atomic. */
#if defined(__ARM_FEATURE_ATOMICS)
#define RC_PLAIN 0
#else
#define RC_PLAIN (__builtin_expect(!soar_threaded, 1))
#endif
__attribute__((visibility("hidden"))) int soar_threaded = 0;

void soar_mark_threaded(void) { soar_threaded = 1; }

void soar_retain(void *p) {
    if (!p) return;
    SoarHdr *h = (SoarHdr *)p;
    if (h->rc < 0) return;
    if (RC_PLAIN) h->rc++;
    else __atomic_fetch_add(&h->rc, 1, __ATOMIC_RELAXED);
}

void soar_release(void *p) {
    if (!p) return;
    SoarHdr *h = (SoarHdr *)p;
    int64_t old = __atomic_load_n(&h->rc, __ATOMIC_RELAXED);
    if (old < 0) return;
    if (RC_PLAIN) h->rc = old - 1;
    else old = __atomic_fetch_sub(&h->rc, 1, __ATOMIC_ACQ_REL);
    if (RC_COUNT(old) == 1) {
        if (old & RC_WEAK) weak_object_dying(p);
        if (h->drop) h->drop(p);
        if (g_leakcheck) leak_remove(p);
        obj_free(p, old);
    }
}

/* ------------------------------------------------------------------ weak references
 * A Weak<T> value is a small reference-counted block { header, target, shard }. One
 * block is shared by all weak references to the same object; a table (sharded, one
 * lock per shard) maps objects to their block. When the object dies its block's
 * target is cleared; get() then gives `empty`. */
typedef struct SoarWeak {
    SoarHdr h;
    void *target;
    int64_t shard;
} SoarWeak;

#define WEAK_SHARDS 16
typedef struct WeakShard {
    SpinLock mu;
    void **keys;    /* objects */
    SoarWeak **vals;
    int64_t cap, used;
} WeakShard;
static WeakShard weak_tab[WEAK_SHARDS];
static WeakShard *weak_shard_of(void *obj) { return &weak_tab[ptr_hash(obj) >> 60]; }

static int64_t ws_find(WeakShard *w, void *obj) {
    if (!w->cap) return -1;
    int64_t j = (int64_t)(ptr_hash(obj) & (uint64_t)(w->cap - 1));
    while (w->keys[j]) {
        if (w->keys[j] == obj) return j;
        j = (j + 1) & (w->cap - 1);
    }
    return -1;
}
static void ws_put(WeakShard *w, void *obj, SoarWeak *blk);
static void ws_grow(WeakShard *w) {
    int64_t oc = w->cap;
    void **ok = w->keys;
    SoarWeak **ov = w->vals;
    w->cap = oc ? oc * 2 : 64;
    w->keys = (void **)calloc((size_t)w->cap, sizeof(void *));
    w->vals = (SoarWeak **)calloc((size_t)w->cap, sizeof(SoarWeak *));
    w->used = 0;
    for (int64_t i = 0; i < oc; i++)
        if (ok[i] && ok[i] != LEAK_TOMB) ws_put(w, ok[i], ov[i]);
    free(ok);
    free(ov);
}
static void ws_put(WeakShard *w, void *obj, SoarWeak *blk) {
    if ((w->used + 1) * 2 > w->cap) ws_grow(w);
    int64_t j = (int64_t)(ptr_hash(obj) & (uint64_t)(w->cap - 1));
    while (w->keys[j] && w->keys[j] != LEAK_TOMB) j = (j + 1) & (w->cap - 1);
    if (!w->keys[j]) w->used++;
    w->keys[j] = obj;
    w->vals[j] = blk;
}
static void ws_del(WeakShard *w, int64_t j) {
    w->keys[j] = LEAK_TOMB;
    w->vals[j] = NULL;
}

static void weak_block_drop(void *p) {
    SoarWeak *b = (SoarWeak *)p;
    WeakShard *w = &weak_tab[b->shard];
    spin_lock(&w->mu);
    if (b->target) {
        int64_t j = ws_find(w, b->target);
        if (j >= 0 && w->vals[j] == b) ws_del(w, j);
    }
    spin_unlock(&w->mu);
}

static void weak_object_dying(void *obj) {
    WeakShard *w = weak_shard_of(obj);
    spin_lock(&w->mu);
    int64_t j = ws_find(w, obj);
    if (j >= 0) {
        w->vals[j]->target = NULL;
        ws_del(w, j);
    }
    spin_unlock(&w->mu);
}

/* a weak reference to obj (+1 on the block); null for null or immortal objects */
void *soar_weak_make(void *obj) {
    if (!obj) return NULL;
    SoarHdr *h = (SoarHdr *)obj;
    if (h->rc < 0) return NULL;
    WeakShard *w = weak_shard_of(obj);
    spin_lock(&w->mu);
    int64_t j = ws_find(w, obj);
    SoarWeak *b;
    if (j >= 0) {
        b = w->vals[j];
        soar_retain(b);
    } else {
        b = (SoarWeak *)soar_alloc(sizeof(SoarWeak), weak_block_drop);
        b->target = obj;
        b->shard = w - weak_tab;
        ws_put(w, obj, b);
        __atomic_fetch_or(&h->rc, RC_WEAK, __ATOMIC_RELAXED);
    }
    spin_unlock(&w->mu);
    return b;
}

/* the object, retained, or null if it has been freed */
void *soar_weak_get(void *wp) {
    SoarWeak *b = (SoarWeak *)wp;
    if (!b) return NULL;
    WeakShard *w = &weak_tab[b->shard];
    spin_lock(&w->mu);
    void *t = b->target;
    if (t) {
        SoarHdr *h = (SoarHdr *)t;
        int64_t c = __atomic_load_n(&h->rc, __ATOMIC_RELAXED);
        for (;;) {
            if (RC_COUNT(c) == 0) { t = NULL; break; } /* dying right now */
            if (__atomic_compare_exchange_n(&h->rc, &c, c + 1, true, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED)) break;
        }
    }
    spin_unlock(&w->mu);
    return t;
}

bool soar_weak_alive(void *wp) {
    SoarWeak *b = (SoarWeak *)wp;
    if (!b) return false;
    WeakShard *w = &weak_tab[b->shard];
    spin_lock(&w->mu);
    bool r = b->target != NULL;
    spin_unlock(&w->mu);
    return r;
}

void soar_drop_ptr_elem(void *slot) { soar_release(*(void **)slot); }
void soar_retain_ptr_elem(void *slot) { soar_retain(*(void **)slot); }

void *soar_raw_alloc(int64_t size) {
    void *p = calloc(1, (size_t)(size > 0 ? size : 1));
    if (!p) soar_panic("out of memory in alloc", NULL);
    return p;
}
void soar_raw_free(void *p) { free(p); }
void *soar_raw_realloc(void *p, int64_t size) { return realloc(p, (size_t)size); }
void soar_memcpy(void *d, const void *s, int64_t n) { memmove(d, s, (size_t)n); }
void soar_memset(void *d, int64_t v, int64_t n) { memset(d, (int)v, (size_t)n); }
void *soar_aligned_alloc(int64_t size, int64_t align) {
    void *p = NULL;
    if (align < (int64_t)sizeof(void *)) align = sizeof(void *);
#ifdef _WIN32
    p = _aligned_malloc((size_t)size, (size_t)align);
    if (!p) soar_panic("out of memory in aligned alloc", NULL);
#else
    if (posix_memalign(&p, (size_t)align, (size_t)size) != 0) soar_panic("out of memory in aligned alloc", NULL);
#endif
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
    if (getenv("SOARER_NO_TRACE")) return;
    void *frames[64];
#ifdef _WIN32
    int n = (int)CaptureStackBackTrace(0, 64, frames, NULL);
#else
    int n = backtrace(frames, 64);
#endif
    int shown = 0;
    char last[256] = "";
    fprintf(stderr, "stack trace (most recent call first):\n");
    for (int i = 1; i < n && shown < 20; i++) {
        char symbuf[512];
        /* return addresses point after the call; step back into the calling function */
        const char *s = addr_name((char *)frames[i] - 1, symbuf, sizeof symbuf);
        if (s) {
            if (strncmp(s, "soar_", 5) == 0 || strncmp(s, "drop.", 5) == 0 || strcmp(s, "start") == 0 ||
                strcmp(s, "crash_handler") == 0 || strcmp(s, "_sigtramp") == 0) continue;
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

void soar_panic(const char *msg, const char *loc) {
    fflush(stdout);
    fprintf(stderr, "\npanic: %s\n", msg);
    if (loc) fprintf(stderr, "  --> %s\n", loc);
    print_trace();
    exit(101);
}

void soar_panic_str(SoarStr *msg, const char *loc) { soar_panic(msg ? msg->data : "(null)", loc); }

void soar_panic_index(int64_t i, int64_t len, const char *loc) {
    char buf[160];
    snprintf(buf, sizeof buf, "index %lld is out of bounds (length is %lld)", (long long)i, (long long)len);
    soar_panic(buf, loc);
}

void soar_panic_div(const char *loc) { soar_panic("division by zero", loc); }
void soar_panic_overflow(const char *loc) { soar_panic("integer overflow", loc); }
void soar_panic_unwrap(const char *loc) { soar_panic("value is empty", loc); }
void soar_panic_assert(SoarStr *msg, const char *loc) {
    char buf[512];
    snprintf(buf, sizeof buf, "assertion failed%s%s", msg ? ": " : "", msg ? msg->data : "");
    soar_panic(buf, loc);
}
void soar_panic_key(const char *loc) { soar_panic("key not found in map (use .get(key) for an optional result)", loc); }

void soar_set_error(const char *msg) {
    SoarStr *s = soar_str_new(msg, (int64_t)strlen(msg));
    void *e = soar_make_error(s);
    soar_release(s);
    if (soar_err) soar_release(soar_err);
    soar_err = e;
}

void soar_set_error_obj(void *e) {
    if (soar_err) soar_release(soar_err);
    soar_err = e;
}

void soar_discard_error(void) {
    if (soar_err) { soar_release(soar_err); soar_err = NULL; }
}

/* vtable layout: { i64 id, vtable *parent, SoarStr *name, fn slots[] } */
typedef struct SoarVT { int64_t id; struct SoarVT *parent; void *name; } SoarVT;
bool soar_vt_is(void *vt, void *target) {
    for (SoarVT *v = (SoarVT *)vt; v; v = v->parent)
        if (v == target) return true;
    return false;
}

void *soar_take_error(void) {
    void *e = soar_err;
    soar_err = NULL;
    return e;
}

void soar_uncaught(void *err) {
    fflush(stdout);
    SoarStr *t = err ? soar_error_text(err) : NULL;
    fprintf(stderr, "\nerror: %s\n", t ? t->data : "unknown error");
    fprintf(stderr, "  (this error was not handled; wrap the code in `attempt ... recover err ... end`)\n");
    exit(1);
}

/* ------------------------------------------------------------------ crashes
 * A stack overflow or bad memory access would otherwise end the program with a
 * bare "Segmentation fault". The handler runs on a small alternate stack (one per
 * thread), says what happened and prints the stack trace. */
#ifdef _WIN32
/* A vectored handler sees the fault first; SetThreadStackGuarantee keeps enough stack
   for it to report a stack overflow on every thread. */
static LONG WINAPI crash_handler(EXCEPTION_POINTERS *ep) {
    DWORD code = ep->ExceptionRecord->ExceptionCode;
    const char *what;
    if (code == EXCEPTION_STACK_OVERFLOW) what = "stack overflow (probably endless recursion)";
    else if (code == EXCEPTION_ACCESS_VIOLATION || code == EXCEPTION_IN_PAGE_ERROR)
        what = "invalid memory access (access violation)";
    else if (code == EXCEPTION_INT_DIVIDE_BY_ZERO) what = "division by zero";
    else if (code == EXCEPTION_ILLEGAL_INSTRUCTION) what = "illegal instruction";
    else return EXCEPTION_CONTINUE_SEARCH;
    fflush(stdout);
    fprintf(stderr, "\npanic: %s\n", what);
    if (code != EXCEPTION_STACK_OVERFLOW) print_trace();
    fflush(stderr);
    TerminateProcess(GetCurrentProcess(), 101);
    return EXCEPTION_CONTINUE_SEARCH;
}

void soar_thread_setup(void) {
    ULONG guarantee = 64 << 10;
    SetThreadStackGuarantee(&guarantee);
}

static void install_crash_handler(void) {
    if (getenv("SOARER_NO_CRASH_HANDLER")) return;
    /* no "this program has stopped working" dialog box: report and exit instead */
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);
    soar_thread_setup();
    AddVectoredExceptionHandler(1, crash_handler);
}

/* the arguments as UTF-8 (main's argv is in the system's code page) */
static void windows_args(int *argc, char ***argv) {
    int n = 0;
    wchar_t **w = CommandLineToArgvW(GetCommandLineW(), &n);
    if (!w) return;
    char **out = (char **)calloc((size_t)n + 1, sizeof(char *));
    for (int i = 0; i < n; i++) out[i] = soar_utf8(w[i]);
    LocalFree(w);
    *argc = n;
    *argv = out;
}
#else
#include <sys/ucontext.h>
static char *fault_sp(void *ctx) {
    ucontext_t *uc = (ucontext_t *)ctx;
#if defined(__APPLE__) && (defined(__aarch64__) || defined(__arm64__))
    return (char *)uc->uc_mcontext->__ss.__sp;
#elif defined(__APPLE__) && defined(__x86_64__)
    return (char *)uc->uc_mcontext->__ss.__rsp;
#elif defined(__linux__) && defined(__aarch64__)
    return (char *)uc->uc_mcontext.sp;
#elif defined(__linux__) && defined(__x86_64__)
    return (char *)uc->uc_mcontext.gregs[REG_RSP];
#else
    (void)uc;
    return NULL;
#endif
}

static int near_thread_stack_end(char *addr) {
    char *lo;
#if defined(__APPLE__)
    pthread_t self = pthread_self();
    lo = (char *)pthread_get_stackaddr_np(self) - pthread_get_stacksize_np(self);
#else
    pthread_attr_t a;
    void *base;
    size_t size;
    if (pthread_getattr_np(pthread_self(), &a) != 0) return 0;
    pthread_attr_getstack(&a, &base, &size);
    pthread_attr_destroy(&a);
    lo = (char *)base;
#endif
    return addr >= lo - (256 << 10) && addr < lo + (64 << 10);
}

static void crash_handler(int sig, siginfo_t *si, void *ctx) {
    char *addr = (char *)si->si_addr;
    char *sp = fault_sp(ctx);
    const char *what;
    if (near_thread_stack_end(addr))
        what = "stack overflow (probably endless recursion)";
    else if (sp && addr < sp + 4096 && addr > sp - (64 << 10))
        what = "stack overflow (probably endless recursion)";
    else
        what = sig == SIGBUS ? "invalid memory access (bus error)" : "invalid memory access (segmentation fault)";
    fflush(stdout);
    fprintf(stderr, "\npanic: %s\n", what);
    print_trace();
    _exit(101);
}

void soar_thread_setup(void) {
    static const size_t sz = 64 << 10;
    stack_t ss;
    ss.ss_sp = malloc(sz);
    ss.ss_size = sz;
    ss.ss_flags = 0;
    if (ss.ss_sp) sigaltstack(&ss, NULL);
}

static void install_crash_handler(void) {
    if (getenv("SOARER_NO_CRASH_HANDLER")) return;
    soar_thread_setup();
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_sigaction = crash_handler;
    sa.sa_flags = SA_SIGINFO | SA_ONSTACK | SA_RESETHAND;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGSEGV, &sa, NULL);
    sigaction(SIGBUS, &sa, NULL);
}

#endif

void soar_init(int argc, char **argv) {
    install_crash_handler();
#ifdef _WIN32
    /* text goes out as it is ("\n" stays "\n") and the console shows UTF-8 */
    _setmode(_fileno(stdout), _O_BINARY);
    _setmode(_fileno(stderr), _O_BINARY);
    _setmode(_fileno(stdin), _O_BINARY);
    SetConsoleOutputCP(CP_UTF8);
    SetConsoleCP(CP_UTF8);
    windows_args(&argc, &argv);
#endif
    g_argc = argc;
    g_argv = argv;
    setvbuf(stdout, NULL, _IOFBF, 1 << 16);
    const char *lc = getenv("SOARER_LEAKCHECK");
    if (lc && *lc && *lc != '0') {
        g_leakcheck = 1;
        atexit(leak_report);
    }
}

void soar_exit(int64_t code) {
    fflush(stdout);
    exit((int)code);
}

/* ------------------------------------------------------------------ strings */
SoarStr *soar_str_new(const char *data, int64_t len) {
    SoarStr *s = (SoarStr *)alloc_obj((int64_t)sizeof(SoarStr) + len + 1, NULL, 0);
    s->len = len;
    if (len) memcpy(s->data, data, (size_t)len);
    s->data[len] = 0;
    return s;
}

/* the caller writes all LEN bytes */
static SoarStr *str_alloc(int64_t len) {
    SoarStr *s = (SoarStr *)alloc_obj((int64_t)sizeof(SoarStr) + len + 1, NULL, 0);
    s->len = len;
    s->data[len] = 0;
    return s;
}

SoarStr *soar_str_from_cstr(const char *c) {
    if (!c) return str_alloc(0);
    return soar_str_new(c, (int64_t)strlen(c));
}

SoarStr *soar_str_concat(SoarStr *a, SoarStr *b) {
    SoarStr *s = str_alloc(a->len + b->len);
    memcpy(s->data, a->data, (size_t)a->len);
    memcpy(s->data + a->len, b->data, (size_t)b->len);
    return s;
}

/* Join a list of strings with a separator in one allocation. */
SoarStr *soar_str_join(SoarList *l, SoarStr *sep) {
    SoarStr **items = (SoarStr **)l->data;
    int64_t total = 0;
    for (int64_t i = 0; i < l->len; i++) total += items[i]->len;
    if (l->len > 1) total += sep->len * (l->len - 1);
    SoarStr *s = str_alloc(total);
    char *p = s->data;
    for (int64_t i = 0; i < l->len; i++) {
        if (i) { memcpy(p, sep->data, (size_t)sep->len); p += sep->len; }
        memcpy(p, items[i]->data, (size_t)items[i]->len);
        p += items[i]->len;
    }
    return s;
}

bool soar_str_eq(SoarStr *a, SoarStr *b) {
    if (a == b) return true;
    return a->len == b->len && memcmp(a->data, b->data, (size_t)a->len) == 0;
}

int64_t soar_str_cmp(SoarStr *a, SoarStr *b) {
    int64_t n = a->len < b->len ? a->len : b->len;
    int c = memcmp(a->data, b->data, (size_t)n);
    if (c) return c < 0 ? -1 : 1;
    return a->len < b->len ? -1 : (a->len > b->len ? 1 : 0);
}

/* Hash for map and set keys and str.hash(): word-at-a-time in the style of wyhash
   (multiply-and-fold with 64x64->128-bit products), several times faster than hashing
   a byte at a time for keys longer than a few bytes. Values are not stable across
   Soarer versions, and maps do not promise an iteration order. */
static inline uint64_t hash_mix(uint64_t a, uint64_t b) {
    __uint128_t r = (__uint128_t)a * b;
    return (uint64_t)r ^ (uint64_t)(r >> 64);
}
static inline uint64_t hash_rd64(const unsigned char *p) { uint64_t v; memcpy(&v, p, 8); return v; }
static inline uint64_t hash_rd32(const unsigned char *p) { uint32_t v; memcpy(&v, p, 4); return v; }

uint64_t soar_hash_bytes(const void *key, int64_t n) {
    const unsigned char *p = (const unsigned char *)key;
    const uint64_t s0 = 0xa0761d6478bd642fULL, s1 = 0xe7037ed1a0b428dbULL, s2 = 0x8ebc6af09c88c6e3ULL;
    uint64_t seed = s0 ^ hash_mix(s0 ^ (uint64_t)n, s1);
    uint64_t a, b;
    if (n <= 16) {
        if (n >= 4) {
            int64_t q = (n >> 3) << 2;
            a = (hash_rd32(p) << 32) | hash_rd32(p + q);
            b = (hash_rd32(p + n - 4) << 32) | hash_rd32(p + n - 4 - q);
        } else if (n > 0) {
            a = ((uint64_t)p[0] << 16) | ((uint64_t)p[n >> 1] << 8) | p[n - 1];
            b = 0;
        } else {
            a = b = 0;
        }
    } else {
        int64_t i = n;
        if (i > 48) {
            uint64_t see1 = seed, see2 = seed;
            do {
                seed = hash_mix(hash_rd64(p) ^ s1, hash_rd64(p + 8) ^ seed);
                see1 = hash_mix(hash_rd64(p + 16) ^ s2, hash_rd64(p + 24) ^ see1);
                see2 = hash_mix(hash_rd64(p + 32) ^ s0, hash_rd64(p + 40) ^ see2);
                p += 48;
                i -= 48;
            } while (i > 48);
            seed ^= see1 ^ see2;
        }
        while (i > 16) {
            seed = hash_mix(hash_rd64(p) ^ s1, hash_rd64(p + 8) ^ seed);
            i -= 16;
            p += 16;
        }
        a = hash_rd64(p + i - 16);
        b = hash_rd64(p + i - 8);
    }
    a ^= s1;
    b ^= seed;
    __uint128_t r = (__uint128_t)a * b;
    a = (uint64_t)r;
    b = (uint64_t)(r >> 64);
    return hash_mix(a ^ s0 ^ (uint64_t)n, b ^ s1);
}

uint64_t soar_str_hash(SoarStr *s) { return soar_hash_bytes(s->data, s->len); }

uint8_t soar_str_byte(SoarStr *s, int64_t i, const char *loc) {
    if ((uint64_t)i >= (uint64_t)s->len) soar_panic_index(i, s->len, loc);
    return (uint8_t)s->data[i];
}

SoarStr *soar_str_slice(SoarStr *s, int64_t lo, int64_t hi, const char *loc) {
    if (lo < 0 || hi > s->len || lo > hi) {
        char buf[160];
        snprintf(buf, sizeof buf, "text slice %lld..<%lld is out of bounds (length is %lld)", (long long)lo,
                 (long long)hi, (long long)s->len);
        soar_panic(buf, loc);
    }
    return soar_str_new(s->data + lo, hi - lo);
}

SoarStr *soar_str_upper(SoarStr *s) {
    SoarStr *r = soar_str_new(s->data, s->len);
    for (int64_t i = 0; i < r->len; i++) r->data[i] = (char)toupper((unsigned char)r->data[i]);
    return r;
}
SoarStr *soar_str_lower(SoarStr *s) {
    SoarStr *r = soar_str_new(s->data, s->len);
    for (int64_t i = 0; i < r->len; i++) r->data[i] = (char)tolower((unsigned char)r->data[i]);
    return r;
}
static SoarStr *trim_impl(SoarStr *s, int left, int right) {
    int64_t a = 0, b = s->len;
    if (left) while (a < b && isspace((unsigned char)s->data[a])) a++;
    if (right) while (b > a && isspace((unsigned char)s->data[b - 1])) b--;
    return soar_str_new(s->data + a, b - a);
}
SoarStr *soar_str_trim(SoarStr *s) { return trim_impl(s, 1, 1); }
SoarStr *soar_str_trimStart(SoarStr *s) { return trim_impl(s, 1, 0); }
SoarStr *soar_str_trimEnd(SoarStr *s) { return trim_impl(s, 0, 1); }

static int64_t find_impl(SoarStr *s, const char *needle, int64_t n, int64_t from) {
    if (n == 0) return from <= s->len ? from : -1;
    for (int64_t i = from; i + n <= s->len; i++)
        if (s->data[i] == needle[0] && memcmp(s->data + i, needle, (size_t)n) == 0) return i;
    return -1;
}
int64_t soar_str_find(SoarStr *s, SoarStr *t) { return find_impl(s, t->data, t->len, 0); }
bool soar_str_contains(SoarStr *s, SoarStr *t) { return find_impl(s, t->data, t->len, 0) >= 0; }
bool soar_str_contains_char(SoarStr *s, int32_t c) {
    char buf[4];
    int n;
    if (c < 0x80) { buf[0] = (char)c; n = 1; }
    else if (c < 0x800) { buf[0] = (char)(0xC0 | (c >> 6)); buf[1] = (char)(0x80 | (c & 63)); n = 2; }
    else if (c < 0x10000) { buf[0] = (char)(0xE0 | (c >> 12)); buf[1] = (char)(0x80 | ((c >> 6) & 63)); buf[2] = (char)(0x80 | (c & 63)); n = 3; }
    else { buf[0] = (char)(0xF0 | (c >> 18)); buf[1] = (char)(0x80 | ((c >> 12) & 63)); buf[2] = (char)(0x80 | ((c >> 6) & 63)); buf[3] = (char)(0x80 | (c & 63)); n = 4; }
    return find_impl(s, buf, n, 0) >= 0;
}
bool soar_str_startsWith(SoarStr *s, SoarStr *t) { return t->len <= s->len && memcmp(s->data, t->data, (size_t)t->len) == 0; }
bool soar_str_endsWith(SoarStr *s, SoarStr *t) {
    return t->len <= s->len && memcmp(s->data + s->len - t->len, t->data, (size_t)t->len) == 0;
}

SoarStr *soar_str_replace(SoarStr *s, SoarStr *a, SoarStr *b) {
    if (a->len == 0) return soar_str_new(s->data, s->len);
    SoarSB sb;
    soar_sb_init(&sb);
    int64_t i = 0;
    for (;;) {
        int64_t j = find_impl(s, a->data, a->len, i);
        if (j < 0) break;
        soar_sb_cstr(&sb, s->data + i, j - i);
        soar_sb_cstr(&sb, b->data, b->len);
        i = j + a->len;
    }
    soar_sb_cstr(&sb, s->data + i, s->len - i);
    return soar_sb_finish(&sb);
}

SoarList *soar_str_split(SoarStr *s, SoarStr *sep) {
    SoarList *l = soar_list_new(sizeof(void *), soar_drop_ptr_elem, 4);
    int64_t i = 0;
    if (sep->len == 0) {
        for (int64_t k = 0; k < s->len; k++) {
            SoarStr *p = soar_str_new(s->data + k, 1);
            soar_list_push(l, &p);
        }
        return l;
    }
    for (;;) {
        int64_t j = find_impl(s, sep->data, sep->len, i);
        int64_t end = j < 0 ? s->len : j;
        SoarStr *p = soar_str_new(s->data + i, end - i);
        soar_list_push(l, &p);
        if (j < 0) break;
        i = j + sep->len;
    }
    return l;
}

SoarList *soar_str_lines(SoarStr *s) {
    SoarList *l = soar_list_new(sizeof(void *), soar_drop_ptr_elem, 4);
    int64_t i = 0;
    while (i < s->len) {
        int64_t j = i;
        while (j < s->len && s->data[j] != '\n') j++;
        int64_t end = j;
        if (end > i && s->data[end - 1] == '\r') end--;
        SoarStr *p = soar_str_new(s->data + i, end - i);
        soar_list_push(l, &p);
        i = j + 1;
    }
    return l;
}

SoarStr *soar_str_repeat(SoarStr *s, int64_t n) {
    if (n <= 0) return str_alloc(0);
    SoarStr *r = str_alloc(s->len * n);
    for (int64_t i = 0; i < n; i++) memcpy(r->data + i * s->len, s->data, (size_t)s->len);
    return r;
}

/* length in bytes of the UTF-8 sequence starting with byte c (1 for stray continuation bytes) */
static inline int utf8_seq_len(unsigned char c) {
    if (c < 0x80) return 1;
    if ((c >> 5) == 6) return 2;
    if ((c >> 4) == 14) return 3;
    if ((c >> 3) == 30) return 4;
    return 1;
}

static int64_t utf8_count(const char *d, int64_t n) {
    int64_t count = 0;
    for (int64_t i = 0; i < n; i++) count += ((unsigned char)d[i] & 0xC0) != 0x80;
    return count;
}

/* reverses characters (code points), so UTF-8 text stays valid */
SoarStr *soar_str_reverse(SoarStr *s) {
    SoarStr *r = str_alloc(s->len);
    int64_t i = 0;
    while (i < s->len) {
        int n = utf8_seq_len((unsigned char)s->data[i]);
        if (i + n > s->len) n = (int)(s->len - i);
        memcpy(r->data + s->len - i - n, s->data + i, (size_t)n);
        i += n;
    }
    return r;
}

/* pads to a width counted in characters (code points) */
static SoarStr *pad_impl(SoarStr *s, int64_t w, int left) {
    int64_t chars = utf8_count(s->data, s->len);
    if (chars >= w) return soar_str_new(s->data, s->len);
    int64_t pad = w - chars;
    SoarStr *r = str_alloc(s->len + pad);
    if (left) { memset(r->data, ' ', (size_t)pad); memcpy(r->data + pad, s->data, (size_t)s->len); }
    else { memcpy(r->data, s->data, (size_t)s->len); memset(r->data + s->len, ' ', (size_t)pad); }
    return r;
}
SoarStr *soar_str_padLeft(SoarStr *s, int64_t w) { return pad_impl(s, w, 1); }
SoarStr *soar_str_padRight(SoarStr *s, int64_t w) { return pad_impl(s, w, 0); }

/* UTF-8 decoding: returns code point, advances *i */
int32_t soar_utf8_next(SoarStr *s, int64_t *i) {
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

int64_t soar_str_charCount(SoarStr *s) {
    int64_t n = 0;
    for (int64_t i = 0; i < s->len; i++)
        if (((unsigned char)s->data[i] & 0xC0) != 0x80) n++;
    return n;
}

SoarList *soar_str_chars(SoarStr *s) {
    SoarList *l = soar_list_new(4, NULL, s->len);
    int64_t i = 0;
    while (i < s->len) {
        int32_t c = soar_utf8_next(s, &i);
        soar_list_push(l, &c);
    }
    return l;
}

SoarList *soar_str_bytes(SoarStr *s) {
    SoarList *l = soar_list_new(1, NULL, s->len);
    for (int64_t i = 0; i < s->len; i++) soar_list_push(l, &s->data[i]);
    return l;
}

SoarStr *soar_str_from_char(int32_t c) {
    SoarSB sb;
    soar_sb_init(&sb);
    soar_sb_char(&sb, c);
    return soar_sb_finish(&sb);
}

SoarStr *soar_str_from_bytes(SoarList *l) { return soar_str_new(l->data, l->len); }

int64_t soar_str_toInt(SoarStr *s) {
    const char *p = s->data;
    while (isspace((unsigned char)*p)) p++;
    if (!*p) { soar_set_error("cannot convert empty text to a number"); return 0; }
    char *end;
    errno = 0;
    long long v = strtoll(p, &end, 10);
    while (isspace((unsigned char)*end)) end++;
    if (*end || errno) {
        char buf[300];
        snprintf(buf, sizeof buf, "cannot convert \"%.200s\" to an integer", s->data);
        soar_set_error(buf);
        return 0;
    }
    return v;
}

double soar_str_toFloat(SoarStr *s) {
    const char *p = s->data;
    while (isspace((unsigned char)*p)) p++;
    char *end;
    double v = strtod(p, &end);
    while (isspace((unsigned char)*end)) end++;
    if (*end || end == p) {
        char buf[300];
        snprintf(buf, sizeof buf, "cannot convert \"%.200s\" to a number", s->data);
        soar_set_error(buf);
        return 0;
    }
    return v;
}

const char *soar_str_cstr(SoarStr *s) { return s ? s->data : ""; }

/* ------------------------------------------------------------------ string builder */
void soar_sb_init(SoarSB *sb) {
    sb->cap = SOAR_SB_INLINE;
    sb->len = 0;
    sb->buf = sb->small;
}

static void sb_grow_slow(SoarSB *sb, int64_t extra) {
    int64_t c = sb->cap;
    while (sb->len + extra + 1 > c) c *= 2;
    if (sb->buf == sb->small) {
        char *b = (char *)malloc((size_t)c);
        if (!b) soar_panic("out of memory building a string", NULL);
        memcpy(b, sb->small, (size_t)sb->len);
        sb->buf = b;
    } else {
        sb->buf = (char *)realloc(sb->buf, (size_t)c);
        if (!sb->buf) soar_panic("out of memory building a string", NULL);
    }
    sb->cap = c;
}

static inline void sb_grow(SoarSB *sb, int64_t extra) {
    if (__builtin_expect(sb->len + extra + 1 > sb->cap, 0)) sb_grow_slow(sb, extra);
}

static void sb_release(SoarSB *sb) {
    if (sb->buf != sb->small) free(sb->buf);
    sb->buf = NULL;
}

/* decimal digits of v into the end of buf[32]; returns the start */
static char *fmt_u64(char *end, uint64_t v) {
    static const char pairs[] =
        "00010203040506070809101112131415161718192021222324252627282930313233343536373839"
        "40414243444546474849505152535455565758596061626364656667686970717273747576777879"
        "8081828384858687888990919293949596979899";
    char *p = end;
    while (v >= 100) {
        unsigned d = (unsigned)(v % 100) * 2;
        v /= 100;
        *--p = pairs[d + 1];
        *--p = pairs[d];
    }
    if (v >= 10) {
        unsigned d = (unsigned)v * 2;
        *--p = pairs[d + 1];
        *--p = pairs[d];
    } else
        *--p = (char)('0' + v);
    return p;
}

void soar_sb_cstr(SoarSB *sb, const char *s, int64_t n) {
    sb_grow(sb, n);
    memcpy(sb->buf + sb->len, s, (size_t)n);
    sb->len += n;
}

void soar_sb_str(SoarSB *sb, SoarStr *s) { soar_sb_cstr(sb, s->data, s->len); }

void soar_sb_str_quoted(SoarSB *sb, SoarStr *s) {
    soar_sb_cstr(sb, "\"", 1);
    for (int64_t i = 0; i < s->len; i++) {
        char c = s->data[i];
        if (c == '"') soar_sb_cstr(sb, "\\\"", 2);
        else if (c == '\\') soar_sb_cstr(sb, "\\\\", 2);
        else if (c == '\n') soar_sb_cstr(sb, "\\n", 2);
        else if (c == '\t') soar_sb_cstr(sb, "\\t", 2);
        else soar_sb_cstr(sb, &c, 1);
    }
    soar_sb_cstr(sb, "\"", 1);
}

void soar_sb_i64(SoarSB *sb, int64_t v) {
    char buf[32];
    char *end = buf + sizeof buf;
    char *p = fmt_u64(end, v < 0 ? (uint64_t)0 - (uint64_t)v : (uint64_t)v);
    if (v < 0) *--p = '-';
    soar_sb_cstr(sb, p, end - p);
}

void soar_sb_u64(SoarSB *sb, uint64_t v) {
    char buf[32];
    char *end = buf + sizeof buf;
    char *p = fmt_u64(end, v);
    soar_sb_cstr(sb, p, end - p);
}

static int fmt_double(char *buf, size_t sz, double v, int maxprec) {
    if (isnan(v)) return snprintf(buf, sz, "nan");
    if (isinf(v)) return snprintf(buf, sz, v < 0 ? "-inf" : "inf");
    int n = 0;
    for (int p = 1; p <= maxprec; p++) {
        n = snprintf(buf, sz, "%.*g", p, v);
        if (maxprec <= 9 ? (float)strtod(buf, NULL) == (float)v : strtod(buf, NULL) == v) {
            /* like Python's repr: plain notation for exponents in [-4, 16) */
            char *e = strchr(buf, 'e');
            if (e) {
                int ex = atoi(e + 1);
                if (ex >= -4 && ex < 16) {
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

void soar_sb_f64(SoarSB *sb, double v) {
    char buf[64];
    int n = fmt_double(buf, sizeof buf, v, 17);
    soar_sb_cstr(sb, buf, n);
}

void soar_sb_f32(SoarSB *sb, float v) {
    char buf[64];
    int n = fmt_double(buf, sizeof buf, (double)v, 9);
    soar_sb_cstr(sb, buf, n);
}

void soar_sb_char(SoarSB *sb, int32_t c) {
    char b[4];
    int n;
    uint32_t u = (uint32_t)c;
    if (u < 0x80) { b[0] = (char)u; n = 1; }
    else if (u < 0x800) { b[0] = (char)(0xC0 | (u >> 6)); b[1] = (char)(0x80 | (u & 63)); n = 2; }
    else if (u < 0x10000) { b[0] = (char)(0xE0 | (u >> 12)); b[1] = (char)(0x80 | ((u >> 6) & 63)); b[2] = (char)(0x80 | (u & 63)); n = 3; }
    else { b[0] = (char)(0xF0 | (u >> 18)); b[1] = (char)(0x80 | ((u >> 12) & 63)); b[2] = (char)(0x80 | ((u >> 6) & 63)); b[3] = (char)(0x80 | (u & 63)); n = 4; }
    soar_sb_cstr(sb, b, n);
}

void soar_sb_char_quoted(SoarSB *sb, int32_t c) {
    soar_sb_cstr(sb, "'", 1);
    if (c == '\n') soar_sb_cstr(sb, "\\n", 2);
    else if (c == '\'') soar_sb_cstr(sb, "\\'", 2);
    else soar_sb_char(sb, c);
    soar_sb_cstr(sb, "'", 1);
}

void soar_sb_bool(SoarSB *sb, bool b) {
    if (b) soar_sb_cstr(sb, "true", 4);
    else soar_sb_cstr(sb, "false", 5);
}

void soar_sb_ptr(SoarSB *sb, void *p) {
    char buf[32];
    int n = snprintf(buf, sizeof buf, "%p", p);
    soar_sb_cstr(sb, buf, n);
}

SoarStr *soar_sb_finish(SoarSB *sb) {
    SoarStr *s = soar_str_new(sb->buf, sb->len);
    sb_release(sb);
    return s;
}

void soar_sb_println(SoarSB *sb) {
    sb_grow(sb, 1);
    sb->buf[sb->len++] = '\n';
    fwrite(sb->buf, 1, (size_t)sb->len, stdout);
    sb_release(sb);
}

void soar_print_cstr(const char *s, int64_t n) {
    fwrite(s, 1, (size_t)n, stdout);
    fputc('\n', stdout);
}

void soar_write_str(SoarStr *s) { fwrite(s->data, 1, (size_t)s->len, stdout); }
void soar_flush(void) { fflush(stdout); }

/* ------------------------------------------------------------------ input */
SoarStr *soar_read_line(SoarStr *prompt) {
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
    SoarStr *s = soar_str_new(line, n);
    free(line);
    return s;
}

int64_t soar_ask_int(SoarStr *prompt) {
    for (int tries = 0; tries < 100; tries++) {
        SoarStr *s = soar_read_line(prompt);
        if (s->len == 0 && feof(stdin)) { soar_release(s); return 0; }
        char *end;
        long long v = strtoll(s->data, &end, 10);
        int ok = s->len > 0 && *end == 0;
        soar_release(s);
        if (ok) return v;
        fputs("Please enter a whole number.\n", stdout);
    }
    return 0;
}

double soar_ask_float(SoarStr *prompt) {
    for (int tries = 0; tries < 100; tries++) {
        SoarStr *s = soar_read_line(prompt);
        if (s->len == 0 && feof(stdin)) { soar_release(s); return 0; }
        char *end;
        double v = strtod(s->data, &end);
        int ok = s->len > 0 && *end == 0;
        soar_release(s);
        if (ok) return v;
        fputs("Please enter a number.\n", stdout);
    }
    return 0;
}

/* ------------------------------------------------------------------ lists */
static void list_drop(void *p) {
    SoarList *l = (SoarList *)p;
    if (l->edrop)
        for (int64_t i = 0; i < l->len; i++) l->edrop(l->data + i * l->esize);
    free(l->data);
}

SoarList *soar_list_new(int64_t esize, soar_drop_fn edrop, int64_t cap) {
    SoarList *l = (SoarList *)soar_alloc(sizeof(SoarList), list_drop);
    l->esize = esize;
    l->edrop = edrop;
    l->cap = cap > 0 ? cap : 0;
    l->data = l->cap ? (char *)malloc((size_t)(l->cap * (esize ? esize : 1))) : NULL;
    if (l->cap && !l->data) soar_panic("out of memory creating a list", NULL);
    return l;
}

void soar_list_reserve(SoarList *l, int64_t n) {
    if (n <= l->cap) return;
    int64_t c = l->cap ? l->cap : 4;
    while (c < n) c *= 2;
    l->data = (char *)realloc(l->data, (size_t)(c * (l->esize ? l->esize : 1)));
    if (!l->data) soar_panic("out of memory growing a list", NULL);
    l->cap = c;
}

void soar_list_push(SoarList *l, const void *elem) {
    if (l->len == l->cap) soar_list_reserve(l, l->len + 1);
    memcpy(l->data + l->len * l->esize, elem, (size_t)l->esize);
    l->len++;
}

void soar_list_pop(SoarList *l, void *out, const char *loc) {
    if (l->len == 0) soar_panic("pop() on an empty list", loc);
    l->len--;
    memcpy(out, l->data + l->len * l->esize, (size_t)l->esize);
}

void soar_list_insert(SoarList *l, int64_t i, const void *elem, const char *loc) {
    if (i < 0 || i > l->len) soar_panic_index(i, l->len, loc);
    if (l->len == l->cap) soar_list_reserve(l, l->len + 1);
    memmove(l->data + (i + 1) * l->esize, l->data + i * l->esize, (size_t)((l->len - i) * l->esize));
    memcpy(l->data + i * l->esize, elem, (size_t)l->esize);
    l->len++;
}

void soar_list_remove(SoarList *l, int64_t i, void *out, const char *loc) {
    if (i < 0 || i >= l->len) soar_panic_index(i, l->len, loc);
    memcpy(out, l->data + i * l->esize, (size_t)l->esize);
    memmove(l->data + i * l->esize, l->data + (i + 1) * l->esize, (size_t)((l->len - i - 1) * l->esize));
    l->len--;
}

void soar_list_clear(SoarList *l) {
    if (l->edrop)
        for (int64_t i = 0; i < l->len; i++) l->edrop(l->data + i * l->esize);
    l->len = 0;
}

SoarList *soar_list_slice(SoarList *l, int64_t lo, int64_t hi, soar_drop_fn eretain, const char *loc) {
    if (lo < 0 || hi > l->len || lo > hi) {
        char buf[160];
        snprintf(buf, sizeof buf, "slice %lld..<%lld is out of bounds (length is %lld)", (long long)lo,
                 (long long)hi, (long long)l->len);
        soar_panic(buf, loc);
    }
    SoarList *r = soar_list_new(l->esize, l->edrop, hi - lo);
    if (hi > lo) memcpy(r->data, l->data + lo * l->esize, (size_t)((hi - lo) * l->esize));
    r->len = hi - lo;
    if (eretain)
        for (int64_t i = 0; i < r->len; i++) eretain(r->data + i * r->esize);
    return r;
}

SoarList *soar_list_copy(SoarList *l, soar_drop_fn eretain) { return soar_list_slice(l, 0, l->len, eretain, NULL); }

void soar_list_extend(SoarList *l, SoarList *o, soar_drop_fn eretain) {
    int64_t n = o->len, old = l->len;
    soar_list_reserve(l, l->len + n);
    memmove(l->data + l->len * l->esize, o->data, (size_t)(n * l->esize));
    l->len += n;
    if (eretain)
        for (int64_t i = old; i < l->len; i++) eretain(l->data + i * l->esize);
}

SoarList *soar_list_concat(SoarList *a, SoarList *b, soar_drop_fn eretain) {
    SoarList *r = soar_list_copy(a, eretain);
    soar_list_extend(r, b, eretain);
    return r;
}

void soar_list_reverse(SoarList *l) {
    char tmp[256];
    char *t = l->esize <= 256 ? tmp : (char *)malloc((size_t)l->esize);
    for (int64_t i = 0, j = l->len - 1; i < j; i++, j--) {
        memcpy(t, l->data + i * l->esize, (size_t)l->esize);
        memcpy(l->data + i * l->esize, l->data + j * l->esize, (size_t)l->esize);
        memcpy(l->data + j * l->esize, t, (size_t)l->esize);
    }
    if (t != tmp) free(t);
}

void soar_list_swap(SoarList *l, int64_t i, int64_t j, const char *loc) {
    if ((uint64_t)i >= (uint64_t)l->len) soar_panic_index(i, l->len, loc);
    if ((uint64_t)j >= (uint64_t)l->len) soar_panic_index(j, l->len, loc);
    char tmp[256];
    char *t = l->esize <= 256 ? tmp : (char *)malloc((size_t)l->esize);
    memcpy(t, l->data + i * l->esize, (size_t)l->esize);
    memcpy(l->data + i * l->esize, l->data + j * l->esize, (size_t)l->esize);
    memcpy(l->data + j * l->esize, t, (size_t)l->esize);
    if (t != tmp) free(t);
}

void soar_list_resize(SoarList *l, int64_t n, const void *fill, soar_drop_fn eretain) {
    if (n < 0) n = 0;
    if (n < l->len) {
        if (l->edrop)
            for (int64_t i = n; i < l->len; i++) l->edrop(l->data + i * l->esize);
        l->len = n;
        return;
    }
    if (n > l->cap * 2) {
        /* a big jump (e.g. resize of a new list): allocate exactly, no power-of-two slack */
        l->data = (char *)realloc(l->data, (size_t)(n * (l->esize ? l->esize : 1)));
        if (!l->data) soar_panic("out of memory growing a list", NULL);
        l->cap = n;
    } else
        soar_list_reserve(l, n);
    int64_t es = l->esize, from = l->len, count = n - from;
    char *dst = l->data + from * es;
    l->len = n;
    if (count == 0) return;
    if (!fill) {
        memset(dst, 0, (size_t)(count * es));
        return;
    }
    if (eretain) {
        for (int64_t i = 0; i < count; i++) {
            memcpy(dst + i * es, fill, (size_t)es);
            eretain(dst + i * es);
        }
        return;
    }
    /* plain values: a byte pattern fills with memset; otherwise copy one element and
       double the filled region (log2(count) memcpy calls) */
    const unsigned char *f = (const unsigned char *)fill;
    int same = 1;
    for (int64_t b = 1; b < es; b++) same &= f[b] == f[0];
    if (same) {
        memset(dst, f[0], (size_t)(count * es));
        return;
    }
    memcpy(dst, fill, (size_t)es);
    int64_t done = 1;
    while (done < count) {
        int64_t k = done < count - done ? done : count - done;
        memcpy(dst + done * es, dst, (size_t)(k * es));
        done += k;
    }
}

void soar_list_check(SoarList *l, const char *loc) {
    if (l->len == 0) soar_panic("the list is empty", loc);
}

/* ------------------------------------------------------------------ maps */
/* A map keeps one array of hashes next to its slots: 0 marks an empty slot, 1 a removed one,
 * and anything else is the hash of the key there (hashes 0 and 1 are moved up by 2). A probe
 * reads only that array until a hash matches, and the key only then. */
#define H_EMPTY 0
#define H_TOMB 1
#define H_FULL 2

static void map_drop(void *p) {
    SoarMap *m = (SoarMap *)p;
    for (int64_t i = 0; i < m->cap; i++)
        if (m->hashes[i] >= H_FULL) {
            if (m->kdrop) m->kdrop(m->slots + i * m->slot);
            if (m->vdrop) m->vdrop(m->slots + i * m->slot + m->ksize);
        }
    free(m->slots);
    free(m->hashes);
}

static uint64_t key_hash(SoarMap *m, const void *key) {
    uint64_t h;
    if (m->kkind == 1) {
        SoarStr *s = *(SoarStr **)key;
        h = soar_hash_bytes(s->data, s->len);
    } else {
        h = soar_hash_bytes(key, m->ksize);
    }
    return h < H_FULL ? h + H_FULL : h;
}

static bool key_eq(SoarMap *m, const void *a, const void *b) {
    if (m->kkind == 1) return soar_str_eq(*(SoarStr **)a, *(SoarStr **)b);
    return memcmp(a, b, (size_t)m->ksize) == 0;
}

SoarMap *soar_map_new(int32_t kkind, int64_t ksize, int64_t vsize, soar_drop_fn kdrop, soar_drop_fn vdrop) {
    SoarMap *m = (SoarMap *)soar_alloc(sizeof(SoarMap), map_drop);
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

static void map_rehash(SoarMap *m, int64_t ncap) {
    char *os = m->slots;
    uint64_t *oh = m->hashes;
    int64_t oc = m->cap;
    m->slots = (char *)calloc((size_t)ncap, (size_t)m->slot);
    m->hashes = (uint64_t *)calloc((size_t)ncap, sizeof(uint64_t));
    if (!m->slots || !m->hashes) soar_panic("out of memory growing a map", NULL);
    m->cap = ncap;
    m->tomb = 0;
    for (int64_t i = 0; i < oc; i++)
        if (oh[i] >= H_FULL) {
            uint64_t h = oh[i];
            int64_t j = (int64_t)(h & (uint64_t)(ncap - 1));
            while (m->hashes[j] != H_EMPTY) j = (j + 1) & (ncap - 1);
            m->hashes[j] = h;
            memcpy(m->slots + j * m->slot, os + i * m->slot, (size_t)m->slot);
        }
    free(os);
    free(oh);
}

static int64_t map_find(SoarMap *m, const void *key, uint64_t h) {
    if (m->cap == 0) return -1;
    int64_t j = (int64_t)(h & (uint64_t)(m->cap - 1));
    for (int64_t n = 0; n < m->cap; n++) {
        uint64_t s = m->hashes[j];
        if (s == H_EMPTY) return -1;
        if (s == h && key_eq(m, m->slots + j * m->slot, key)) return j;
        j = (j + 1) & (m->cap - 1);
    }
    return -1;
}

void *soar_map_get(SoarMap *m, const void *key) {
    int64_t j = map_find(m, key, key_hash(m, key));
    return j < 0 ? NULL : m->slots + j * m->slot + m->ksize;
}

void *soar_map_slot(SoarMap *m, const void *key, bool *inserted) {
    uint64_t h = key_hash(m, key);
    int64_t j = map_find(m, key, h);
    if (j >= 0) {
        *inserted = false;
        return m->slots + j * m->slot + m->ksize;
    }
    if ((m->len + m->tomb + 1) * 4 > m->cap * 3) map_rehash(m, m->cap ? (m->len * 2 >= m->cap ? m->cap * 2 : m->cap) : 8);
    j = (int64_t)(h & (uint64_t)(m->cap - 1));
    while (m->hashes[j] >= H_FULL) j = (j + 1) & (m->cap - 1);
    if (m->hashes[j] == H_TOMB) m->tomb--;
    m->hashes[j] = h;
    memcpy(m->slots + j * m->slot, key, (size_t)m->ksize);
    memset(m->slots + j * m->slot + m->ksize, 0, (size_t)m->vsize);
    m->len++;
    *inserted = true;
    return m->slots + j * m->slot + m->ksize;
}

bool soar_map_remove(SoarMap *m, const void *key) {
    int64_t j = map_find(m, key, key_hash(m, key));
    if (j < 0) return false;
    if (m->kdrop) m->kdrop(m->slots + j * m->slot);
    if (m->vdrop) m->vdrop(m->slots + j * m->slot + m->ksize);
    m->hashes[j] = H_TOMB;
    m->len--;
    m->tomb++;
    return true;
}

int64_t soar_map_next(SoarMap *m, int64_t i) {
    for (; i < m->cap; i++)
        if (m->hashes[i] >= H_FULL) return i;
    return -1;
}

void *soar_map_key_at(SoarMap *m, int64_t i) { return m->slots + i * m->slot; }
void *soar_map_val_at(SoarMap *m, int64_t i) { return m->slots + i * m->slot + m->ksize; }

void soar_map_clear(SoarMap *m) {
    for (int64_t i = 0; i < m->cap; i++)
        if (m->hashes[i] >= H_FULL) {
            if (m->kdrop) m->kdrop(m->slots + i * m->slot);
            if (m->vdrop) m->vdrop(m->slots + i * m->slot + m->ksize);
        }
    if (m->cap) memset(m->hashes, 0, (size_t)m->cap * sizeof(uint64_t));
    m->len = 0;
    m->tomb = 0;
}

SoarList *soar_map_keys(SoarMap *m, soar_drop_fn kretain) {
    SoarList *l = soar_list_new(m->ksize, m->kdrop, m->len);
    for (int64_t i = 0; i < m->cap; i++)
        if (m->hashes[i] >= H_FULL) {
            soar_list_push(l, m->slots + i * m->slot);
            if (kretain) kretain(l->data + (l->len - 1) * l->esize);
        }
    return l;
}

SoarList *soar_map_values(SoarMap *m, soar_drop_fn vretain) {
    SoarList *l = soar_list_new(m->vsize, m->vdrop, m->len);
    for (int64_t i = 0; i < m->cap; i++)
        if (m->hashes[i] >= H_FULL) {
            soar_list_push(l, m->slots + i * m->slot + m->ksize);
            if (vretain) vretain(l->data + (l->len - 1) * l->esize);
        }
    return l;
}

/* ------------------------------------------------------------------ numbers */
int64_t soar_ipow(int64_t b, int64_t e, const char *loc) {
    if (e < 0) soar_panic("negative exponent for an integer power (use floats)", loc);
    int64_t r = 1;
    while (e) {
        if (e & 1) r *= b;
        b *= b;
        e >>= 1;
    }
    return r;
}

double soar_fmod(double a, double b) { return fmod(a, b); }

/* ------------------------------------------------------------------ process */
SoarList *soar_args(void) {
    SoarList *l = soar_list_new(sizeof(void *), soar_drop_ptr_elem, g_argc);
    for (int i = 0; i < g_argc; i++) {
        SoarStr *s = soar_str_from_cstr(g_argv[i]);
        soar_list_push(l, &s);
    }
    return l;
}

#ifdef _WIN32
SoarStr *soar_getenv(SoarStr *name) {
    wchar_t *wn = soar_wide(name->data);
    const wchar_t *v = _wgetenv(wn);
    free(wn);
    if (!v) return soar_str_from_cstr(NULL);
    char *u = soar_utf8(v);
    SoarStr *s = soar_str_from_cstr(u);
    free(u);
    return s;
}
#else
SoarStr *soar_getenv(SoarStr *name) { return soar_str_from_cstr(getenv(name->data)); }
#endif
int64_t soar_system(SoarStr *cmd) {
    fflush(stdout);
    return system(cmd->data);
}

/* ------------------------------------------------------------------ sorting numbers
   `sort` on a list of numbers calls these (the compiler picks the element type). Pattern-
   defeating quicksort, simplified: the pivot is a median of three, or of three medians of
   three on more than 128 elements; branchless Lomuto partitioning, so random data causes
   no branch mispredictions; runs equal to the previous pivot are grouped in one pass;
   insertion sort below 24 elements; heapsort when recursion gets too deep, so the worst
   case is O(n log n). In place, no allocation, not stable. Comparisons use `<` only (NaN
   stays bounded). */
#define DEFINE_SOAR_SORT(NAME, T)                                                              \
    static void NAME##_insertion(T *a, int64_t n) {                                            \
        for (int64_t i = 1; i < n; i++) {                                                      \
            T x = a[i];                                                                        \
            int64_t j = i;                                                                     \
            while (j > 0 && x < a[j - 1]) { a[j] = a[j - 1]; j--; }                            \
            a[j] = x;                                                                          \
        }                                                                                      \
    }                                                                                          \
    static void NAME##_sift(T *a, int64_t root, int64_t n) {                                   \
        for (;;) {                                                                             \
            int64_t c = 2 * root + 1;                                                          \
            if (c >= n) return;                                                                \
            if (c + 1 < n && a[c] < a[c + 1]) c++;                                             \
            if (!(a[root] < a[c])) return;                                                     \
            T t = a[root]; a[root] = a[c]; a[c] = t;                                           \
            root = c;                                                                          \
        }                                                                                      \
    }                                                                                          \
    static void NAME##_heapsort(T *a, int64_t n) {                                             \
        for (int64_t k = n / 2 - 1; k >= 0; k--) NAME##_sift(a, k, n);                         \
        for (int64_t e = n - 1; e > 0; e--) {                                                  \
            T t = a[0]; a[0] = a[e]; a[e] = t;                                                 \
            NAME##_sift(a, 0, e);                                                              \
        }                                                                                      \
    }                                                                                          \
    /* branchless Lomuto (as in Orson Peters' write-up): partitions a[1..n) by the pivot a[0]; \
       LE chooses `x <= pivot` instead of `x < pivot`. Moves the pivot to its final place and   \
       returns that index. One comparison and two moves per element, no branch on the data. */  \
    static int64_t NAME##_lomuto(T *a, int64_t n, int le) {                                    \
        T pivot = a[0];                                                                        \
        T *v = a + 1;                                                                          \
        int64_t len = n - 1, lt = 0;                                                           \
        if (len > 0) {                                                                         \
            T hole = v[0];                                                                     \
            int64_t gap = 0;                                                                   \
            if (le) {                                                                          \
                for (int64_t i = 1; i < len; i++) {                                            \
                    T x = v[i];                                                                \
                    v[gap] = v[lt];                                                            \
                    v[lt] = x;                                                                 \
                    gap = i;                                                                   \
                    lt += !(pivot < x);                                                        \
                }                                                                              \
                v[gap] = v[lt]; v[lt] = hole; lt += !(pivot < hole);                           \
            } else {                                                                           \
                for (int64_t i = 1; i < len; i++) {                                            \
                    T x = v[i];                                                                \
                    v[gap] = v[lt];                                                            \
                    v[lt] = x;                                                                 \
                    gap = i;                                                                   \
                    lt += x < pivot;                                                           \
                }                                                                              \
                v[gap] = v[lt]; v[lt] = hole; lt += hole < pivot;                              \
            }                                                                                  \
        }                                                                                      \
        a[0] = a[lt]; a[lt] = pivot;                                                           \
        return lt;                                                                             \
    }                                                                                          \
    static inline void NAME##_sort3(T *a, int64_t i, int64_t j, int64_t k) {                   \
        if (a[j] < a[i]) { T t = a[i]; a[i] = a[j]; a[j] = t; }                                \
        if (a[k] < a[j]) {                                                                     \
            T t = a[j]; a[j] = a[k]; a[k] = t;                                                 \
            if (a[j] < a[i]) { t = a[i]; a[i] = a[j]; a[j] = t; }                              \
        }                                                                                      \
    }                                                                                          \
    static void NAME##_loop(T *a, int64_t n, int depth, int leftmost) {                        \
        while (n > 24) {                                                                       \
            if (depth-- == 0) { NAME##_heapsort(a, n); return; }                               \
            int64_t m = n / 2;                                                                 \
            if (n > 128) { /* Tukey's ninther: the median of three medians of three */         \
                int64_t s = n / 8;                                                             \
                NAME##_sort3(a, 0, s, 2 * s);                                                  \
                NAME##_sort3(a, m - s, m, m + s);                                              \
                NAME##_sort3(a, n - 1 - 2 * s, n - 1 - s, n - 1);                              \
                NAME##_sort3(a, s, m, n - 1 - s);                                              \
            } else {                                                                           \
                NAME##_sort3(a, 0, m, n - 1);                                                  \
            }                                                                                  \
            { T t = a[0]; a[0] = a[m]; a[m] = t; } /* median first */                          \
            if (!leftmost && !(a[-1] < a[0])) {                                                \
                /* equal to the previous pivot: group the equal run, which is in place */      \
                int64_t p = NAME##_lomuto(a, n, 1);                                            \
                a += p + 1; n -= p + 1;                                                        \
                continue;                                                                      \
            }                                                                                  \
            int64_t p = NAME##_lomuto(a, n, 0);                                                \
            if (p < n - p - 1) {                                                               \
                NAME##_loop(a, p, depth, leftmost);                                            \
                a += p + 1; n -= p + 1; leftmost = 0;                                          \
            } else {                                                                           \
                NAME##_loop(a + p + 1, n - p - 1, depth, 0);                                   \
                n = p;                                                                         \
            }                                                                                  \
        }                                                                                      \
        NAME##_insertion(a, n);                                                                \
    }                                                                                          \
    void NAME(SoarList *l) {                                                                   \
        int64_t n = l->len;                                                                    \
        if (n < 2) return;                                                                     \
        T *a = (T *)l->data;                                                                   \
        /* already in order, or strictly descending: one pass, which random data leaves     \
           after a few elements */                                                             \
        int64_t i = 1;                                                                         \
        if (a[1] < a[0]) {                                                                     \
            while (i < n && a[i] < a[i - 1]) i++;                                              \
            if (i == n) {                                                                      \
                for (int64_t lo = 0, hi = n - 1; lo < hi; lo++, hi--) {                        \
                    T t = a[lo]; a[lo] = a[hi]; a[hi] = t;                                     \
                }                                                                              \
                return;                                                                        \
            }                                                                                  \
        } else {                                                                               \
            while (i < n && !(a[i] < a[i - 1])) i++;                                           \
            if (i == n) return;                                                                \
        }                                                                                      \
        int depth = 2;                                                                         \
        for (int64_t m = n; m > 1; m >>= 1) depth += 2;                                        \
        NAME##_loop(a, n, depth, 1);                                                           \
    }

DEFINE_SOAR_SORT(soar_sort_i64, int64_t)
DEFINE_SOAR_SORT(soar_sort_i32, int32_t)
DEFINE_SOAR_SORT(soar_sort_i16, int16_t)
DEFINE_SOAR_SORT(soar_sort_i8, int8_t)
DEFINE_SOAR_SORT(soar_sort_u64, uint64_t)
DEFINE_SOAR_SORT(soar_sort_u32, uint32_t)
DEFINE_SOAR_SORT(soar_sort_u16, uint16_t)
DEFINE_SOAR_SORT(soar_sort_u8, uint8_t)
DEFINE_SOAR_SORT(soar_sort_f64, double)
DEFINE_SOAR_SORT(soar_sort_f32, float)
