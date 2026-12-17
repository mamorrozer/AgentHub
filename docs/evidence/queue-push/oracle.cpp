// C++17 public API oracle. A prvalue initializes push's by-value parameter directly.
// The failure is injected only when the queue tries to move it into storage.
#include "edge_vision/ring_buffer.hpp"
#include <algorithm>
#include <atomic>
#include <chrono>
#include <iostream>
#include <thread>
#include <utility>
#include <vector>

namespace {
struct Problem { int tag; };
struct Value {
    int id;
    explicit Value(int n) : id(n) {}
    Value(const Value&) = delete;
    Value& operator=(const Value&) = delete;
    Value(Value&& from) : id(std::exchange(from.id, 0)) {
        if (id < 0) throw Problem{id};
    }
    Value& operator=(Value&& from) noexcept {
        id = std::exchange(from.id, 0);
        return *this;
    }
};
using Queue = edge_vision::BoundedDropOldestQueue<Value>;

bool rejects(Queue& q, int tag, int mode) {
    bool evicted = (mode == 2);
    try { q.push(Value(tag), mode == 0 ? nullptr : &evicted); }
    catch (const Problem& e) { return e.tag == tag && !evicted; }
    catch (...) { return false; }
    return false;
}

struct Trial {
    const std::size_t cap;
    Queue q;
    std::vector<int> fifo;
    std::size_t high = 0, pushed = 0, dropped = 0;
    bool closed = false, ok = true;
    explicit Trial(std::size_t n) : cap(n), q(n) {}

    void check() {
        const auto s = q.snapshot();
        ok &= s.size == fifo.size() && s.high_watermark == high && s.capacity == cap
            && s.pushed_count == pushed && s.dropped_count == dropped && s.closed == closed
            && q.size() == fifo.size() && q.high_watermark() == high && q.capacity() == cap
            && q.pushed_count() == pushed && q.dropped_count() == dropped && q.is_closed() == closed;
    }
    void push(int id) {
        const bool evict = !closed && fifo.size() == cap;
        bool flag = !evict;
        ok &= q.push(Value(id), &flag) == !closed && flag == evict;
        if (evict) { fifo.erase(fifo.begin()); ++dropped; }
        if (!closed) { fifo.push_back(id); ++pushed; high = std::max(high, fifo.size()); }
        check();
    }
    void pop(bool timed) {
        Value out(0);
        const bool took = timed ? q.pop_for(std::chrono::milliseconds(0), out) : q.try_pop(out);
        ok &= took == !fifo.empty();
        if (!fifo.empty()) { ok &= out.id == fifo.front(); fifo.erase(fifo.begin()); }
        check();
    }
    bool run(int kind, int mode) {
        const std::size_t fill[] = {0, cap - 1, cap, cap * 3 + 5, cap * 2, cap, cap, cap, cap};
        for (std::size_t i = 0; i < fill[kind]; ++i) push(static_cast<int>(i) + 1);
        if (kind == 4) pop(false); // below capacity, with prior drops and peak
        if (kind == 5 || kind == 6) {
            q.close(); closed = true; check();
            push(-999); // rejected before any move
            if (kind == 6) {
                q.reset(); closed = false; fifo.clear(); pushed = dropped = high = 0; check();
                for (std::size_t i = 0; i < cap; ++i) push(static_cast<int>(i) + 100);
            }
        }
        if (kind == 7) {
            std::atomic<bool> correct{true};
            std::vector<std::thread> threads;
            for (int i = 1; i <= 4; ++i) threads.emplace_back([&, i] {
                for (int j = 0; j < 32; ++j)
                    if (!rejects(q, -(100 * i + j), mode)) correct = false;
            });
            for (auto& t : threads) t.join();
            ok &= correct.load(); check();
        } else if (!closed) {
            for (int tag : {-1, -2}) { ok &= rejects(q, tag, mode); check(); }
        }
        // Check an immediate retry separately. Other cases drain the original FIFO first.
        if (kind == 8) push(700);
        while (!fifo.empty()) pop(fifo.size() % 2 == 0);
        pop(false); pop(true);
        if (!closed) { push(701); pop(true); push(702); pop(false); }
        return ok;
    }
};
}

int main() {
    const char* names[] = {"empty", "partial", "full", "wrapped", "after-pop", "closed", "reset", "parallel", "retry"};
    int total = 0, failed = 0;
    for (int kind = 0; kind < 9; ++kind) {
        int cases = 0, bad = 0;
        for (std::size_t cap : {1, 2, 3, 7, 16, 129}) {
            if (kind == 1 && cap == 1) continue;
            for (int mode = 0; mode < (kind == 5 ? 1 : 3); ++mode) {
                ++cases;
                try { if (!Trial(cap).run(kind, mode)) ++bad; }
                catch (...) { ++bad; }
            }
        }
        total += cases; failed += bad;
        std::cout << names[kind] << " cases=" << cases << " failed=" << bad << '\n';
    }
    std::cout << "TOTAL cases=" << total << " failed=" << failed << '\n';
    return failed ? 1 : 0;
}
