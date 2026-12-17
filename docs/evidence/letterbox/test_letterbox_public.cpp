#include "edge_vision/inference_engine.hpp"
int main(){
    auto p=edge_vision::compute_letterbox(1920,1080,640,640);
    auto z=edge_vision::compute_letterbox(0,2,2,2);
    return p.pad_x!=0 || p.pad_y!=140 || z.scale!=0;
}
