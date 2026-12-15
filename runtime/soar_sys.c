/* Soarer system runtime: threads, thread pool, futures, channels, sync primitives,
 * time, randomness and the file system. */
/* glibc declares dladdr, pthread_getattr_np, accept4 etc. only with _GNU_SOURCE */
#if defined(__linux__) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif
#include "soar_rt.h"

#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <fcntl.h>
#include <limits.h>
#ifdef _WIN32
#include "soar_win.h"
#else
#include <dirent.h>
#include <pthread.h>
#include <sys/stat.h>
#include <unistd.h>
#include <signal.h>
#include <poll.h>
#include <spawn.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <sys/resource.h>
#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif

extern char **environ;
#endif

extern void soar_drop_ptr_elem(void *slot);
extern void soar_set_error_obj(void *e);

/* ------------------------------------------------------------------ thread pool */
typedef struct Job {
    void (*run)(void *arg);
    void *arg;
    struct Job *next;
} Job;

static pthread_mutex_t pool_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t pool_cv = PTHREAD_COND_INITIALIZER;
static Job *pool_head, *pool_tail;
static int pool_threads = 0;
static pthread_once_t pool_once = PTHREAD_ONCE_INIT;

static void *worker_main(void *unused) {
    soar_thread_setup();
    (void)unused;
    for (;;) {
        pthread_mutex_lock(&pool_mu);
        while (!pool_head) pthread_cond_wait(&pool_cv, &pool_mu);
        Job *j = pool_head;
        pool_head = j->next;
        if (!pool_head) pool_tail = NULL;
        pthread_mutex_unlock(&pool_mu);
        j->run(j->arg);
        free(j);
    }
    return NULL;
}

int64_t soar_cpu_count(void) {
#ifdef _WIN32
    DWORD n = GetActiveProcessorCount(ALL_PROCESSOR_GROUPS);
    return n > 0 ? (int64_t)n : 1;
#else
    long n = sysconf(_SC_NPROCESSORS_ONLN);
    return n > 0 ? n : 1;
#endif
}

static void pool_start(void) {
    soar_mark_threaded();
    int n = (int)soar_cpu_count();
    const char *env = getenv("SOARER_THREADS");
    if (env && atoi(env) > 0) n = atoi(env);
    if (n < 2) n = 2;
    pool_threads = n;
    for (int i = 0; i < n; i++) {
        pthread_t t;
        pthread_attr_t a;
        pthread_attr_init(&a);
        pthread_attr_setstacksize(&a, 8 << 20);
        pthread_create(&t, &a, worker_main, NULL);
        pthread_detach(t);
        pthread_attr_destroy(&a);
    }
}

static void pool_submit(void (*run)(void *), void *arg) {
    pthread_once(&pool_once, pool_start);
    Job *j = (Job *)malloc(sizeof(Job));
    j->run = run;
    j->arg = arg;
    j->next = NULL;
    pthread_mutex_lock(&pool_mu);
    if (pool_tail) pool_tail->next = j;
    else pool_head = j;
    pool_tail = j;
    pthread_cond_signal(&pool_cv);
    pthread_mutex_unlock(&pool_mu);
}

/* run one queued job on the calling thread (helps avoid deadlock in nested parallelism) */
static int pool_help(void) {
    pthread_mutex_lock(&pool_mu);
    Job *j = pool_head;
    if (j) {
        pool_head = j->next;
        if (!pool_head) pool_tail = NULL;
    }
    pthread_mutex_unlock(&pool_mu);
    if (!j) return 0;
    j->run(j->arg);
    free(j);
    return 1;
}

/* ------------------------------------------------------------------ structured parallelism */
typedef struct Group {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    int64_t pending;
    void *err;
} Group;

static void group_done(Group *g) {
    void *e = soar_err;
    soar_err = NULL;
    pthread_mutex_lock(&g->mu);
    if (e) {
        if (!g->err) g->err = e;
        else soar_release(e);
    }
    g->pending--;
    if (g->pending == 0) pthread_cond_broadcast(&g->cv);
    pthread_mutex_unlock(&g->mu);
}

static void group_wait(Group *g) {
    for (;;) {
        pthread_mutex_lock(&g->mu);
        int64_t p = g->pending;
        pthread_mutex_unlock(&g->mu);
        if (p == 0) break;
        if (!pool_help()) {
            pthread_mutex_lock(&g->mu);
            if (g->pending > 0) {
                struct timespec ts;
                clock_gettime(CLOCK_REALTIME, &ts);
                ts.tv_nsec += 200000;
                if (ts.tv_nsec >= 1000000000) { ts.tv_sec++; ts.tv_nsec -= 1000000000; }
                pthread_cond_timedwait(&g->cv, &g->mu, &ts);
            }
            pthread_mutex_unlock(&g->mu);
        }
    }
    if (g->err) soar_set_error_obj(g->err);
}

typedef struct RunArg {
    SoarClosure c;
    Group *g;
} RunArg;

static void run_closure(void *p) {
    RunArg *a = (RunArg *)p;
    ((void (*)(void *))a->c.fn)(a->c.env);
    group_done(a->g);
}

/* Run n closures (each `void f(env)`) concurrently and wait for all. */
void soar_parallel_run(int64_t n, SoarClosure *cs) {
    Group g;
    pthread_mutex_init(&g.mu, NULL);
    pthread_cond_init(&g.cv, NULL);
    g.pending = n;
    g.err = NULL;
    RunArg *args = (RunArg *)malloc(sizeof(RunArg) * (size_t)n);
    for (int64_t i = 1; i < n; i++) {
        args[i].c = cs[i];
        args[i].g = &g;
        pool_submit(run_closure, &args[i]);
    }
    if (n > 0) {
        args[0].c = cs[0];
        args[0].g = &g;
        run_closure(&args[0]);
    }
    group_wait(&g);
    free(args);
    pthread_mutex_destroy(&g.mu);
    pthread_cond_destroy(&g.cv);
}

typedef struct ForArg {
    void (*fn)(void *env, int64_t i);
    void *env;
    int64_t n, chunk;
    int64_t next;
    Group *g;
} ForArg;

static void run_chunks(void *p) {
    ForArg *a = (ForArg *)p;
    for (;;) {
        int64_t start = __atomic_fetch_add(&a->next, a->chunk, __ATOMIC_RELAXED);
        if (start >= a->n) break;
        int64_t end = start + a->chunk < a->n ? start + a->chunk : a->n;
        for (int64_t i = start; i < end; i++) {
            a->fn(a->env, i);
            if (soar_err) break;
        }
        if (soar_err) break;
    }
    group_done(a->g);
}

/* parallel for: calls fn(env, i) for i in [0, n) using all cores */
void soar_parallel_for(int64_t n, void *fn, void *env) {
    if (n <= 0) return;
    pthread_once(&pool_once, pool_start);
    int64_t workers = pool_threads;
    if (n < 2 || workers < 2) {
        for (int64_t i = 0; i < n; i++) {
            ((void (*)(void *, int64_t))fn)(env, i);
            if (soar_err) return;
        }
        return;
    }
    Group g;
    pthread_mutex_init(&g.mu, NULL);
    pthread_cond_init(&g.cv, NULL);
    int64_t tasks = workers < n ? workers : n;
    g.pending = tasks;
    g.err = NULL;
    ForArg a;
    a.fn = (void (*)(void *, int64_t))fn;
    a.env = env;
    a.n = n;
    a.chunk = n / (tasks * 8);
    if (a.chunk < 1) a.chunk = 1;
    a.next = 0;
    a.g = &g;
    for (int64_t t = 1; t < tasks; t++) pool_submit(run_chunks, &a);
    run_chunks(&a);
    group_wait(&g);
    pthread_mutex_destroy(&g.mu);
    pthread_cond_destroy(&g.cv);
}

