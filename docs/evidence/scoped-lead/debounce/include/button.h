#pragma once
#include <stdbool.h>
#include <stdint.h>
typedef struct { uint32_t start; bool candidate; bool stable; } Button;
bool sample(Button *b, bool raw, uint32_t now, uint32_t dwell);
