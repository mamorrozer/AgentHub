#include "ring.h"

int ring_peek(const Ring *r, int *out)
{
    if (r->count == 0u) {
        return 0;
    }
    *out = r->data[r->head];
    return 1;
}

void ring_reset(Ring *r)
{
    r->head = 0u;
    r->count = 0u;
}
