/* Allocation: binary trees built and walked, then freed (same work as the other versions). */
#include <stdio.h>
#include <stdlib.h>
typedef struct Node { struct Node *left, *right; } Node;
static Node *make(int d) {
    Node *n = malloc(sizeof *n);
    if (d == 0) { n->left = n->right = NULL; return n; }
    n->left = make(d - 1);
    n->right = make(d - 1);
    return n;
}
static long count(const Node *n) {
    long t = 1;
    if (n->left) t += count(n->left);
    if (n->right) t += count(n->right);
    return t;
}
static void release(Node *n) {
    if (n->left) release(n->left);
    if (n->right) release(n->right);
    free(n);
}
enum { MIN_DEPTH = 4, MAX_DEPTH = 16 };
int main(void) {
    Node *stretch = make(MAX_DEPTH + 1);
    printf("stretch tree of depth %d: %ld nodes\n", MAX_DEPTH + 1, count(stretch));
    release(stretch);
    Node *long_lived = make(MAX_DEPTH);
    for (int d = MIN_DEPTH; d <= MAX_DEPTH; d += 2) {
        long trees = 1L << (MAX_DEPTH - d + MIN_DEPTH), nodes = 0;
        for (long i = 0; i < trees; i++) {
            Node *t = make(d);
            nodes += count(t);
            release(t);
        }
        printf("%ld trees of depth %d: %ld nodes\n", trees, d, nodes);
    }
    printf("long-lived tree of depth %d: %ld nodes\n", MAX_DEPTH, count(long_lived));
    release(long_lived);
    return 0;
}