/* ------------------------------------------------------------------ futures */
typedef struct SoarFuture {
    SoarHdr h;
    pthread_mutex_t mu;
    pthread_cond_t cv;
    int state; /* 0 pending, 1 done */
    void *err;
    void (*thunk)(SoarClosure *, void *out);
    SoarClosure c;
    int64_t rsize;
    soar_drop_fn rdrop;
    char result[];
} SoarFuture;

static void future_drop(void *p) {
    SoarFuture *f = (SoarFuture *)p;
    if (f->state == 1 && f->rdrop && !f->err) f->rdrop(f->result);
    if (f->err) soar_release(f->err);
    if (f->c.env) soar_release(f->c.env);
    pthread_mutex_destroy(&f->mu);
    pthread_cond_destroy(&f->cv);
}

static void future_run(void *p) {
    SoarFuture *f = (SoarFuture *)p;
    f->thunk(&f->c, f->result);
    void *e = soar_err;
    soar_err = NULL;
    pthread_mutex_lock(&f->mu);
    f->err = e;
    f->state = 1;
    pthread_cond_broadcast(&f->cv);
    pthread_mutex_unlock(&f->mu);
    soar_release(f);
}

void *soar_spawn(void *thunk, SoarClosure *c, int64_t rsize, soar_drop_fn rdrop) {
    SoarFuture *f = (SoarFuture *)soar_alloc((int64_t)sizeof(SoarFuture) + (rsize > 0 ? rsize : 1), future_drop);
    pthread_mutex_init(&f->mu, NULL);
    pthread_cond_init(&f->cv, NULL);
    f->thunk = (void (*)(SoarClosure *, void *))thunk;
    f->c = *c; /* ownership of env moves into the future */
    f->rsize = rsize;
    f->rdrop = rdrop;
    f->h.rc += 1; /* one for the caller, one for the job (keeps the size class bits) */
    pool_submit(future_run, f);
    return f;
}

void *soar_future_wait(void *fp) {
    SoarFuture *f = (SoarFuture *)fp;
    for (;;) {
        pthread_mutex_lock(&f->mu);
        int st = f->state;
        pthread_mutex_unlock(&f->mu);
        if (st) break;
        if (!pool_help()) {
            pthread_mutex_lock(&f->mu);
            if (!f->state) {
                struct timespec ts;
                clock_gettime(CLOCK_REALTIME, &ts);
                ts.tv_nsec += 500000;
                if (ts.tv_nsec >= 1000000000) { ts.tv_sec++; ts.tv_nsec -= 1000000000; }
                pthread_cond_timedwait(&f->cv, &f->mu, &ts);
            }
            pthread_mutex_unlock(&f->mu);
        }
    }
    if (f->err) {
        soar_retain(f->err);
        soar_set_error_obj(f->err);
    }
    return f->result;
}

bool soar_future_done(void *fp) {
    SoarFuture *f = (SoarFuture *)fp;
    pthread_mutex_lock(&f->mu);
    int st = f->state;
    pthread_mutex_unlock(&f->mu);
    return st != 0;
}

/* ------------------------------------------------------------------ channels */
typedef struct SoarChan {
    SoarHdr h;
    pthread_mutex_t mu;
    pthread_cond_t not_empty, not_full;
    int64_t esize, cap, head, count;
    int closed;
    soar_drop_fn edrop;
    char *buf;
} SoarChan;

static void chan_drop(void *p) {
    SoarChan *c = (SoarChan *)p;
    if (c->edrop)
        for (int64_t i = 0; i < c->count; i++) c->edrop(c->buf + ((c->head + i) % c->cap) * c->esize);
    free(c->buf);
    pthread_mutex_destroy(&c->mu);
    pthread_cond_destroy(&c->not_empty);
    pthread_cond_destroy(&c->not_full);
}

void *soar_chan_new(int64_t esize, soar_drop_fn edrop, int64_t cap) {
    SoarChan *c = (SoarChan *)soar_alloc(sizeof(SoarChan), chan_drop);
    pthread_mutex_init(&c->mu, NULL);
    pthread_cond_init(&c->not_empty, NULL);
    pthread_cond_init(&c->not_full, NULL);
    c->esize = esize ? esize : 1;
    c->cap = cap > 0 ? cap : 64;
    c->edrop = edrop;
    c->buf = (char *)malloc((size_t)(c->cap * c->esize));
    return c;
}

void soar_chan_send(void *cp, const void *elem) {
    SoarChan *c = (SoarChan *)cp;
    pthread_mutex_lock(&c->mu);
    while (c->count == c->cap && !c->closed) pthread_cond_wait(&c->not_full, &c->mu);
    if (c->closed) {
        pthread_mutex_unlock(&c->mu);
        if (c->edrop) c->edrop((void *)elem);
        soar_set_error("send on a closed channel");
        return;
    }
    memcpy(c->buf + ((c->head + c->count) % c->cap) * c->esize, elem, (size_t)c->esize);
    c->count++;
    pthread_cond_signal(&c->not_empty);
    pthread_mutex_unlock(&c->mu);
}

bool soar_chan_receive(void *cp, void *out) {
    SoarChan *c = (SoarChan *)cp;
    pthread_mutex_lock(&c->mu);
    while (c->count == 0 && !c->closed) pthread_cond_wait(&c->not_empty, &c->mu);
    if (c->count == 0) {
        pthread_mutex_unlock(&c->mu);
        return false;
    }
    memcpy(out, c->buf + c->head * c->esize, (size_t)c->esize);
    c->head = (c->head + 1) % c->cap;
    c->count--;
    pthread_cond_signal(&c->not_full);
    pthread_mutex_unlock(&c->mu);
    return true;
}

void soar_chan_close(void *cp) {
    SoarChan *c = (SoarChan *)cp;
    pthread_mutex_lock(&c->mu);
    c->closed = 1;
    pthread_cond_broadcast(&c->not_empty);
    pthread_cond_broadcast(&c->not_full);
    pthread_mutex_unlock(&c->mu);
}

/* ------------------------------------------------------------------ sync primitives */
void *soar_mutex_new(void) {
    pthread_mutex_t *m = (pthread_mutex_t *)malloc(sizeof(pthread_mutex_t));
    pthread_mutex_init(m, NULL);
    return m;
}
void soar_mutex_lock(void *m) { pthread_mutex_lock((pthread_mutex_t *)m); }
void soar_mutex_unlock(void *m) { pthread_mutex_unlock((pthread_mutex_t *)m); }
bool soar_mutex_trylock(void *m) { return pthread_mutex_trylock((pthread_mutex_t *)m) == 0; }
void soar_mutex_free(void *m) {
    pthread_mutex_destroy((pthread_mutex_t *)m);
    free(m);
}

typedef struct Sema {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    int64_t count;
} Sema;
void *soar_sema_new(int64_t n) {
    Sema *s = (Sema *)malloc(sizeof(Sema));
    pthread_mutex_init(&s->mu, NULL);
    pthread_cond_init(&s->cv, NULL);
    s->count = n;
    return s;
}
void soar_sema_acquire(void *p) {
    Sema *s = (Sema *)p;
    pthread_mutex_lock(&s->mu);
    while (s->count <= 0) pthread_cond_wait(&s->cv, &s->mu);
    s->count--;
    pthread_mutex_unlock(&s->mu);
}
void soar_sema_release(void *p) {
    Sema *s = (Sema *)p;
    pthread_mutex_lock(&s->mu);
    s->count++;
    pthread_cond_signal(&s->cv);
    pthread_mutex_unlock(&s->mu);
}
void soar_sema_free(void *p) {
    Sema *s = (Sema *)p;
    pthread_mutex_destroy(&s->mu);
    pthread_cond_destroy(&s->cv);
    free(s);
}

