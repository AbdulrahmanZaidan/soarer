/* Mica system runtime: threads, thread pool, futures, channels, sync primitives,
 * time, randomness and the file system. */
#include "mica_rt.h"

#include <dirent.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

extern void mica_drop_ptr_elem(void *slot);
extern void mica_set_error_obj(void *e);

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

int64_t mica_cpu_count(void) {
    long n = sysconf(_SC_NPROCESSORS_ONLN);
    return n > 0 ? n : 1;
}

static void pool_start(void) {
    int n = (int)mica_cpu_count();
    const char *env = getenv("MICA_THREADS");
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
    void *e = mica_err;
    mica_err = NULL;
    pthread_mutex_lock(&g->mu);
    if (e) {
        if (!g->err) g->err = e;
        else mica_release(e);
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
    if (g->err) mica_set_error_obj(g->err);
}

typedef struct RunArg {
    MicaClosure c;
    Group *g;
} RunArg;

static void run_closure(void *p) {
    RunArg *a = (RunArg *)p;
    ((void (*)(void *))a->c.fn)(a->c.env);
    group_done(a->g);
}

/* Run n closures (each `void f(env)`) concurrently and wait for all. */
void mica_parallel_run(int64_t n, MicaClosure *cs) {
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
            if (mica_err) break;
        }
        if (mica_err) break;
    }
    group_done(a->g);
}

