/* Soarer runtime ABI.  Every managed heap block starts with SoarHdr.
 * Reference counts are atomic; rc < 0 marks an immortal block (string literals). */
#ifndef SOAR_RT_H
#define SOAR_RT_H
/* the Microsoft C library calls strerror, fopen and friends unsafe; they are used safely here */
#if defined(_WIN32) && !defined(_CRT_SECURE_NO_WARNINGS)
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>

typedef void (*soar_drop_fn)(void *);

typedef struct SoarHdr {
    int64_t rc;
    soar_drop_fn drop;
} SoarHdr;

typedef struct SoarStr {
    SoarHdr h;
    int64_t len;
    char data[];
} SoarStr;

typedef struct SoarList {
    SoarHdr h;
    int64_t len, cap, esize;
    char *data;
    soar_drop_fn edrop;
} SoarList;

typedef struct SoarMap {
    SoarHdr h;
    int64_t len, cap, tomb;
    int32_t kkind, pad;
    int64_t ksize, vsize, slot;
    char *slots;      /* cap * slot bytes: key then value */
    uint8_t *state;   /* 0 empty, 1 full, 2 tombstone */
    uint64_t *hashes;
    soar_drop_fn kdrop, vdrop;
} SoarMap;

/* String builder. Short results (up to SOAR_SB_INLINE bytes) never touch the heap; the
   compiler allocates SoarSB on the stack ({ ptr, i64, i64, [104 x i8] } in codegen.py). */
#define SOAR_SB_INLINE 104
typedef struct SoarSB {
    char *buf;
    int64_t len, cap;
    char small[SOAR_SB_INLINE];
} SoarSB;

typedef struct SoarClosure {
    void *fn;
    void *env;
} SoarClosure;

/* memory */
void *soar_alloc(int64_t size, soar_drop_fn drop);
void soar_retain(void *p);
void soar_mark_threaded(void);
void soar_release(void *p);
void soar_drop_ptr_elem(void *slot);
void *soar_weak_make(void *obj);
void *soar_weak_get(void *w);
bool soar_weak_alive(void *w);
void *soar_raw_alloc(int64_t size);
void soar_raw_free(void *p);

/* errors and panics */
extern _Thread_local void *soar_err;
void soar_panic(const char *msg, const char *loc) __attribute__((noreturn));
void soar_panic_str(SoarStr *msg, const char *loc) __attribute__((noreturn));
void soar_panic_index(int64_t i, int64_t len, const char *loc) __attribute__((noreturn));
void soar_set_error(const char *msg);
void soar_uncaught(void *err) __attribute__((noreturn));
void soar_init(int argc, char **argv);
void soar_thread_setup(void);
void soar_small_flush(void);

/* strings */
SoarStr *soar_str_new(const char *data, int64_t len);
SoarStr *soar_str_concat(SoarStr *a, SoarStr *b);
SoarStr *soar_str_from_cstr(const char *c);
bool soar_str_eq(SoarStr *a, SoarStr *b);
int64_t soar_str_cmp(SoarStr *a, SoarStr *b);
uint64_t soar_hash_bytes(const void *p, int64_t n);

/* string builder */
void soar_sb_init(SoarSB *sb);
void soar_sb_cstr(SoarSB *sb, const char *s, int64_t n);
void soar_sb_str(SoarSB *sb, SoarStr *s);
void soar_sb_str_quoted(SoarSB *sb, SoarStr *s);
void soar_sb_i64(SoarSB *sb, int64_t v);
void soar_sb_u64(SoarSB *sb, uint64_t v);
void soar_sb_f64(SoarSB *sb, double v);
void soar_sb_f32(SoarSB *sb, float v);
void soar_sb_char(SoarSB *sb, int32_t c);
void soar_sb_char_quoted(SoarSB *sb, int32_t c);
void soar_sb_bool(SoarSB *sb, bool b);
void soar_sb_ptr(SoarSB *sb, void *p);
SoarStr *soar_sb_finish(SoarSB *sb);
void soar_sb_println(SoarSB *sb);

/* lists */
SoarList *soar_list_new(int64_t esize, soar_drop_fn edrop, int64_t cap);
void soar_list_push(SoarList *l, const void *elem);
void soar_list_pop(SoarList *l, void *out, const char *loc);
void soar_list_insert(SoarList *l, int64_t i, const void *elem, const char *loc);
void soar_list_remove(SoarList *l, int64_t i, void *out, const char *loc);
void soar_list_clear(SoarList *l);
void soar_list_reserve(SoarList *l, int64_t n);
SoarList *soar_list_slice(SoarList *l, int64_t lo, int64_t hi, soar_drop_fn eretain, const char *loc);

/* maps (kkind 0 = raw bytes, 1 = SoarStr*) */
SoarMap *soar_map_new(int32_t kkind, int64_t ksize, int64_t vsize, soar_drop_fn kdrop, soar_drop_fn vdrop);
void *soar_map_get(SoarMap *m, const void *key);
void *soar_map_slot(SoarMap *m, const void *key, bool *inserted);
bool soar_map_remove(SoarMap *m, const void *key);
int64_t soar_map_next(SoarMap *m, int64_t i);
void *soar_map_key_at(SoarMap *m, int64_t i);
void *soar_map_val_at(SoarMap *m, int64_t i);
void soar_map_clear(SoarMap *m);

void soar_discard_error(void);
SoarStr *soar_str_join(SoarList *l, SoarStr *sep);
bool soar_vt_is(void *vt, void *target);
#endif
