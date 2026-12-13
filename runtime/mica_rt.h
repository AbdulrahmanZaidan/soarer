/* Mica runtime ABI.  Every managed heap block starts with MicaHdr.
 * Reference counts are atomic; rc < 0 marks an immortal block (string literals). */
#ifndef MICA_RT_H
#define MICA_RT_H
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>

typedef void (*mica_drop_fn)(void *);

typedef struct MicaHdr {
    int64_t rc;
    mica_drop_fn drop;
} MicaHdr;

typedef struct MicaStr {
    MicaHdr h;
    int64_t len;
    char data[];
} MicaStr;

typedef struct MicaList {
    MicaHdr h;
    int64_t len, cap, esize;
    char *data;
    mica_drop_fn edrop;
} MicaList;

typedef struct MicaMap {
    MicaHdr h;
    int64_t len, cap, tomb;
    int32_t kkind, pad;
    int64_t ksize, vsize, slot;
    char *slots;      /* cap * slot bytes: key then value */
    uint8_t *state;   /* 0 empty, 1 full, 2 tombstone */
    uint64_t *hashes;
    mica_drop_fn kdrop, vdrop;
} MicaMap;

typedef struct MicaSB {
    char *buf;
    int64_t len, cap;
} MicaSB;

typedef struct MicaClosure {
    void *fn;
    void *env;
} MicaClosure;

/* memory */
void *mica_alloc(int64_t size, mica_drop_fn drop);
void mica_retain(void *p);
void mica_release(void *p);
void *mica_raw_alloc(int64_t size);
void mica_raw_free(void *p);

/* errors and panics */
extern _Thread_local void *mica_err;
void mica_panic(const char *msg, const char *loc) __attribute__((noreturn));
void mica_panic_str(MicaStr *msg, const char *loc) __attribute__((noreturn));
void mica_panic_index(int64_t i, int64_t len, const char *loc) __attribute__((noreturn));
void mica_set_error(const char *msg);
void mica_uncaught(void *err) __attribute__((noreturn));
void mica_init(int argc, char **argv);

/* strings */
MicaStr *mica_str_new(const char *data, int64_t len);
MicaStr *mica_str_concat(MicaStr *a, MicaStr *b);
MicaStr *mica_str_from_cstr(const char *c);
bool mica_str_eq(MicaStr *a, MicaStr *b);
int64_t mica_str_cmp(MicaStr *a, MicaStr *b);
uint64_t mica_hash_bytes(const void *p, int64_t n);

/* string builder */
void mica_sb_init(MicaSB *sb);
void mica_sb_cstr(MicaSB *sb, const char *s, int64_t n);
void mica_sb_str(MicaSB *sb, MicaStr *s);
void mica_sb_str_quoted(MicaSB *sb, MicaStr *s);
void mica_sb_i64(MicaSB *sb, int64_t v);
void mica_sb_u64(MicaSB *sb, uint64_t v);
void mica_sb_f64(MicaSB *sb, double v);
void mica_sb_f32(MicaSB *sb, float v);
void mica_sb_char(MicaSB *sb, int32_t c);
void mica_sb_char_quoted(MicaSB *sb, int32_t c);
void mica_sb_bool(MicaSB *sb, bool b);
void mica_sb_ptr(MicaSB *sb, void *p);
MicaStr *mica_sb_finish(MicaSB *sb);
void mica_sb_println(MicaSB *sb);

/* lists */
MicaList *mica_list_new(int64_t esize, mica_drop_fn edrop, int64_t cap);
void mica_list_push(MicaList *l, const void *elem);
void mica_list_pop(MicaList *l, void *out, const char *loc);
void mica_list_insert(MicaList *l, int64_t i, const void *elem, const char *loc);
void mica_list_remove(MicaList *l, int64_t i, void *out, const char *loc);
void mica_list_clear(MicaList *l);
void mica_list_reserve(MicaList *l, int64_t n);
MicaList *mica_list_slice(MicaList *l, int64_t lo, int64_t hi, mica_drop_fn eretain, const char *loc);

/* maps (kkind 0 = raw bytes, 1 = MicaStr*) */
MicaMap *mica_map_new(int32_t kkind, int64_t ksize, int64_t vsize, mica_drop_fn kdrop, mica_drop_fn vdrop);
void *mica_map_get(MicaMap *m, const void *key);
void *mica_map_slot(MicaMap *m, const void *key, bool *inserted);
bool mica_map_remove(MicaMap *m, const void *key);
int64_t mica_map_next(MicaMap *m, int64_t i);
void *mica_map_key_at(MicaMap *m, int64_t i);
void *mica_map_val_at(MicaMap *m, int64_t i);
void mica_map_clear(MicaMap *m);

void mica_discard_error(void);
MicaStr *mica_str_join(MicaList *l, MicaStr *sep);
bool mica_vt_is(void *vt, void *target);
#endif
