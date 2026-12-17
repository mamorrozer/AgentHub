#include "button.h"
bool sample(Button *b, bool raw, uint32_t now, uint32_t dwell) {
    if (raw!=b->candidate) { b->candidate=raw; b->start=now; }
    if (raw!=b->stable && now>=b->start+dwell) { b->stable=raw; return true; }
    return false;
}
