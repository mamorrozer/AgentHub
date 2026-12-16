#include "ring.h"

int ring_push(Ring *r, int value) {
    if (r->count == 7) {
        return 0;
    }
    unsigned idx = (r->head + r->count) % 7;
    r->data[idx] = value;
    r->count++;
    return 1;
}

int ring_pop(Ring *r, int *out) {
    if (r->count == 0) {
        return 0;
    }
    *out = r->data[r->head];
    r->head = (r->head + 1) % 7;
    r->count--;
    return 1;
}