void *soar_atomic_new(int64_t v) {
    int64_t *p = (int64_t *)malloc(sizeof(int64_t));
    *p = v;
    return p;
}
int64_t soar_atomic_load(void *p) { return __atomic_load_n((int64_t *)p, __ATOMIC_SEQ_CST); }
void soar_atomic_store(void *p, int64_t v) { __atomic_store_n((int64_t *)p, v, __ATOMIC_SEQ_CST); }
int64_t soar_atomic_add(void *p, int64_t v) { return __atomic_add_fetch((int64_t *)p, v, __ATOMIC_SEQ_CST); }
bool soar_atomic_cas(void *p, int64_t expect, int64_t want) {
    return __atomic_compare_exchange_n((int64_t *)p, &expect, want, false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
}
int64_t soar_atomic_swap(void *p, int64_t v) { return __atomic_exchange_n((int64_t *)p, v, __ATOMIC_SEQ_CST); }
void soar_atomic_free(void *p) { free(p); }

/* raw pointer atomics for unsafe code */
int64_t soar_atomic_add_ptr(int64_t *p, int64_t v) { return __atomic_add_fetch(p, v, __ATOMIC_SEQ_CST); }
void soar_fence(void) { __atomic_thread_fence(__ATOMIC_SEQ_CST); }

/* thread-local storage slots for Soarer code */
static pthread_key_t tls_keys[64];
static int tls_count = 0;
static pthread_mutex_t tls_mu = PTHREAD_MUTEX_INITIALIZER;
int64_t soar_tls_new(void) {
    pthread_mutex_lock(&tls_mu);
    int i = tls_count++;
    pthread_key_create(&tls_keys[i], NULL);
    pthread_mutex_unlock(&tls_mu);
    return i;
}
void soar_tls_set(int64_t k, int64_t v) { pthread_setspecific(tls_keys[k], (void *)(intptr_t)v); }
int64_t soar_tls_get(int64_t k) { return (int64_t)(intptr_t)pthread_getspecific(tls_keys[k]); }

typedef struct ThreadArg {
    SoarClosure c;
} ThreadArg;
static void *thread_tramp(void *p) {
    ThreadArg *a = (ThreadArg *)p;
    soar_thread_setup();
    ((void (*)(void *))a->c.fn)(a->c.env);
    if (a->c.env) soar_release(a->c.env);
    if (soar_err) { soar_release(soar_err); soar_err = NULL; }
    free(a);
    soar_small_flush();
    return NULL;
}
/* start a dedicated OS thread running a closure; returns a handle for join */
void *soar_thread_start(SoarClosure *c) {
    ThreadArg *a = (ThreadArg *)malloc(sizeof(ThreadArg));
    a->c = *c;
    if (a->c.env) soar_retain(a->c.env);
    pthread_t *t = (pthread_t *)malloc(sizeof(pthread_t));
    soar_mark_threaded();
    pthread_create(t, NULL, thread_tramp, a);
    return t;
}
void soar_thread_join(void *t) {
    pthread_join(*(pthread_t *)t, NULL);
    free(t);
}

/* ------------------------------------------------------------------ time */
double soar_clock(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

/* ------------------------------------------------------------------ wall-clock time */
double soar_time_now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

/* matches `shape DateTime` in time.soar: eight ints */
typedef struct SoarDateTime {
    int64_t year, month, day, hour, minute, second, weekday, yearday;
} SoarDateTime;

void soar_time_split(double t, bool utc, SoarDateTime *out) {
    time_t s = (time_t)floor(t);
    struct tm tm;
    if (utc) gmtime_r(&s, &tm);
    else localtime_r(&s, &tm);
    out->year = tm.tm_year + 1900;
    out->month = tm.tm_mon + 1;
    out->day = tm.tm_mday;
    out->hour = tm.tm_hour;
    out->minute = tm.tm_min;
    out->second = tm.tm_sec;
    out->weekday = tm.tm_wday;
    out->yearday = tm.tm_yday + 1;
}

double soar_time_join(SoarDateTime *d, bool utc) {
    struct tm tm;
    memset(&tm, 0, sizeof tm);
    tm.tm_year = (int)d->year - 1900;
    tm.tm_mon = (int)d->month - 1;
    tm.tm_mday = (int)d->day;
    tm.tm_hour = (int)d->hour;
    tm.tm_min = (int)d->minute;
    tm.tm_sec = (int)d->second;
    tm.tm_isdst = -1;
    time_t s = utc ? timegm(&tm) : mktime(&tm);
    return (double)s;
}

SoarStr *soar_time_format(double t, SoarStr *pattern, bool utc) {
    time_t s = (time_t)floor(t);
    struct tm tm;
    if (utc) gmtime_r(&s, &tm);
    else localtime_r(&s, &tm);
    char buf[512];
    size_t n = strftime(buf, sizeof buf, pattern->data, &tm);
    return soar_str_new(buf, (int64_t)n);
}

int64_t soar_clock_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

void soar_sleep(double secs) {
    if (secs <= 0) return;
    fflush(stdout);
    struct timespec ts;
    ts.tv_sec = (time_t)secs;
    ts.tv_nsec = (long)((secs - (double)ts.tv_sec) * 1e9);
#ifdef _WIN32
    nanosleep(&ts, NULL);
#else
    while (nanosleep(&ts, &ts) == -1 && errno == EINTR) {
    }
#endif
}

/* ------------------------------------------------------------------ random (xoshiro256**) */
static _Thread_local uint64_t rs[4];
static _Thread_local int rs_init = 0;
static uint64_t rotl(uint64_t x, int k) { return (x << k) | (x >> (64 - k)); }
static uint64_t splitmix(uint64_t *x) {
    uint64_t z = (*x += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}
void soar_seed(uint64_t s) {
    for (int i = 0; i < 4; i++) rs[i] = splitmix(&s);
    rs_init = 1;
}
uint64_t soar_random_u64(void) {
    if (!rs_init) soar_seed((uint64_t)soar_clock_ns() ^ (uint64_t)(uintptr_t)&rs);
    uint64_t r = rotl(rs[1] * 5, 7) * 9, t = rs[1] << 17;
    rs[2] ^= rs[0];
    rs[3] ^= rs[1];
    rs[1] ^= rs[2];
    rs[0] ^= rs[3];
    rs[2] ^= t;
    rs[3] = rotl(rs[3], 45);
    return r;
}
double soar_random(void) { return (double)(soar_random_u64() >> 11) * 0x1.0p-53; }
int64_t soar_random_int(int64_t lo, int64_t hi) {
    if (hi < lo) { int64_t t = lo; lo = hi; hi = t; }
    uint64_t span = (uint64_t)(hi - lo) + 1;
    if (span == 0) return (int64_t)soar_random_u64();
    return lo + (int64_t)(soar_random_u64() % span);
}

/* ------------------------------------------------------------------ files */
#ifdef _WIN32
/* paths are UTF-8; the "W" functions take UTF-16 */
static FILE *u_fopen(const char *path, const char *mode) {
    wchar_t *wp = soar_wide(path), *wm = soar_wide(mode);
    FILE *f = _wfopen(wp, wm);
    free(wp);
    free(wm);
    return f;
}
typedef struct _stat64 soar_stat_t;
static int u_stat(const char *path, soar_stat_t *st) {
    wchar_t *wp = soar_wide(path);
    size_t n = wcslen(wp);
    /* _wstat64 refuses a folder written with a trailing slash */
    while (n > 1 && (wp[n - 1] == L'/' || wp[n - 1] == L'\\') && wp[n - 2] != L':') wp[--n] = 0;
    int r = _wstat64(wp, st);
    free(wp);
    return r;
}
#define S_ISDIR(m) (((m) & _S_IFMT) == _S_IFDIR)
static int u_remove(const char *path) {
    wchar_t *wp = soar_wide(path);
    int r = _wremove(wp);
    if (r != 0 && RemoveDirectoryW(wp)) r = 0;
    free(wp);
    return r;
}
static int u_mkdir(const char *path) {
    wchar_t *wp = soar_wide(path);
    int r = _wmkdir(wp);
    free(wp);
    return r;
}
/* like POSIX rename: an existing target is replaced */
static int u_rename(const char *from, const char *to) {
    wchar_t *wf = soar_wide(from), *wt = soar_wide(to);
    BOOL ok = MoveFileExW(wf, wt, MOVEFILE_REPLACE_EXISTING | MOVEFILE_COPY_ALLOWED);
    free(wf);
    free(wt);
    if (!ok) errno = GetLastError() == ERROR_ACCESS_DENIED ? EACCES : ENOENT;
    return ok ? 0 : -1;
}
#else
#define u_fopen fopen
typedef struct stat soar_stat_t;
#define u_stat stat
#define u_remove remove
#define u_mkdir(p) mkdir((p), 0755)
#define u_rename rename
#endif

SoarStr *soar_file_read(SoarStr *path) {
    FILE *f = u_fopen(path->data, "rb");
    if (!f) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot open file \"%.400s\": %s", path->data, strerror(errno));
        soar_set_error(buf);
        return soar_str_new("", 0);
    }
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (n < 0) n = 0;
    SoarStr *s = soar_str_new("", 0);
    soar_release(s);
    char *data = (char *)malloc((size_t)n + 1);
    size_t got = fread(data, 1, (size_t)n, f);
    fclose(f);
    s = soar_str_new(data, (int64_t)got);
    free(data);
    return s;
}

static void file_write_impl(SoarStr *path, SoarStr *content, const char *mode) {
    FILE *f = u_fopen(path->data, mode);
    if (!f) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot write file \"%.400s\": %s", path->data, strerror(errno));
        soar_set_error(buf);
        return;
    }
    fwrite(content->data, 1, (size_t)content->len, f);
    fclose(f);
}
void soar_file_write(SoarStr *path, SoarStr *content) { file_write_impl(path, content, "wb"); }
void soar_file_append(SoarStr *path, SoarStr *content) { file_write_impl(path, content, "ab"); }

