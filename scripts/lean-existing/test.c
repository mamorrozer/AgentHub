#include "ring.h"
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define CHECK(expr) do { ++checks; if (!(expr)) { fprintf(stderr,"line %d assertion %u failed: %s\n",__LINE__,checks,#expr); return 1; } } while(0)
int main(void) {
    unsigned checks = 0;
    Ring q = {0};
    int v = 42;
    CHECK(!ring_pop(&q,&v) && v==42);
    CHECK(!ring_peek(&q,&v) && v==42);
    for(int i=0;i<7;i++) CHECK(ring_push(&q,i)==1);
    CHECK(!ring_push(&q,99));
    CHECK(ring_peek(&q,&v)==1 && v==0);
    for(int i=0;i<4;i++) CHECK(ring_pop(&q,&v)==1 && v==i);
    for(int i=7;i<11;i++) CHECK(ring_push(&q,i)==1);
    for(int i=4;i<11;i++) CHECK(ring_pop(&q,&v)==1 && v==i);
    CHECK(ring_push(&q,INT_MIN)==1);
    CHECK(ring_push(&q,INT_MAX)==1);
    CHECK(ring_pop(&q,&v)==1 && v==INT_MIN);
    CHECK(ring_peek(&q,&v)==1 && v==INT_MAX);
    ring_reset(&q);
    CHECK(q.head==0 && q.count==0);
    int ref[7]={0};
    unsigned n=0;
    uint32_t seed=20261216;
    for(unsigned i=0;i<10000;i++){
        seed=1664525u*seed+1013904223u;
        unsigned op=(seed>>24)%16;
        int x=(int)(seed>>1);
        int expected=1, actual=1, output=-1;
        v=-1;
        if(op<8){
            expected=n<7;
            if(expected) ref[n++]=x;
            actual=ring_push(&q,x);
        }else if(op<13){
            expected=n>0;
            if(expected){output=ref[0]; --n; memmove(ref,ref+1,n*sizeof(int));}
            actual=ring_pop(&q,&v);
        }else if(op<15){
            expected=n>0;
            if(expected) output=ref[0];
            actual=ring_peek(&q,&v);
        }else{
            n=0;
            ring_reset(&q);
        }
        CHECK(actual==expected);
        CHECK(v==output);
        CHECK(q.count==n && q.head<7);
        v=-1;
        CHECK(ring_peek(&q,&v)==(n>0) && v==(n?ref[0]:-1));
    }
    printf("assertions=%u operations=10000\n",checks);
    return 0;
}
