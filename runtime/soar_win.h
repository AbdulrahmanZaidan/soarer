/* Soarer runtime on Windows: the few POSIX pieces the runtime uses (threads, locks,
 * condition variables, thread-local keys, clocks, sleeping, time conversion, getline),
 * written with Win32. Included by the runtime's C files instead of the POSIX headers when
 * _WIN32 is defined (clang targeting x86_64-pc-windows-msvc or aarch64-pc-windows-msvc).
 *
 * Paths and text cross the runtime as UTF-8; soar_wide/soar_utf8 convert for the
 * Windows "W" functions, and paths given back to Soarer code use forward slashes. */
#ifndef SOAR_WIN_H
#define SOAR_WIN_H
#ifdef _WIN32

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <direct.h>
#include <errno.h>
#include <fcntl.h>
#include <io.h>
#include <malloc.h>
#include <process.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>

typedef intptr_t ssize_t;

/* ------------------------------------------------------------------ text */
/* UTF-8 to UTF-16; free() the result */
static inline wchar_t *soar_wide(const char *s) {
    int n = MultiByteToWideChar(CP_UTF8, 0, s, -1, NULL, 0);
    wchar_t *w = (wchar_t *)malloc(sizeof(wchar_t) * (size_t)(n > 0 ? n : 1));
    if (n <= 0) { w[0] = 0; return w; }
    MultiByteToWideChar(CP_UTF8, 0, s, -1, w, n);
    return w;
}
/* UTF-16 to UTF-8; free() the result */
static inline char *soar_utf8(const wchar_t *w) {
    int n = WideCharToMultiByte(CP_UTF8, 0, w, -1, NULL, 0, NULL, NULL);
    char *s = (char *)malloc((size_t)(n > 0 ? n : 1));
    if (n <= 0) { s[0] = 0; return s; }
    WideCharToMultiByte(CP_UTF8, 0, w, -1, s, n, NULL, NULL);
    return s;
}
static inline void soar_slashes(char *s) {
    for (; *s; s++)
        if (*s == '\\') *s = '/';
}

/* ------------------------------------------------------------------ locks */
typedef SRWLOCK pthread_mutex_t;
typedef CONDITION_VARIABLE pthread_cond_t;
typedef INIT_ONCE pthread_once_t;
#define PTHREAD_MUTEX_INITIALIZER SRWLOCK_INIT
#define PTHREAD_COND_INITIALIZER CONDITION_VARIABLE_INIT
#define PTHREAD_ONCE_INIT INIT_ONCE_STATIC_INIT

static inline int pthread_mutex_init(pthread_mutex_t *m, const void *attr) {
    (void)attr;
    InitializeSRWLock(m);
    return 0;
}
static inline int pthread_mutex_destroy(pthread_mutex_t *m) { (void)m; return 0; }
static inline int pthread_mutex_lock(pthread_mutex_t *m) { AcquireSRWLockExclusive(m); return 0; }
static inline int pthread_mutex_unlock(pthread_mutex_t *m) { ReleaseSRWLockExclusive(m); return 0; }
static inline int pthread_mutex_trylock(pthread_mutex_t *m) { return TryAcquireSRWLockExclusive(m) ? 0 : EBUSY; }

static inline int pthread_cond_init(pthread_cond_t *c, const void *attr) {
    (void)attr;
    InitializeConditionVariable(c);
    return 0;
}
static inline int pthread_cond_destroy(pthread_cond_t *c) { (void)c; return 0; }
static inline int pthread_cond_wait(pthread_cond_t *c, pthread_mutex_t *m) {
    SleepConditionVariableSRW(c, m, INFINITE, 0);
    return 0;
}
static inline int pthread_cond_signal(pthread_cond_t *c) { WakeConditionVariable(c); return 0; }
static inline int pthread_cond_broadcast(pthread_cond_t *c) { WakeAllConditionVariable(c); return 0; }

static BOOL CALLBACK soar_once_tramp(PINIT_ONCE once, PVOID fn, PVOID *ctx) {
    (void)once;
    (void)ctx;
    ((void (*)(void))fn)();
    return TRUE;
}
static inline int pthread_once(pthread_once_t *o, void (*fn)(void)) {
    InitOnceExecuteOnce(o, soar_once_tramp, (PVOID)fn, NULL);
    return 0;
}

/* ------------------------------------------------------------------ clocks */
#ifndef CLOCK_REALTIME
#define CLOCK_REALTIME 0
#endif
#ifndef CLOCK_MONOTONIC
#define CLOCK_MONOTONIC 1
#endif
typedef int clockid_t;
static inline int soar_clock_gettime(clockid_t id, struct timespec *ts) {
    if (id == CLOCK_MONOTONIC) {
        static LARGE_INTEGER freq;
        if (!freq.QuadPart) QueryPerformanceFrequency(&freq);
        LARGE_INTEGER c;
        QueryPerformanceCounter(&c);
        ts->tv_sec = (time_t)(c.QuadPart / freq.QuadPart);
        ts->tv_nsec = (long)((c.QuadPart % freq.QuadPart) * 1000000000LL / freq.QuadPart);
        return 0;
    }
    FILETIME ft;
    GetSystemTimePreciseAsFileTime(&ft);
    uint64_t t = ((uint64_t)ft.dwHighDateTime << 32 | ft.dwLowDateTime) - 116444736000000000ULL; /* to 1970 */
    ts->tv_sec = (time_t)(t / 10000000ULL);
    ts->tv_nsec = (long)(t % 10000000ULL) * 100;
    return 0;
}
#define clock_gettime soar_clock_gettime

