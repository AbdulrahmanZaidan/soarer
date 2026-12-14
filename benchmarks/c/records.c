/* Objects, strings and collections: 300,000 records with names and tag lists, grouped by
   category, tags counted, each group sorted by price, and a text report built (same work as
   the other versions; C looks categories and tags up by comparing strings, as there is no
   standard hash map). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef struct { long id; char *name; const char *category; const char **tags; long price; } Item;
static const char *CATEGORIES[] = {"weapon", "armor", "potion", "scroll", "food", "tool", "gem", "key"};
static const char *TAGS[] = {"rare", "common", "heavy", "light", "magic", "cursed", "blessed", "old", "new", "shiny"};
static int find(const char **names, int n, const char *s) {
    for (int i = 0; i < n; i++) if (strcmp(names[i], s) == 0) return i;
    return -1;
}
static int by_price(const void *a, const void *b) {
    const Item *x = *(Item *const *)a, *y = *(Item *const *)b;
    if (x->price != y->price) return x->price < y->price ? -1 : 1;
    return x->id < y->id ? -1 : x->id > y->id;
}
int main(void) {
    enum { N = 300000 };
    Item *items = malloc(N * sizeof *items);
    long seed = 12345;
    for (long i = 0; i < N; i++) {
        seed = (seed * 1103515245 + 12345) % 2147483648L;
        const char **tags = malloc(3 * sizeof *tags);
        tags[0] = TAGS[seed % 10]; tags[1] = TAGS[(seed / 10) % 10]; tags[2] = TAGS[(seed / 100) % 10];
        char buf[32];
        snprintf(buf, sizeof buf, "item%ld", i);
        items[i] = (Item){i, strdup(buf), CATEGORIES[(seed / 1000) % 8], tags, (seed / 8000) % 10000};
    }
    Item **groups[8]; long sizes[8] = {0}, caps[8];
    for (int c = 0; c < 8; c++) { caps[c] = 16; groups[c] = malloc(caps[c] * sizeof(Item *)); }
    long tag_counts[10] = {0};
    for (long i = 0; i < N; i++) {
        int c = find(CATEGORIES, 8, items[i].category);
        if (sizes[c] == caps[c]) { caps[c] *= 2; groups[c] = realloc(groups[c], caps[c] * sizeof(Item *)); }
        groups[c][sizes[c]++] = &items[i];
        for (int k = 0; k < 3; k++) tag_counts[find(TAGS, 10, items[i].tags[k])]++;
    }
    for (int c = 0; c < 8; c++) {
        Item **xs = groups[c];
        qsort(xs, sizes[c], sizeof *xs, by_price);
        long total = 0;
        for (long j = 0; j < sizes[c]; j++) total += xs[j]->price;
        printf("%s: %ld items, total %ld, cheapest %s %s %s\n", CATEGORIES[c], sizes[c], total,
               xs[0]->name, xs[1]->name, xs[2]->name);
    }
    for (int t = 0; t < 10; t++) printf("%s: %ld\n", TAGS[t], tag_counts[t]);
    size_t cap = 1 << 20, len = 0;
    char *report = malloc(cap);
    for (long i = 0; i < N; i++) {
        char line[128];
        const Item *x = &items[i];
        int n = snprintf(line, sizeof line, "%s%ld;%s;%s;%ld;%s|%s|%s", i ? "\n" : "", x->id, x->name,
                         x->category, x->price, x->tags[0], x->tags[1], x->tags[2]);
        if (len + n + 1 > cap) { cap *= 2; report = realloc(report, cap); }
        memcpy(report + len, line, n);
        len += n;
    }
    printf("report: %zu bytes\n", len);
    for (long i = 0; i < N; i++) { free(items[i].name); free(items[i].tags); }
    for (int c = 0; c < 8; c++) free(groups[c]);
    free(items); free(report);
    return 0;
}