bool soar_file_exists(SoarStr *path) {
    soar_stat_t st;
    return u_stat(path->data, &st) == 0;
}
bool soar_is_dir(SoarStr *path) {
    soar_stat_t st;
    return u_stat(path->data, &st) == 0 && S_ISDIR(st.st_mode);
}
int64_t soar_file_size(SoarStr *path) {
    soar_stat_t st;
    if (u_stat(path->data, &st) != 0) {
        soar_set_error("cannot read file size");
        return 0;
    }
    return (int64_t)st.st_size;
}
void soar_file_remove(SoarStr *path) {
    if (u_remove(path->data) != 0) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot remove \"%.400s\": %s", path->data, strerror(errno));
        soar_set_error(buf);
    }
}
void soar_make_dir(SoarStr *path) {
    if (u_mkdir(path->data) != 0 && errno != EEXIST) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot create directory \"%.400s\": %s", path->data, strerror(errno));
        soar_set_error(buf);
    }
}
SoarList *soar_list_dir(SoarStr *path) {
    SoarList *l = soar_list_new(sizeof(void *), soar_drop_ptr_elem, 8);
#ifdef _WIN32
    size_t pl = strlen(path->data);
    char *pat = (char *)malloc(pl + 3);
    memcpy(pat, path->data, pl);
    if (pl && pat[pl - 1] != '/' && pat[pl - 1] != '\\') pat[pl++] = '/';
    pat[pl++] = '*';
    pat[pl] = 0;
    wchar_t *wpat = soar_wide(pat);
    free(pat);
    WIN32_FIND_DATAW fd;
    HANDLE h = FindFirstFileW(wpat, &fd);
    free(wpat);
    if (h == INVALID_HANDLE_VALUE) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot list directory \"%.400s\": %s", path->data,
                 GetLastError() == ERROR_PATH_NOT_FOUND || GetLastError() == ERROR_FILE_NOT_FOUND
                     ? "No such file or directory" : "access denied");
        soar_set_error(buf);
        return l;
    }
    do {
        if (!wcscmp(fd.cFileName, L".") || !wcscmp(fd.cFileName, L"..")) continue;
        char *u = soar_utf8(fd.cFileName);
        SoarStr *s = soar_str_from_cstr(u);
        free(u);
        soar_list_push(l, &s);
    } while (FindNextFileW(h, &fd));
    FindClose(h);
    return l;
#else
    DIR *d = opendir(path->data);
    if (!d) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot list directory \"%.400s\": %s", path->data, strerror(errno));
        soar_set_error(buf);
        return l;
    }
    struct dirent *e;
    while ((e = readdir(d))) {
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
        SoarStr *s = soar_str_from_cstr(e->d_name);
        soar_list_push(l, &s);
    }
    closedir(d);
    return l;
#endif
}

/* low-level file handles */
void *soar_fopen(SoarStr *path, SoarStr *mode) {
    FILE *f = u_fopen(path->data, mode->data);
    if (!f) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot open file \"%.400s\": %s", path->data, strerror(errno));
        soar_set_error(buf);
    }
    return f;
}
void soar_fclose(void *f) {
    if (f) fclose((FILE *)f);
}
SoarStr *soar_freadline(void *f, bool *eof) {
    char *line = NULL;
    size_t cap = 0;
    ssize_t n = f ? getline(&line, &cap, (FILE *)f) : -1;
    if (n < 0) {
        free(line);
        *eof = true;
        return soar_str_new("", 0);
    }
    while (n > 0 && (line[n - 1] == '\n' || line[n - 1] == '\r')) n--;
    SoarStr *s = soar_str_new(line, n);
    free(line);
    *eof = false;
    return s;
}
void soar_fwrite(void *f, SoarStr *s) {
    if (f) fwrite(s->data, 1, (size_t)s->len, (FILE *)f);
}

/* wait for every future in a list; results are collected into a new list in order */
void *soar_future_wait_all(SoarList *fs, int64_t esize, soar_drop_fn edrop, void (*eretain)(void *)) {
    SoarList *out = esize > 0 ? soar_list_new(esize, edrop, fs->len) : NULL;
    for (int64_t i = 0; i < fs->len; i++) {
        void *f = ((void **)fs->data)[i];
        void *r = soar_future_wait(f);
        if (soar_err) {
            if (out) soar_release(out);
            return NULL;
        }
        if (out) {
            if (eretain) eretain(r);
            soar_list_push(out, r);
        }
    }
    return out;
}


#ifndef _WIN32
/* ------------------------------------------------------------------ processes
   Commands are started with posix_spawnp (no shell: arguments are passed as they are). */
static char **proc_argv(SoarList *args) {
    char **argv = (char **)calloc((size_t)args->len + 1, sizeof(char *));
    for (int64_t i = 0; i < args->len; i++) argv[i] = ((SoarStr **)args->data)[i]->data;
    return argv;
}

static int64_t proc_status(pid_t pid) {
    int st = 0;
    while (waitpid(pid, &st, 0) < 0) {
        if (errno != EINTR) return -1;
    }
    if (WIFEXITED(st)) return WEXITSTATUS(st);
    if (WIFSIGNALED(st)) return 128 + WTERMSIG(st);
    return -1;
}

static void proc_start_error(SoarList *args, int err) {
    char buf[600];
    snprintf(buf, sizeof buf, "cannot run \"%.400s\": %s", args->len ? ((SoarStr **)args->data)[0]->data : "",
             strerror(err));
    soar_set_error(buf);
}

/* Runs a command with this program's standard input, output and error; gives its exit
   status (128 + the signal number when a signal ended it). */
