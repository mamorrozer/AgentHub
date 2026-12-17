#include "button.h"
#include <stdio.h>
int main(void){
    unsigned count=0;
    for(unsigned seq=0;seq<1024;++seq)for(unsigned dwell=0;dwell<=5;++dwell){
        Button b={0}; unsigned last=0; bool prev=false, stable=false;
        for(unsigned t=0;t<10;++t){
            bool raw=(seq>>t)&1;
            if(raw!=prev){last=t;prev=raw;}
            bool event=raw!=stable && t-last>=dwell;
            if(event)stable=raw;
            if(sample(&b,raw,UINT32_MAX-4u+t,dwell)!=event||b.stable!=stable)return 22;
            ++count;
        }
    }
    printf("SAMPLES %u\n",count);
    return 0;
}