/* parallel for: calls fn(env, i) for i in [0, n) using all cores */
void mica_parallel_for(int64_t n, void *fn, void *env) {
    if (n <= 0) return;
    pthread_once(&pool_once, pool_start);
    int64_t workers = pool_threads;
    if (n < 2 || workers < 2) {
        for (int64_t i = 0; i < n; i++) {
            ((void (*)(void *, int64_t))fn)(env, i);
            if (mica_err) return;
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
typedef struct MicaFuture {
    MicaHdr h;
    pthread_mutex_t mu;
    pthread_cond_t cv;
    int state; /* 0 pending, 1 done */
    void *err;
    void (*thunk)(MicaClosure *, void *out);
    MicaClosure c;
    int64_t rsize;
    mica_drop_fn rdrop;
    char result[];
} MicaFuture;

static void future_drop(void *p) {
    MicaFuture *f = (MicaFuture *)p;
    if (f->state == 1 && f->rdrop && !f->err) f->rdrop(f->result);
    if (f->err) mica_release(f->err);
    if (f->c.env) mica_release(f->c.env);
    pthread_mutex_destroy(&f->mu);
    pthread_cond_destroy(&f->cv);
}

static void future_run(void *p) {
    MicaFuture *f = (MicaFuture *)p;
    f->thunk(&f->c, f->result);
    void *e = mica_err;
    mica_err = NULL;
    pthread_mutex_lock(&f->mu);
    f->err = e;
    f->state = 1;
    pthread_cond_broadcast(&f->cv);
    pthread_mutex_unlock(&f->mu);
    mica_release(f);
}

void *mica_spawn(void *thunk, MicaClosure *c, int64_t rsize, mica_drop_fn rdrop) {
    MicaFuture *f = (MicaFuture *)mica_alloc((int64_t)sizeof(MicaFuture) + (rsize > 0 ? rsize : 1), future_drop);
    pthread_mutex_init(&f->mu, NULL);
    pthread_cond_init(&f->cv, NULL);
    f->thunk = (void (*)(MicaClosure *, void *))thunk;
    f->c = *c; /* ownership of env moves into the future */
    f->rsize = rsize;
    f->rdrop = rdrop;
    f->h.rc = 2; /* one for the caller, one for the job */
    pool_submit(future_run, f);
    return f;
}

void *mica_future_wait(void *fp) {
    MicaFuture *f = (MicaFuture *)fp;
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
        mica_retain(f->err);
        mica_set_error_obj(f->err);
    }
    return f->result;
}

bool mica_future_done(void *fp) {
    MicaFuture *f = (MicaFuture *)fp;
    pthread_mutex_lock(&f->mu);
    int st = f->state;
    pthread_mutex_unlock(&f->mu);
    return st != 0;
}

/* ------------------------------------------------------------------ channels */
typedef struct MicaChan {
    MicaHdr h;
    pthread_mutex_t mu;
    pthread_cond_t not_empty, not_full;
    int64_t esize, cap, head, count;
    int closed;
    mica_drop_fn edrop;
    char *buf;
} MicaChan;

static void chan_drop(void *p) {
    MicaChan *c = (MicaChan *)p;
    if (c->edrop)
        for (int64_t i = 0; i < c->count; i++) c->edrop(c->buf + ((c->head + i) % c->cap) * c->esize);
    free(c->buf);
    pthread_mutex_destroy(&c->mu);
    pthread_cond_destroy(&c->not_empty);
    pthread_cond_destroy(&c->not_full);
}

void *mica_chan_new(int64_t esize, mica_drop_fn edrop, int64_t cap) {
    MicaChan *c = (MicaChan *)mica_alloc(sizeof(MicaChan), chan_drop);
    pthread_mutex_init(&c->mu, NULL);
    pthread_cond_init(&c->not_empty, NULL);
    pthread_cond_init(&c->not_full, NULL);
    c->esize = esize ? esize : 1;
    c->cap = cap > 0 ? cap : 64;
    c->edrop = edrop;
    c->buf = (char *)malloc((size_t)(c->cap * c->esize));
    return c;
}

void mica_chan_send(void *cp, const void *elem) {
    MicaChan *c = (MicaChan *)cp;
    pthread_mutex_lock(&c->mu);
    while (c->count == c->cap && !c->closed) pthread_cond_wait(&c->not_full, &c->mu);
    if (c->closed) {
        pthread_mutex_unlock(&c->mu);
        if (c->edrop) c->edrop((void *)elem);
        mica_set_error("send on a closed channel");
        return;
    }
    memcpy(c->buf + ((c->head + c->count) % c->cap) * c->esize, elem, (size_t)c->esize);
    c->count++;
    pthread_cond_signal(&c->not_empty);
    pthread_mutex_unlock(&c->mu);
}

bool mica_chan_receive(void *cp, void *out) {
    MicaChan *c = (MicaChan *)cp;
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

void mica_chan_close(void *cp) {
    MicaChan *c = (MicaChan *)cp;
    pthread_mutex_lock(&c->mu);
    c->closed = 1;
    pthread_cond_broadcast(&c->not_empty);
    pthread_cond_broadcast(&c->not_full);
    pthread_mutex_unlock(&c->mu);
}

/* ------------------------------------------------------------------ sync primitives */
void *mica_mutex_new(void) {
    pthread_mutex_t *m = (pthread_mutex_t *)malloc(sizeof(pthread_mutex_t));
    pthread_mutex_init(m, NULL);
    return m;
}
void mica_mutex_lock(void *m) { pthread_mutex_lock((pthread_mutex_t *)m); }
void mica_mutex_unlock(void *m) { pthread_mutex_unlock((pthread_mutex_t *)m); }
bool mica_mutex_trylock(void *m) { return pthread_mutex_trylock((pthread_mutex_t *)m) == 0; }
void mica_mutex_free(void *m) {
    pthread_mutex_destroy((pthread_mutex_t *)m);
    free(m);
}

typedef struct Sema {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    int64_t count;
} Sema;
void *mica_sema_new(int64_t n) {
    Sema *s = (Sema *)malloc(sizeof(Sema));
    pthread_mutex_init(&s->mu, NULL);
    pthread_cond_init(&s->cv, NULL);
    s->count = n;
    return s;
}
void mica_sema_acquire(void *p) {
    Sema *s = (Sema *)p;
    pthread_mutex_lock(&s->mu);
    while (s->count <= 0) pthread_cond_wait(&s->cv, &s->mu);
    s->count--;
    pthread_mutex_unlock(&s->mu);
}
void mica_sema_release(void *p) {
    Sema *s = (Sema *)p;
    pthread_mutex_lock(&s->mu);
    s->count++;
    pthread_cond_signal(&s->cv);
    pthread_mutex_unlock(&s->mu);
}
void mica_sema_free(void *p) {
    Sema *s = (Sema *)p;
    pthread_mutex_destroy(&s->mu);
    pthread_cond_destroy(&s->cv);
    free(s);
}

void *mica_atomic_new(int64_t v) {
    int64_t *p = (int64_t *)malloc(sizeof(int64_t));
    *p = v;
    return p;
}
int64_t mica_atomic_load(void *p) { return __atomic_load_n((int64_t *)p, __ATOMIC_SEQ_CST); }
void mica_atomic_store(void *p, int64_t v) { __atomic_store_n((int64_t *)p, v, __ATOMIC_SEQ_CST); }
int64_t mica_atomic_add(void *p, int64_t v) { return __atomic_add_fetch((int64_t *)p, v, __ATOMIC_SEQ_CST); }
bool mica_atomic_cas(void *p, int64_t expect, int64_t want) {
    return __atomic_compare_exchange_n((int64_t *)p, &expect, want, false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
}
int64_t mica_atomic_swap(void *p, int64_t v) { return __atomic_exchange_n((int64_t *)p, v, __ATOMIC_SEQ_CST); }
void mica_atomic_free(void *p) { free(p); }

/* raw pointer atomics for unsafe code */
int64_t mica_atomic_add_ptr(int64_t *p, int64_t v) { return __atomic_add_fetch(p, v, __ATOMIC_SEQ_CST); }
void mica_fence(void) { __atomic_thread_fence(__ATOMIC_SEQ_CST); }

/* thread-local storage slots for Mica code */
static pthread_key_t tls_keys[64];
static int tls_count = 0;
static pthread_mutex_t tls_mu = PTHREAD_MUTEX_INITIALIZER;
int64_t mica_tls_new(void) {
    pthread_mutex_lock(&tls_mu);
    int i = tls_count++;
    pthread_key_create(&tls_keys[i], NULL);
    pthread_mutex_unlock(&tls_mu);
    return i;
}
void mica_tls_set(int64_t k, int64_t v) { pthread_setspecific(tls_keys[k], (void *)(intptr_t)v); }
int64_t mica_tls_get(int64_t k) { return (int64_t)(intptr_t)pthread_getspecific(tls_keys[k]); }

typedef struct ThreadArg {
    MicaClosure c;
} ThreadArg;
static void *thread_tramp(void *p) {
    ThreadArg *a = (ThreadArg *)p;
    ((void (*)(void *))a->c.fn)(a->c.env);
    if (a->c.env) mica_release(a->c.env);
    if (mica_err) { mica_release(mica_err); mica_err = NULL; }
    free(a);
    return NULL;
}
/* start a dedicated OS thread running a closure; returns a handle for join */
void *mica_thread_start(MicaClosure *c) {
    ThreadArg *a = (ThreadArg *)malloc(sizeof(ThreadArg));
    a->c = *c;
    if (a->c.env) mica_retain(a->c.env);
    pthread_t *t = (pthread_t *)malloc(sizeof(pthread_t));
    pthread_create(t, NULL, thread_tramp, a);
    return t;
}
void mica_thread_join(void *t) {
    pthread_join(*(pthread_t *)t, NULL);
    free(t);
}

/* ------------------------------------------------------------------ time */
double mica_clock(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

int64_t mica_clock_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

double mica_time_now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

void mica_sleep(double secs) {
    if (secs <= 0) return;
    fflush(stdout);
    struct timespec ts;
    ts.tv_sec = (time_t)secs;
    ts.tv_nsec = (long)((secs - (double)ts.tv_sec) * 1e9);
    while (nanosleep(&ts, &ts) == -1 && errno == EINTR) {
    }
}

MicaStr *mica_time_format(double t, MicaStr *fmt) {
    time_t tt = (time_t)t;
    struct tm tmv;
    localtime_r(&tt, &tmv);
    char buf[256];
    size_t n = strftime(buf, sizeof buf, fmt->data, &tmv);
    return mica_str_new(buf, (int64_t)n);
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
void mica_seed(uint64_t s) {
    for (int i = 0; i < 4; i++) rs[i] = splitmix(&s);
    rs_init = 1;
}
uint64_t mica_random_u64(void) {
    if (!rs_init) mica_seed((uint64_t)mica_clock_ns() ^ (uint64_t)(uintptr_t)&rs);
    uint64_t r = rotl(rs[1] * 5, 7) * 9, t = rs[1] << 17;
    rs[2] ^= rs[0];
    rs[3] ^= rs[1];
    rs[1] ^= rs[2];
    rs[0] ^= rs[3];
    rs[2] ^= t;
    rs[3] = rotl(rs[3], 45);
    return r;
}
double mica_random(void) { return (double)(mica_random_u64() >> 11) * 0x1.0p-53; }
int64_t mica_random_int(int64_t lo, int64_t hi) {
    if (hi < lo) { int64_t t = lo; lo = hi; hi = t; }
    uint64_t span = (uint64_t)(hi - lo) + 1;
    if (span == 0) return (int64_t)mica_random_u64();
    return lo + (int64_t)(mica_random_u64() % span);
}

/* ------------------------------------------------------------------ files */
MicaStr *mica_file_read(MicaStr *path) {
    FILE *f = fopen(path->data, "rb");
    if (!f) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot open file \"%.400s\": %s", path->data, strerror(errno));
        mica_set_error(buf);
        return mica_str_new("", 0);
    }
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (n < 0) n = 0;
    MicaStr *s = mica_str_new("", 0);
    mica_release(s);
    char *data = (char *)malloc((size_t)n + 1);
    size_t got = fread(data, 1, (size_t)n, f);
    fclose(f);
    s = mica_str_new(data, (int64_t)got);
    free(data);
    return s;
}

static void file_write_impl(MicaStr *path, MicaStr *content, const char *mode) {
    FILE *f = fopen(path->data, mode);
    if (!f) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot write file \"%.400s\": %s", path->data, strerror(errno));
        mica_set_error(buf);
        return;
    }
    fwrite(content->data, 1, (size_t)content->len, f);
    fclose(f);
}
void mica_file_write(MicaStr *path, MicaStr *content) { file_write_impl(path, content, "wb"); }
void mica_file_append(MicaStr *path, MicaStr *content) { file_write_impl(path, content, "ab"); }

bool mica_file_exists(MicaStr *path) {
    struct stat st;
    return stat(path->data, &st) == 0;
}
bool mica_is_dir(MicaStr *path) {
    struct stat st;
    return stat(path->data, &st) == 0 && S_ISDIR(st.st_mode);
}
int64_t mica_file_size(MicaStr *path) {
    struct stat st;
    if (stat(path->data, &st) != 0) {
        mica_set_error("cannot read file size");
        return 0;
    }
    return (int64_t)st.st_size;
}
void mica_file_remove(MicaStr *path) {
    if (remove(path->data) != 0) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot remove \"%.400s\": %s", path->data, strerror(errno));
        mica_set_error(buf);
    }
}
void mica_make_dir(MicaStr *path) {
    if (mkdir(path->data, 0755) != 0 && errno != EEXIST) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot create directory \"%.400s\": %s", path->data, strerror(errno));
        mica_set_error(buf);
    }
}
MicaList *mica_list_dir(MicaStr *path) {
    MicaList *l = mica_list_new(sizeof(void *), mica_drop_ptr_elem, 8);
    DIR *d = opendir(path->data);
    if (!d) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot list directory \"%.400s\": %s", path->data, strerror(errno));
        mica_set_error(buf);
        return l;
    }
    struct dirent *e;
    while ((e = readdir(d))) {
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
        MicaStr *s = mica_str_from_cstr(e->d_name);
        mica_list_push(l, &s);
    }
    closedir(d);
    return l;
}