/* sleeps with a high-resolution timer (Sleep alone rounds to the 15.6 ms system tick) */
static inline int soar_nanosleep(const struct timespec *req, struct timespec *rem) {
    if (rem) { rem->tv_sec = 0; rem->tv_nsec = 0; }
    LONGLONG ticks = (LONGLONG)req->tv_sec * 10000000LL + req->tv_nsec / 100; /* 100 ns units */
    if (ticks <= 0) { SwitchToThread(); return 0; }
    HANDLE t = CreateWaitableTimerExW(NULL, NULL, CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, TIMER_ALL_ACCESS);
    if (!t) {
        Sleep((DWORD)((ticks + 9999) / 10000));
        return 0;
    }
    LARGE_INTEGER due;
    due.QuadPart = -ticks;
    SetWaitableTimer(t, &due, 0, NULL, NULL, FALSE);
    WaitForSingleObject(t, INFINITE);
    CloseHandle(t);
    return 0;
}
#define nanosleep soar_nanosleep

static inline int pthread_cond_timedwait(pthread_cond_t *c, pthread_mutex_t *m, const struct timespec *abs) {
    struct timespec now;
    soar_clock_gettime(CLOCK_REALTIME, &now);
    double ms = (double)(abs->tv_sec - now.tv_sec) * 1000.0 + (double)(abs->tv_nsec - now.tv_nsec) / 1e6;
    if (ms < 0) ms = 0;
    if (!SleepConditionVariableSRW(c, m, (DWORD)ms, 0)) return ETIMEDOUT;
    return 0;
}

static inline struct tm *gmtime_r(const time_t *t, struct tm *out) { return gmtime_s(out, t) == 0 ? out : NULL; }
static inline struct tm *localtime_r(const time_t *t, struct tm *out) { return localtime_s(out, t) == 0 ? out : NULL; }
#define timegm _mkgmtime

/* ------------------------------------------------------------------ threads */
typedef HANDLE pthread_t;
typedef struct { size_t stack; } pthread_attr_t;
typedef DWORD pthread_key_t;

static inline int pthread_attr_init(pthread_attr_t *a) { a->stack = 0; return 0; }
static inline int pthread_attr_destroy(pthread_attr_t *a) { (void)a; return 0; }
static inline int pthread_attr_setstacksize(pthread_attr_t *a, size_t n) { a->stack = n; return 0; }

typedef struct { void *(*fn)(void *); void *arg; } SoarThreadStart;
static unsigned __stdcall soar_thread_tramp(void *p) {
    SoarThreadStart s = *(SoarThreadStart *)p;
    free(p);
    s.fn(s.arg);
    return 0;
}
static inline int pthread_create(pthread_t *t, const pthread_attr_t *a, void *(*fn)(void *), void *arg) {
    SoarThreadStart *s = (SoarThreadStart *)malloc(sizeof *s);
    s->fn = fn;
    s->arg = arg;
    unsigned stack = a && a->stack ? (unsigned)a->stack : 8u << 20;
    uintptr_t h = _beginthreadex(NULL, stack, soar_thread_tramp, s, STACK_SIZE_PARAM_IS_A_RESERVATION, NULL);
    if (!h) { free(s); return EAGAIN; }
    *t = (HANDLE)h;
    return 0;
}
static inline int pthread_join(pthread_t t, void **res) {
    (void)res;
    WaitForSingleObject(t, INFINITE);
    CloseHandle(t);
    return 0;
}
static inline int pthread_detach(pthread_t t) { CloseHandle(t); return 0; }

static inline int pthread_key_create(pthread_key_t *k, void (*dtor)(void *)) {
    (void)dtor;
    *k = TlsAlloc();
    return *k == TLS_OUT_OF_INDEXES ? EAGAIN : 0;
}
static inline int pthread_setspecific(pthread_key_t k, const void *v) { TlsSetValue(k, (LPVOID)v); return 0; }
static inline void *pthread_getspecific(pthread_key_t k) { return TlsGetValue(k); }

static inline int sched_yield(void) { SwitchToThread(); return 0; }

/* ------------------------------------------------------------------ small helpers */
static inline ssize_t getline(char **line, size_t *cap, FILE *f) {
    if (!*line || *cap == 0) {
        *cap = 128;
        *line = (char *)malloc(*cap);
    }
    size_t n = 0;
    int c;
    while ((c = fgetc(f)) != EOF) {
        if (n + 2 > *cap) {
            *cap *= 2;
            *line = (char *)realloc(*line, *cap);
        }
        (*line)[n++] = (char)c;
        if (c == '\n') break;
    }
    if (n == 0 && c == EOF) return -1;
    (*line)[n] = 0;
    return (ssize_t)n;
}

#define isatty _isatty
#define getpid _getpid

static inline int setenv(const char *name, const char *v, int overwrite) {
    (void)overwrite;
    return _putenv_s(name, v);
}

#endif /* _WIN32 */
#endif /* SOAR_WIN_H */
