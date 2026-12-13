/* Soarer system runtime: threads, thread pool, futures, channels, sync primitives,
 * time, randomness and the file system. */
#include "soar_rt.h"

#include <dirent.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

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
    long n = sysconf(_SC_NPROCESSORS_ONLN);
    return n > 0 ? n : 1;
}

static void pool_start(void) {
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
    f->h.rc = 2; /* one for the caller, one for the job */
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
    ((void (*)(void *))a->c.fn)(a->c.env);
    if (a->c.env) soar_release(a->c.env);
    if (soar_err) { soar_release(soar_err); soar_err = NULL; }
    free(a);
    return NULL;
}
/* start a dedicated OS thread running a closure; returns a handle for join */
void *soar_thread_start(SoarClosure *c) {
    ThreadArg *a = (ThreadArg *)malloc(sizeof(ThreadArg));
    a->c = *c;
    if (a->c.env) soar_retain(a->c.env);
    pthread_t *t = (pthread_t *)malloc(sizeof(pthread_t));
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

int64_t soar_clock_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

double soar_time_now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

void soar_sleep(double secs) {
    if (secs <= 0) return;
    fflush(stdout);
    struct timespec ts;
    ts.tv_sec = (time_t)secs;
    ts.tv_nsec = (long)((secs - (double)ts.tv_sec) * 1e9);
    while (nanosleep(&ts, &ts) == -1 && errno == EINTR) {
    }
}

SoarStr *soar_time_format(double t, SoarStr *fmt) {
    time_t tt = (time_t)t;
    struct tm tmv;
    localtime_r(&tt, &tmv);
    char buf[256];
    size_t n = strftime(buf, sizeof buf, fmt->data, &tmv);
    return soar_str_new(buf, (int64_t)n);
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
SoarStr *soar_file_read(SoarStr *path) {
    FILE *f = fopen(path->data, "rb");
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
    FILE *f = fopen(path->data, mode);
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
    struct stat st;
    return stat(path->data, &st) == 0;
}
bool soar_is_dir(SoarStr *path) {
    struct stat st;
    return stat(path->data, &st) == 0 && S_ISDIR(st.st_mode);
}
int64_t soar_file_size(SoarStr *path) {
    struct stat st;
    if (stat(path->data, &st) != 0) {
        soar_set_error("cannot read file size");
        return 0;
    }
    return (int64_t)st.st_size;
}
void soar_file_remove(SoarStr *path) {
    if (remove(path->data) != 0) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot remove \"%.400s\": %s", path->data, strerror(errno));
        soar_set_error(buf);
    }
}
void soar_make_dir(SoarStr *path) {
    if (mkdir(path->data, 0755) != 0 && errno != EEXIST) {
        char buf[600];
        snprintf(buf, sizeof buf, "cannot create directory \"%.400s\": %s", path->data, strerror(errno));
        soar_set_error(buf);
    }
}
SoarList *soar_list_dir(SoarStr *path) {
    SoarList *l = soar_list_new(sizeof(void *), soar_drop_ptr_elem, 8);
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
}

/* low-level file handles */
void *soar_fopen(SoarStr *path, SoarStr *mode) {
    FILE *f = fopen(path->data, mode->data);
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

/* ------------------------------------------------------------------ generators
 * A generator body runs on its own thread, but strictly alternating with its
 * consumer (a baton is passed back and forth), so it behaves like a coroutine:
 * the body runs only while the consumer waits in soar_gen_next, and side effects
 * happen in the same order as in a single-threaded program.
 *
 * States: 0 = paused (not started, or stopped at a yield)   1 = running
 *         2 = value ready   3 = finished   4 = cancelled by the consumer
 */
typedef struct SoarGenCore {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    int state, started, refs;
    void (*thunk)(void *core, void *env);
    void (*env_free)(void *env);
    void *env;
    void *err;
    int64_t esize;
    soar_drop_fn edrop;
    char item[];
} SoarGenCore;

typedef struct SoarGen {
    SoarHdr h;
    SoarGenCore *g;
} SoarGen;

static void gen_core_unref(SoarGenCore *g) {
    pthread_mutex_lock(&g->mu);
    int left = --g->refs;
    pthread_mutex_unlock(&g->mu);
    if (left == 0) {
        if (g->err) soar_release(g->err);
        pthread_mutex_destroy(&g->mu);
        pthread_cond_destroy(&g->cv);
        free(g);
    }
}

static void *gen_tramp(void *p) {
    SoarGenCore *g = (SoarGenCore *)p;
    g->thunk(g, g->env); /* runs the body, then frees the environment */
    pthread_mutex_lock(&g->mu);
    if (soar_err) {
        if (g->state != 4) g->err = soar_err;
        else soar_release(soar_err);
        soar_err = NULL;
    }
    g->state = 3;
    pthread_cond_broadcast(&g->cv);
    pthread_mutex_unlock(&g->mu);
    gen_core_unref(g);
    return NULL;
}

static void gen_drop(void *p) {
    SoarGenCore *g = ((SoarGen *)p)->g;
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

void *soar_gen_new(void *thunk, void *env, void *env_free, int64_t esize, soar_drop_fn edrop) {
    SoarGenCore *g = (SoarGenCore *)calloc(1, sizeof(SoarGenCore) + (size_t)(esize > 0 ? esize : 1));
    pthread_mutex_init(&g->mu, NULL);
    pthread_cond_init(&g->cv, NULL);
    g->thunk = (void (*)(void *, void *))thunk;
    g->env_free = (void (*)(void *))env_free;
    g->env = env;
    g->esize = esize;
    g->edrop = edrop;
    g->refs = 2; /* the handle and the body thread */
    SoarGen *h = (SoarGen *)soar_alloc(sizeof(SoarGen), gen_drop);
    h->g = g;
    return h;
}

/* consumer: run the body until its next yield; false when it has finished */
bool soar_gen_next(void *hp, void *out) {
    SoarGenCore *g = ((SoarGen *)hp)->g;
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
            soar_panic("could not start a generator thread", NULL);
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
    if (err) soar_uncaught(err);
    return false;
}

/* producer: hand a value to the consumer and pause; false if the consumer is gone */
bool soar_gen_yield(void *gp, const void *elem) {
    SoarGenCore *g = (SoarGenCore *)gp;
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
