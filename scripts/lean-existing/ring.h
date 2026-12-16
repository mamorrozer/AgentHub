#ifndef RING_H
#define RING_H

typedef struct {
    int data[7];
    unsigned head;
    unsigned count;
} Ring;

int ring_push(Ring *, int);
int ring_pop(Ring *, int *);
int ring_peek(const Ring *, int *);
void ring_reset(Ring *);

#endif