/* A child process gets only the descriptors it is meant to have: no pipe that another
   thread is creating for its own child (otherwise that pipe would not see end-of-file until
   this child exits too). On macOS POSIX_SPAWN_CLOEXEC_DEFAULT closes every descriptor the
   file actions do not name, and the standard streams in `inherit` (bits 0, 1, 2) are named
   here; on Linux the runtime's pipes are made close-on-exec instead. */
static void spawn_setup(posix_spawnattr_t *at, posix_spawn_file_actions_t *fa, int inherit) {
    posix_spawnattr_init(at);
#ifdef __APPLE__
    posix_spawnattr_setflags(at, POSIX_SPAWN_CLOEXEC_DEFAULT);
    for (int fd = 0; fd < 3; fd++)
        if (inherit & (1 << fd)) posix_spawn_file_actions_addinherit_np(fa, fd);
#else
    (void)fa;
    (void)inherit;
#endif
}

static int make_pipe(int fds[2]) {
#ifdef __linux__
    return pipe2(fds, O_CLOEXEC);
#else
    return pipe(fds);
#endif
}

int64_t soar_proc_run(SoarList *args) {
    if (args->len == 0) {
        soar_set_error("cannot run an empty command");
        return -1;
    }
    fflush(stdout);
    fflush(stderr);
    char **argv = proc_argv(args);
    pid_t pid;
    posix_spawn_file_actions_t fa;
    posix_spawnattr_t at;
    posix_spawn_file_actions_init(&fa);
    spawn_setup(&at, &fa, 7);
    int err = posix_spawnp(&pid, argv[0], &fa, &at, argv, environ);
    posix_spawn_file_actions_destroy(&fa);
    posix_spawnattr_destroy(&at);
    free(argv);
    if (err != 0) {
        proc_start_error(args, err);
        return -1;
    }
    return proc_status(pid);
}

/* `soarer profile`: runs ARGS with this program's input and output. When REPORT is not
   empty and SAMPLER (macOS `sample`) can be started, it records the child's call stacks for
   SECONDS into REPORT. out[0..3] get the wall time, user and system CPU time (seconds) and
   the peak memory (MB) of the child itself; *sampled is set when the report was written.
   Gives the exit status (128 + signal number when a signal stopped it). */
int64_t soar_proc_profile(SoarList *args, SoarStr *sampler, int64_t seconds, SoarStr *report, double *out,
                          bool *sampled) {
    *sampled = false;
    for (int k = 0; k < 4; k++) out[k] = 0;
    if (args->len == 0) {
        soar_set_error("cannot run an empty command");
        return -1;
    }
    fflush(stdout);
    fflush(stderr);
    char **argv = proc_argv(args);
    pid_t pid;
    posix_spawn_file_actions_t fa;
    posix_spawnattr_t at;
    posix_spawn_file_actions_init(&fa);
    spawn_setup(&at, &fa, 7);
    double t0 = soar_clock();
    int err = posix_spawnp(&pid, argv[0], &fa, &at, argv, environ);
    posix_spawn_file_actions_destroy(&fa);
    posix_spawnattr_destroy(&at);
    free(argv);
    if (err != 0) {
        proc_start_error(args, err);
        return -1;
    }
    if (report->len && sampler->len) {
        char pidbuf[32], secbuf[32];
        snprintf(pidbuf, sizeof pidbuf, "%d", (int)pid);
        snprintf(secbuf, sizeof secbuf, "%lld", (long long)seconds);
        char *sargv[] = {sampler->data, pidbuf, secbuf, "-file", report->data, NULL};
        posix_spawn_file_actions_t sfa;
        posix_spawnattr_t sat;
        posix_spawn_file_actions_init(&sfa);
        spawn_setup(&sat, &sfa, 1);
        posix_spawn_file_actions_addopen(&sfa, 1, "/dev/null", O_WRONLY, 0);
        posix_spawn_file_actions_addopen(&sfa, 2, "/dev/null", O_WRONLY, 0);
        pid_t spid;
        if (posix_spawn(&spid, sampler->data, &sfa, &sat, sargv, environ) == 0) {
            int st;
            while (waitpid(spid, &st, 0) < 0 && errno == EINTR) {}
            *sampled = WIFEXITED(st) && WEXITSTATUS(st) == 0;
        }
        posix_spawn_file_actions_destroy(&sfa);
        posix_spawnattr_destroy(&sat);
    }
    int st = 0;
    struct rusage ru;
    memset(&ru, 0, sizeof ru);
    while (wait4(pid, &st, 0, &ru) < 0) {
        if (errno != EINTR) return -1;
    }
    out[0] = soar_clock() - t0;
    out[1] = (double)ru.ru_utime.tv_sec + (double)ru.ru_utime.tv_usec * 1e-6;
    out[2] = (double)ru.ru_stime.tv_sec + (double)ru.ru_stime.tv_usec * 1e-6;
#ifdef __APPLE__
    out[3] = (double)ru.ru_maxrss / (1024.0 * 1024.0); /* bytes */
#else
    out[3] = (double)ru.ru_maxrss / 1024.0;            /* kilobytes */
#endif
    if (WIFEXITED(st)) return WEXITSTATUS(st);
    if (WIFSIGNALED(st)) return 128 + WTERMSIG(st);
    return -1;
}

/* Runs a command and gives what it wrote to its standard output and error (together);
   its exit status goes to *status. */
SoarStr *soar_proc_output(SoarList *args, int64_t *status) {
    *status = -1;
    if (args->len == 0) {
        soar_set_error("cannot run an empty command");
        return soar_str_new("", 0);
    }
    int fds[2];
    if (make_pipe(fds) != 0) {
        proc_start_error(args, errno);
        return soar_str_new("", 0);
    }
    posix_spawn_file_actions_t fa;
    posix_spawn_file_actions_init(&fa);
    posix_spawnattr_t at;
    spawn_setup(&at, &fa, 1);
    posix_spawn_file_actions_adddup2(&fa, fds[1], 1);
    posix_spawn_file_actions_adddup2(&fa, fds[1], 2);
#ifndef __APPLE__
    posix_spawn_file_actions_addclose(&fa, fds[0]);
    posix_spawn_file_actions_addclose(&fa, fds[1]);
#endif
    char **argv = proc_argv(args);
    pid_t pid;
    fflush(stdout);
    fflush(stderr);
    int err = posix_spawnp(&pid, argv[0], &fa, &at, argv, environ);
    posix_spawn_file_actions_destroy(&fa);
    posix_spawnattr_destroy(&at);
    free(argv);
    close(fds[1]);
    if (err != 0) {
        close(fds[0]);
        proc_start_error(args, err);
        return soar_str_new("", 0);
    }
    size_t cap = 4096, len = 0;
    char *buf = (char *)malloc(cap);
    for (;;) {
        if (len == cap) buf = (char *)realloc(buf, cap *= 2);
        ssize_t n = read(fds[0], buf + len, cap - len);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        len += (size_t)n;
    }
    close(fds[0]);
    *status = proc_status(pid);
    SoarStr *s = soar_str_new(buf, (int64_t)len);
    free(buf);
    return s;
}


void soar_file_rename(SoarStr *from, SoarStr *to) {
    if (u_rename(from->data, to->data) != 0) {
        char buf[900];
        snprintf(buf, sizeof buf, "cannot rename \"%.400s\" to \"%.400s\": %s", from->data, to->data, strerror(errno));
        soar_set_error(buf);
    }
}

/* The absolute path of an existing file with every symbolic link resolved, or "" */
SoarStr *soar_real_path(SoarStr *path) {
    char buf[PATH_MAX];
    if (!realpath(path->data, buf)) return soar_str_new("", 0);
    return soar_str_from_cstr(buf);
}

