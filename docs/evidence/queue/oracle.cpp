// Exercise the old two-call interleaving and check snapshot consistency under contention.
#include "edge_vision/ring_buffer.hpp"
#include <algorithm>
#include <atomic>
#include <cstdlib>
#include <iostream>
#include <memory>
#include <thread>
#include <vector>

using Q = edge_vision::BoundedDropOldestQueue<std::unique_ptr<int>>;

static void require(bool ok) {
    if (!ok) std::abort();
}

int main() {
    Q q(7);
    for (int i=0; i<7; ++i) require(q.push(std::make_unique<int>(i)));
    const auto pushed = q.pushed_count();
    require(q.push(std::make_unique<int>(7)));
    const auto dropped = q.dropped_count();
    require(pushed==7 && dropped==1); // never jointly true
    std::cout << "split getter interleaving: pushed=7 dropped=1 (inconsistent)\n";
#ifdef CHECK_SNAPSHOT
    auto first = q.snapshot();
    require(first.pushed_count==8 && first.dropped_count==1);
    q.reset();
    std::atomic<unsigned> ready{0}, finished{0};
    std::atomic<bool> start{false};
    std::vector<std::thread> threads;
    constexpr unsigned writers=4, readers=3, each=25000;
    for (unsigned i=0; i<writers; ++i) {
        threads.emplace_back([&]() {
            ++ready;
            while (!start) std::this_thread::yield();
            for (unsigned k=0; k<each; ++k)
                require(q.push(std::make_unique<int>(k)));
            ++finished;
        });
    }
    for (unsigned i=0; i<readers; ++i) {
        threads.emplace_back([&]() {
            ++ready;
            while (!start) std::this_thread::yield();
            uint64_t last=0;
            do {
                auto s = q.snapshot();
                require(s.capacity==7 && !s.closed);
                require(s.pushed_count>=last && s.pushed_count<=writers*each);
                require(s.size==std::min<uint64_t>(s.pushed_count,7));
                require(s.high_watermark==s.size);
                require(s.pushed_count==s.size+s.dropped_count);
                last=s.pushed_count;
            } while (finished<writers);
        });
    }
    while (ready!=writers+readers) std::this_thread::yield();
    start=true;
    for (auto& thread:threads) thread.join();
    q.close();
    require(!q.push(std::make_unique<int>(9)));
    const Q& immutable = q;
    auto final = immutable.snapshot();
    require(final.closed && final.pushed_count==writers*each && final.dropped_count==writers*each-7);
    std::unique_ptr<int> frame;
    while (q.try_pop(frame)) {}
    require(q.snapshot().size==0 && q.snapshot().high_watermark==7);
    q.reset();
    require(!q.snapshot().closed && !q.snapshot().pushed_count && !q.snapshot().high_watermark);
    require(first.pushed_count==8 && final.size==7);
    std::cout << "100000 writes, 3 concurrent readers and lifecycle checks PASS\n";
#endif
}
