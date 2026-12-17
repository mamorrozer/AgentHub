#include "edge_vision/inference_engine.hpp"
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <climits>
#include <random>
using namespace edge_vision;
int main(){
 int count=0;
 auto probe=[&](int a,int b,int x,int y){
    auto p=compute_letterbox(a,b,x,y);
    ++count;
    if (std::min({a,b,x,y})<=0) return p.scale==0 && p.pad_x==0 && p.pad_y==0;
    auto fitted=[](int s,int t,int l){return (2LL*s*t+l)/(2LL*l);};
    auto w=std::min<long long>(x,fitted(a,y,b));
    auto h=std::min<long long>(y,fitted(b,x,a));
    return p.src_w==a && p.src_h==b && p.dst_w==x && p.dst_h==y &&
      p.scale==std::min(float(x)/a,float(y)/b) && p.pad_x==(x-w)/2 && p.pad_y==(y-h)/2;
 };
 int failures=0;
 constexpr int dims[]={-1,0,1,2,3,7,13,640,16777217,INT_MAX-1,INT_MAX};
 for(int a:dims)for(int b:dims)for(int x:dims)for(int y:dims) failures+=!probe(a,b,x,y);
 std::mt19937 rng(123);
 for(int i=0;i<20000;++i) {
   int a=rng()&INT_MAX,b=rng()&INT_MAX,x=rng()&INT_MAX,y=rng()&INT_MAX;
   failures+=!probe(a,b,x,y);
 }
 std::printf("cases=%d mismatches=%d\n",count,failures);
 return failures?22:0;
}