/* low-level file handles */
void *mica_fopen(MicaStr *path, MicaStr *mode) {
    FILE *f = fopen(path->data, mode->data);
    if (!f) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot open file \"%.400s\": %s", path->data, strerror(errno));
        mica_set_error(buf);
    }
    return f;
}
void mica_fclose(void *f) {
    if (f) fclose((FILE *)f);
}
MicaStr *mica_freadline(void *f, bool *eof) {
    char *line = NULL;
    size_t cap = 0;
    ssize_t n = f ? getline(&line, &cap, (FILE *)f) : -1;
    if (n < 0) {
        free(line);
        *eof = true;
        return mica_str_new("", 0);
    }
    while (n > 0 && (line[n - 1] == '\n' || line[n - 1] == '\r')) n--;
    MicaStr *s = mica_str_new(line, n);
    free(line);
    *eof = false;
    return s;
}
void mica_fwrite(void *f, MicaStr *s) {
    if (f) fwrite(s->data, 1, (size_t)s->len, (FILE *)f);
}

/* ------------------------------------------------------------------ generators
 * A generator body runs on its own thread, but strictly alternating with its
 * consumer (a baton is passed back and forth), so it behaves like a coroutine:
 * the body runs only while the consumer waits in mica_gen_next, and side effects
 * happen in the same order as in a single-threaded program.
 *
 * States: 0 = paused (not started, or stopped at a yield)   1 = running
 *         2 = value ready   3 = finished   4 = cancelled by the consumer
 */
