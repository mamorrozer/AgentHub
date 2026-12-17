#include "button.h"
int main(void) {
    Button b={0};
    return sample(&b,true,100,10)||!sample(&b,true,110,10)||!b.stable;
}