SoarStr *soar_cwd(void) {
    char buf[PATH_MAX];
    if (!getcwd(buf, sizeof buf)) return soar_str_new("", 0);
    return soar_str_from_cstr(buf);
}

/* The path of the running executable, or "" when the system cannot tell */
SoarStr *soar_exe_path(void) {
    char buf[PATH_MAX];
#ifdef __APPLE__
    uint32_t n = sizeof buf;
    if (_NSGetExecutablePath(buf, &n) != 0) return soar_str_new("", 0);
    char real[PATH_MAX];
    if (realpath(buf, real)) return soar_str_from_cstr(real);
    return soar_str_from_cstr(buf);
#else
    ssize_t n = readlink("/proc/self/exe", buf, sizeof buf - 1);
    if (n <= 0) return soar_str_new("", 0);
    buf[n] = 0;
    return soar_str_from_cstr(buf);
#endif
}

/* Seconds since 1970 of a file's last change, or -1 */
double soar_file_mtime(SoarStr *path) {
    struct stat st;
    if (stat(path->data, &st) != 0) return -1;
#ifdef __APPLE__
    return (double)st.st_mtimespec.tv_sec + st.st_mtimespec.tv_nsec / 1e9;
#else
    return (double)st.st_mtim.tv_sec + st.st_mtim.tv_nsec / 1e9;
#endif
}





/* a pipe: its read end in *r and its write end in *w (both closed on exec); false when
   none could be made */
bool soar_pipe(int64_t *r, int64_t *w) {
    int fds[2];
    if (pipe(fds) != 0) return false;
    fcntl(fds[0], F_SETFD, FD_CLOEXEC);
    fcntl(fds[1], F_SETFD, FD_CLOEXEC);
    *r = fds[0];
    *w = fds[1];
    return true;
}

/* writes all of a text to a file descriptor; false when it could not */
bool soar_fd_write(int64_t fd, SoarStr *s) {
    int64_t done = 0;
    while (done < s->len) {
        ssize_t n = write((int)fd, s->data + done, (size_t)(s->len - done));
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return false;
        done += n;
    }
    return true;
}

/* Reads one line (without its "\n") from a file descriptor, a byte at a time so nothing
   after the line is consumed. *ok is false at the end of the input, on an error, or when
   nothing came for `timeout` seconds (0 waits as long as it takes). */
SoarStr *soar_fd_read_line(int64_t fd, double timeout, bool *ok) {
    *ok = false;
    size_t cap = 128, len = 0;
    char *buf = (char *)malloc(cap);
    if (!buf) soar_panic("out of memory", NULL);
    for (;;) {
        if (timeout > 0) {
            struct pollfd p = {(int)fd, POLLIN, 0};
            int r = poll(&p, 1, (int)(timeout * 1000));
            if (r < 0 && errno == EINTR) continue;
            if (r <= 0) break;
        }
        char c;
        ssize_t n = read((int)fd, &c, 1);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        if (c == '\n') {
            *ok = true;
            break;
        }
        if (len == cap) {
            cap *= 2;
            char *nb = (char *)realloc(buf, cap);
            if (!nb) soar_panic("out of memory", NULL);
            buf = nb;
        }
        buf[len++] = c;
    }
    SoarStr *s = soar_str_new(buf, (int64_t)len);
    free(buf);
    return s;
}

void soar_fd_close(int64_t fd) { close((int)fd); }

/* writing to a pipe nobody reads then fails (fd_write gives false) instead of ending
   the process */
void soar_ignore_broken_pipes(void) { signal(SIGPIPE, SIG_IGN); }

/* sends SIGKILL to a process */
void soar_kill(int64_t pid) { kill((pid_t)pid, SIGKILL); }

/* A copy of this process (POSIX fork): gives the child's process id here, 0 in the
   child, -1 when it fails. Only for a program that runs no other thread. */
int64_t soar_fork(void) {
    fflush(stdout);
    fflush(stderr);
    return (int64_t)fork();
}

/* ends this process at once: no cleanup, no leak report (for a forked child) */
void soar_exit_now(int64_t code) {
    fflush(stdout);
    fflush(stderr);
    _exit((int)code);
}

/* Waits for a child process: its exit status, 128 + the signal that ended it, or -1 when
   it was still running after `timeout` seconds (it is then killed; 0 means no limit). */
int64_t soar_wait_child(int64_t pid, double timeout) {
    struct timespec t0, now;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    long nap = 20000; /* ns: short at first, a child often ends within a millisecond */
    for (;;) {
        int st = 0;
        pid_t r = waitpid((pid_t)pid, &st, timeout > 0 ? WNOHANG : 0);
        if (r == (pid_t)pid) {
            if (WIFEXITED(st)) return WEXITSTATUS(st);
            if (WIFSIGNALED(st)) return 128 + WTERMSIG(st);
            return -1;
        }
        if (r < 0 && errno != EINTR) return -1;
        clock_gettime(CLOCK_MONOTONIC, &now);
        double el = (double)(now.tv_sec - t0.tv_sec) + (double)(now.tv_nsec - t0.tv_nsec) / 1e9;
        if (timeout > 0 && el > timeout) {
            kill((pid_t)pid, SIGKILL);
            waitpid((pid_t)pid, &st, 0);
            return -1;
        }
        struct timespec ts = {0, nap};
        nanosleep(&ts, NULL);
        if (nap < 2000000) nap *= 2;
    }
}



/* the CPU the system reports (uname -m), e.g. arm64 or x86_64 */
SoarStr *soar_host_arch(void) {
    struct utsname u;
    if (uname(&u) != 0) return soar_str_from_cstr("");
    return soar_str_from_cstr(u.machine);
}

/* Runs a command with its standard input read from `in_path` and its standard output and
   error written to `out_path` and `err_path` ("" keeps this program's own stream). Gives
   its exit status, or -2 when it ran longer than `timeout` seconds (it is then killed). */