typedef struct MicaGenCore {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    int state, started, refs;
    void (*thunk)(void *core, void *env);
    void (*env_free)(void *env);
    void *env;
    void *err;
    int64_t esize;
    mica_drop_fn edrop;
    char item[];
} MicaGenCore;

typedef struct MicaGen {
    MicaHdr h;
    MicaGenCore *g;
} MicaGen;

static void gen_core_unref(MicaGenCore *g) {
    pthread_mutex_lock(&g->mu);
    int left = --g->refs;
    pthread_mutex_unlock(&g->mu);
    if (left == 0) {
        if (g->err) mica_release(g->err);
        pthread_mutex_destroy(&g->mu);
        pthread_cond_destroy(&g->cv);
        free(g);
    }
}

static void *gen_tramp(void *p) {
    MicaGenCore *g = (MicaGenCore *)p;
    g->thunk(g, g->env); /* runs the body, then frees the environment */
    pthread_mutex_lock(&g->mu);
    if (mica_err) {
        if (g->state != 4) g->err = mica_err;
        else mica_release(mica_err);
        mica_err = NULL;
    }
    g->state = 3;
    pthread_cond_broadcast(&g->cv);
    pthread_mutex_unlock(&g->mu);
    gen_core_unref(g);
    return NULL;
}