int64_t soar_proc_run_files(SoarList *args, SoarStr *in_path, SoarStr *out_path, SoarStr *err_path,
                            double timeout) {
    if (args->len == 0) {
        soar_set_error("cannot run an empty command");
        return -1;
    }
    posix_spawn_file_actions_t fa;
    posix_spawn_file_actions_init(&fa);
    if (in_path->len) posix_spawn_file_actions_addopen(&fa, 0, in_path->data, O_RDONLY, 0);
    else posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
    if (out_path->len) posix_spawn_file_actions_addopen(&fa, 1, out_path->data, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (err_path->len) posix_spawn_file_actions_addopen(&fa, 2, err_path->data, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    posix_spawnattr_t at;
    spawn_setup(&at, &fa, (out_path->len ? 0 : 2) | (err_path->len ? 0 : 4));
    char **argv = proc_argv(args);
    pid_t pid;
    fflush(stdout);
    fflush(stderr);
    int err = posix_spawnp(&pid, argv[0], &fa, &at, argv, environ);
    posix_spawn_file_actions_destroy(&fa);
    posix_spawnattr_destroy(&at);
    free(argv);
    if (err != 0) {
        proc_start_error(args, err);
        return -1;
    }
    if (timeout <= 0) return proc_status(pid);
    struct timespec t0, now, nap = {0, 2000000};
    clock_gettime(CLOCK_MONOTONIC, &t0);
    for (;;) {
        int st = 0;
        pid_t r = waitpid(pid, &st, WNOHANG);
        if (r == pid) {
            if (WIFEXITED(st)) return WEXITSTATUS(st);
            if (WIFSIGNALED(st)) return 128 + WTERMSIG(st);
            return -1;
        }
        if (r < 0 && errno != EINTR) return -1;
        clock_gettime(CLOCK_MONOTONIC, &now);
        if ((double)(now.tv_sec - t0.tv_sec) + (now.tv_nsec - t0.tv_nsec) / 1e9 > timeout) {
            kill(pid, SIGKILL);
            waitpid(pid, &st, 0);
            return -2;
        }
        nanosleep(&nap, NULL);
    }
}
#else
/* ------------------------------------------------------------------ processes (Windows)
   Commands start with CreateProcessW; each argument is quoted the way the Microsoft C
   runtime splits a command line. Handles a child must inherit are made inheritable only
   while spawn_mu is held, so a child started by another thread at the same moment does
   not inherit them (a pipe would otherwise not end until that child ends too). */
#include <psapi.h>

static SRWLOCK spawn_mu = SRWLOCK_INIT;

typedef struct { wchar_t *buf; size_t len, cap; } WBuf;
static void wb_put(WBuf *b, wchar_t c) {
    if (b->len + 2 > b->cap) {
        b->cap = b->cap ? b->cap * 2 : 256;
        b->buf = (wchar_t *)realloc(b->buf, b->cap * sizeof(wchar_t));
    }
    b->buf[b->len++] = c;
    b->buf[b->len] = 0;
}
static void wb_arg(WBuf *b, const char *arg) {
    wchar_t *w = soar_wide(arg);
    if (b->len) wb_put(b, L' ');
    if (*w && !wcspbrk(w, L" \t\n\v\"")) {
        for (wchar_t *p = w; *p; p++) wb_put(b, *p);
        free(w);
        return;
    }
    wb_put(b, L'"');
    for (wchar_t *p = w;; p++) {
        size_t slashes = 0;
        while (*p == L'\\') { slashes++; p++; }
        if (!*p) {
            for (size_t k = 0; k < slashes * 2; k++) wb_put(b, L'\\');
            break;
        }
        if (*p == L'"') {
            for (size_t k = 0; k < slashes * 2 + 1; k++) wb_put(b, L'\\');
        } else {
            for (size_t k = 0; k < slashes; k++) wb_put(b, L'\\');
        }
        wb_put(b, *p);
    }
    wb_put(b, L'"');
    free(w);
}
static wchar_t *command_line(SoarList *args) {
    WBuf b = {0};
    for (int64_t i = 0; i < args->len; i++) wb_arg(&b, ((SoarStr **)args->data)[i]->data);
    if (!b.buf) {
        wb_put(&b, L' ');
        b.len = 0;
        b.buf[0] = 0;
    }
    return b.buf;
}

static void proc_start_error(SoarList *args, DWORD err) {
    char msg[300] = "";
    FormatMessageA(FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS, NULL, err, 0, msg, sizeof msg, NULL);
    size_t n = strlen(msg);
    while (n && (msg[n - 1] == '\n' || msg[n - 1] == '\r' || msg[n - 1] == '.')) msg[--n] = 0;
    char buf[800];
    snprintf(buf, sizeof buf, "cannot run \"%.400s\": %s", args->len ? ((SoarStr **)args->data)[0]->data : "",
             n ? msg : "cannot start the program");
    soar_set_error(buf);
}

static void inheritable(HANDLE h, int on) {
    if (h && h != INVALID_HANDLE_VALUE) SetHandleInformation(h, HANDLE_FLAG_INHERIT, on ? HANDLE_FLAG_INHERIT : 0);
}

/* starts ARGS; the three handles (NULL: this program's own) become its standard streams */
static BOOL spawn(SoarList *args, HANDLE in, HANDLE out, HANDLE err, PROCESS_INFORMATION *pi) {
    if (!in) in = GetStdHandle(STD_INPUT_HANDLE);
    if (!out) out = GetStdHandle(STD_OUTPUT_HANDLE);
    if (!err) err = GetStdHandle(STD_ERROR_HANDLE);
    STARTUPINFOW si;
    memset(&si, 0, sizeof si);
    si.cb = sizeof si;
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = in;
    si.hStdOutput = out;
    si.hStdError = err;
    wchar_t *cmd = command_line(args);
    fflush(stdout);
    fflush(stderr);
    AcquireSRWLockExclusive(&spawn_mu);
    inheritable(in, 1);
    inheritable(out, 1);
    inheritable(err, 1);
    BOOL ok = CreateProcessW(NULL, cmd, NULL, NULL, TRUE, 0, NULL, NULL, &si, pi);
    DWORD e = GetLastError();
    inheritable(in, 0);
    inheritable(out, 0);
    inheritable(err, 0);
    ReleaseSRWLockExclusive(&spawn_mu);
    free(cmd);
    if (!ok) proc_start_error(args, e);
    else CloseHandle(pi->hThread);
    return ok;
}

static int64_t finish(PROCESS_INFORMATION *pi) {
    WaitForSingleObject(pi->hProcess, INFINITE);
    DWORD code = 0;
    GetExitCodeProcess(pi->hProcess, &code);
    CloseHandle(pi->hProcess);
    return (int64_t)code;
}

int64_t soar_proc_run(SoarList *args) {
    if (args->len == 0) {
        soar_set_error("cannot run an empty command");
        return -1;
    }
    PROCESS_INFORMATION pi;
    if (!spawn(args, NULL, NULL, NULL, &pi)) return -1;
    return finish(&pi);
}

static double filetime_secs(FILETIME t) {
    return (double)((uint64_t)t.dwHighDateTime << 32 | t.dwLowDateTime) * 1e-7;
}

/* `soarer profile`: as on POSIX, without the sampler (there is none on Windows) */
int64_t soar_proc_profile(SoarList *args, SoarStr *sampler, int64_t seconds, SoarStr *report, double *out,
                          bool *sampled) {
    (void)sampler;
    (void)seconds;
    (void)report;
    *sampled = false;
    for (int k = 0; k < 4; k++) out[k] = 0;
    if (args->len == 0) {
        soar_set_error("cannot run an empty command");
        return -1;
    }
    double t0 = soar_clock();
    PROCESS_INFORMATION pi;
    if (!spawn(args, NULL, NULL, NULL, &pi)) return -1;
    WaitForSingleObject(pi.hProcess, INFINITE);
    out[0] = soar_clock() - t0;
    FILETIME c, e, k, u;
    if (GetProcessTimes(pi.hProcess, &c, &e, &k, &u)) {
        out[1] = filetime_secs(u);
        out[2] = filetime_secs(k);
    }
    PROCESS_MEMORY_COUNTERS pmc;
    if (K32GetProcessMemoryInfo(pi.hProcess, &pmc, sizeof pmc))
        out[3] = (double)pmc.PeakWorkingSetSize / (1024.0 * 1024.0);
    return finish(&pi);
}

SoarStr *soar_proc_output(SoarList *args, int64_t *status) {
    *status = -1;
    if (args->len == 0) {
        soar_set_error("cannot run an empty command");
        return soar_str_new("", 0);
    }
    HANDLE r, w;
    if (!CreatePipe(&r, &w, NULL, 0)) {
        proc_start_error(args, GetLastError());
        return soar_str_new("", 0);
    }
    PROCESS_INFORMATION pi;
    BOOL ok = spawn(args, NULL, w, w, &pi);
    CloseHandle(w);
    if (!ok) {
        CloseHandle(r);
        return soar_str_new("", 0);
    }
    size_t cap = 4096, len = 0;
    char *buf = (char *)malloc(cap);
    for (;;) {
        if (len == cap) buf = (char *)realloc(buf, cap *= 2);
        DWORD n = 0;
        if (!ReadFile(r, buf + len, (DWORD)(cap - len), &n, NULL) || n == 0) break;
        len += n;
    }
    CloseHandle(r);
    *status = finish(&pi);
    SoarStr *s = soar_str_new(buf, (int64_t)len);
    free(buf);
    return s;
}

static HANDLE open_for_child(const char *path, int write) {
    if (!strcmp(path, "/dev/null")) path = "NUL";
    wchar_t *wp = soar_wide(path);
    HANDLE h = CreateFileW(wp, write ? GENERIC_WRITE : GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL,
                           write ? CREATE_ALWAYS : OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    free(wp);
    return h;
}

int64_t soar_proc_run_files(SoarList *args, SoarStr *in_path, SoarStr *out_path, SoarStr *err_path,
                            double timeout) {
    if (args->len == 0) {
        soar_set_error("cannot run an empty command");
        return -1;
    }
    HANDLE in = open_for_child(in_path->len ? in_path->data : "NUL", 0);
    HANDLE out = out_path->len ? open_for_child(out_path->data, 1) : NULL;
    HANDLE err = err_path->len ? open_for_child(err_path->data, 1) : NULL;
    if (in == INVALID_HANDLE_VALUE || out == INVALID_HANDLE_VALUE || err == INVALID_HANDLE_VALUE) {
        DWORD e = GetLastError();
        if (in != INVALID_HANDLE_VALUE) CloseHandle(in);
        if (out && out != INVALID_HANDLE_VALUE) CloseHandle(out);
        if (err && err != INVALID_HANDLE_VALUE) CloseHandle(err);
        proc_start_error(args, e);
        return -1;
    }
    PROCESS_INFORMATION pi;
    BOOL ok = spawn(args, in, out, err, &pi);
    CloseHandle(in);
    if (out) CloseHandle(out);
    if (err) CloseHandle(err);
    if (!ok) return -1;
    if (timeout > 0 && WaitForSingleObject(pi.hProcess, (DWORD)(timeout * 1000)) == WAIT_TIMEOUT) {
        TerminateProcess(pi.hProcess, 1);
        WaitForSingleObject(pi.hProcess, INFINITE);
        CloseHandle(pi.hProcess);
        return -2;
    }
    return finish(&pi);
}

void soar_file_rename(SoarStr *from, SoarStr *to) {
    if (u_rename(from->data, to->data) != 0) {
        char buf[900];
        snprintf(buf, sizeof buf, "cannot rename \"%.400s\" to \"%.400s\": %s", from->data, to->data, strerror(errno));
        soar_set_error(buf);
    }
}

static SoarStr *wide_path_str(const wchar_t *w) {
    char *u = soar_utf8(w);
    soar_slashes(u);
    SoarStr *s = soar_str_from_cstr(u);
    free(u);
    return s;
}

/* the absolute path of an existing file, with forward slashes, or "" */
SoarStr *soar_real_path(SoarStr *path) {
    wchar_t *wp = soar_wide(path->data);
    static _Thread_local wchar_t full[32768];
    DWORD n = GetFullPathNameW(wp, 32768, full, NULL);
    free(wp);
    if (n == 0 || n >= 32768 || GetFileAttributesW(full) == INVALID_FILE_ATTRIBUTES) return soar_str_new("", 0);
    return wide_path_str(full);
}

SoarStr *soar_cwd(void) {
    static _Thread_local wchar_t buf[32768];
    if (!_wgetcwd(buf, 32768)) return soar_str_new("", 0);
    return wide_path_str(buf);
}

SoarStr *soar_exe_path(void) {
    static _Thread_local wchar_t buf[32768];
    DWORD n = GetModuleFileNameW(NULL, buf, 32768);
    if (n == 0 || n >= 32768) return soar_str_new("", 0);
    return wide_path_str(buf);
}

double soar_file_mtime(SoarStr *path) {
    soar_stat_t st;
    if (u_stat(path->data, &st) != 0) return -1;
    return (double)st.st_mtime;
}

/* there are no pipes between copies of a program here (no fork): the callers do the work
   themselves instead */
bool soar_pipe(int64_t *r, int64_t *w) {
    *r = -1;
    *w = -1;
    return false;
}

bool soar_fd_write(int64_t fd, SoarStr *s) {
    int64_t done = 0;
    while (done < s->len) {
        int n = _write((int)fd, s->data + done, (unsigned)(s->len - done));
        if (n <= 0) return false;
        done += n;
    }
    return true;
}

SoarStr *soar_fd_read_line(int64_t fd, double timeout, bool *ok) {
    (void)timeout;
    *ok = false;
    size_t cap = 128, len = 0;
    char *buf = (char *)malloc(cap);
    if (!buf) soar_panic("out of memory", NULL);
    for (;;) {
        char c;
        if (_read((int)fd, &c, 1) != 1) break;
        if (c == '\n') {
            *ok = true;
            break;
        }
        if (len == cap) {
            cap *= 2;
            char *nb = (char *)realloc(buf, cap);
            if (!nb) soar_panic("out of memory", NULL);
            buf = nb;
        }
        buf[len++] = c;
    }
    while (len && buf[len - 1] == '\r') len--;
    SoarStr *s = soar_str_new(buf, (int64_t)len);
    free(buf);
    return s;
}

void soar_fd_close(int64_t fd) { _close((int)fd); }

void soar_ignore_broken_pipes(void) {}

void soar_kill(int64_t pid) {
    HANDLE h = OpenProcess(PROCESS_TERMINATE, FALSE, (DWORD)pid);
    if (h) {
        TerminateProcess(h, 1);
        CloseHandle(h);
    }
}

/* Windows has no fork: always -1, and the callers do the work in this process */
int64_t soar_fork(void) { return -1; }

void soar_exit_now(int64_t code) {
    fflush(stdout);
    fflush(stderr);
    _exit((int)code);
}

int64_t soar_wait_child(int64_t pid, double timeout) {
    HANDLE h = OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE, FALSE, (DWORD)pid);
    if (!h) return -1;
    if (WaitForSingleObject(h, timeout > 0 ? (DWORD)(timeout * 1000) : INFINITE) == WAIT_TIMEOUT) {
        TerminateProcess(h, 1);
        CloseHandle(h);
        return -1;
    }
    DWORD code = 0;
    GetExitCodeProcess(h, &code);
    CloseHandle(h);
    return (int64_t)code;
}

SoarStr *soar_host_arch(void) {
#if defined(_M_ARM64) || defined(__aarch64__)
    return soar_str_from_cstr("arm64");
#else
    return soar_str_from_cstr("x86_64");
#endif
}
#endif

/* ------------------------------------------------------------------ portable I/O */
/* writes text to the standard error stream (diagnostics) */
void soar_eprint(SoarStr *s) {
    fflush(stdout);
    fwrite(s->data, 1, (size_t)s->len, stderr);
    fflush(stderr);
}

bool soar_isatty(int64_t fd) { return isatty((int)fd) == 1; }

/* writes text to standard output as it is (no line break added), at once */
void soar_write_out(SoarStr *s) {
    fwrite(s->data, 1, (size_t)s->len, stdout);
    fflush(stdout);
}

/* reads up to n bytes from standard input (fewer only at its end) */
SoarStr *soar_read_in(int64_t n) {
    if (n <= 0) return soar_str_new("", 0);
    char *buf = (char *)malloc((size_t)n);
    if (!buf) soar_panic("out of memory", NULL);
    size_t got = fread(buf, 1, (size_t)n, stdin);
    SoarStr *s = soar_str_new(buf, (int64_t)got);
    free(buf);
    return s;
}

/* whether standard input has ended (after a read found nothing more) */
bool soar_stdin_ended(void) { return feof(stdin) != 0; }

/* the operating system this program was built for */
SoarStr *soar_host_os(void) {
#if defined(__APPLE__)
    return soar_str_from_cstr("macos");
#elif defined(__linux__)
    return soar_str_from_cstr("linux");
#elif defined(_WIN32)
    return soar_str_from_cstr("windows");
#else
    return soar_str_from_cstr("unknown");
#endif
}

void soar_setenv(SoarStr *name, SoarStr *value) { setenv(name->data, value->data, 1); }

int64_t soar_getpid(void) { return (int64_t)getpid(); }