static void gen_drop(void *p) {
    MicaGenCore *g = ((MicaGen *)p)->g;
    pthread_mutex_lock(&g->mu);
    if (!g->started) {
        g->state = 3;
        pthread_mutex_unlock(&g->mu);
        g->env_free(g->env);
    } else {
        if (g->state != 3) {
            g->state = 4; /* the body's pending yield returns false and the body unwinds */
            pthread_cond_broadcast(&g->cv);
            while (g->state != 3) pthread_cond_wait(&g->cv, &g->mu);
        }
        pthread_mutex_unlock(&g->mu);
    }
    gen_core_unref(g);
}

void *mica_gen_new(void *thunk, void *env, void *env_free, int64_t esize, mica_drop_fn edrop) {
    MicaGenCore *g = (MicaGenCore *)calloc(1, sizeof(MicaGenCore) + (size_t)(esize > 0 ? esize : 1));
    pthread_mutex_init(&g->mu, NULL);
    pthread_cond_init(&g->cv, NULL);
    g->thunk = (void (*)(void *, void *))thunk;
    g->env_free = (void (*)(void *))env_free;
    g->env = env;
    g->esize = esize;
    g->edrop = edrop;
    g->refs = 2; /* the handle and the body thread */
    MicaGen *h = (MicaGen *)mica_alloc(sizeof(MicaGen), gen_drop);
    h->g = g;
    return h;
}

/* consumer: run the body until its next yield; false when it has finished */
bool mica_gen_next(void *hp, void *out) {
    MicaGenCore *g = ((MicaGen *)hp)->g;
    pthread_mutex_lock(&g->mu);
    if (g->state == 3) {
        pthread_mutex_unlock(&g->mu);
        return false;
    }
    g->state = 1;
    if (!g->started) {
        g->started = 1;
        pthread_attr_t a;
        pthread_attr_init(&a);
        pthread_attr_setdetachstate(&a, PTHREAD_CREATE_DETACHED);
        pthread_attr_setstacksize(&a, 8u << 20);
        pthread_t t;
        if (pthread_create(&t, &a, gen_tramp, g) != 0) {
            pthread_mutex_unlock(&g->mu);
            mica_panic("could not start a generator thread", NULL);
        }
        pthread_attr_destroy(&a);
    } else {
        pthread_cond_broadcast(&g->cv);
    }
    while (g->state == 1) pthread_cond_wait(&g->cv, &g->mu);
    if (g->state == 2) {
        memcpy(out, g->item, (size_t)g->esize);
        g->state = 0;
        pthread_mutex_unlock(&g->mu);
        return true;
    }
    void *err = g->err;
    g->err = NULL;
    pthread_mutex_unlock(&g->mu);
    if (err) mica_uncaught(err);
    return false;
}

/* producer: hand a value to the consumer and pause; false if the consumer is gone */
bool mica_gen_yield(void *gp, const void *elem) {
    MicaGenCore *g = (MicaGenCore *)gp;
    pthread_mutex_lock(&g->mu);
    if (g->state == 4) {
        pthread_mutex_unlock(&g->mu);
        if (g->edrop) g->edrop((void *)elem);
        return false;
    }
    memcpy(g->item, elem, (size_t)g->esize);
    g->state = 2;
    pthread_cond_broadcast(&g->cv);
    while (g->state == 2 || g->state == 0) pthread_cond_wait(&g->cv, &g->mu);
    int cancelled = g->state == 4;
    pthread_mutex_unlock(&g->mu);
    return !cancelled;
}

/* wait for every future in a list; results are collected into a new list in order */
void *mica_future_wait_all(MicaList *fs, int64_t esize, mica_drop_fn edrop, void (*eretain)(void *)) {
    MicaList *out = esize > 0 ? mica_list_new(esize, edrop, fs->len) : NULL;
    for (int64_t i = 0; i < fs->len; i++) {
        void *f = ((void **)fs->data)[i];
        void *r = mica_future_wait(f);
        if (mica_err) {
            if (out) mica_release(out);
            return NULL;
        }
        if (out) {
            if (eretain) eretain(r);
            mica_list_push(out, r);
        }
    }
    return out;
}
