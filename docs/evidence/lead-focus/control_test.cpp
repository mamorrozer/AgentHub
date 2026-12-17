// Regression tests for exception safety of
// edge_vision::BoundedDropOldestQueue<T>::push.
//
// Independent main, no dependency on assert(): assertions stay active when
// NDEBUG is defined. Every failed check prints
//   [FAIL] tests/test_push_exception.cpp:<line> expected <expression>
// and makes main return 1 while the remaining checks still run.

#include "edge_vision/ring_buffer.hpp"

#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <iostream>
#include <stdexcept>
#include <string>
#include <thread>
#include <type_traits>
#include <utility>
#include <vector>

namespace {

using edge_vision::BoundedDropOldestQueue;

int g_failures = 0;

#define CHECK_TRUE(cond)                                                          \
    do {                                                                          \
        if (!(cond)) {                                                            \
            std::cerr << "[FAIL] " << __FILE__ << ":" << __LINE__                 \
                      << " expected " << #cond << "\n";                           \
            ++g_failures;                                                         \
        }                                                                         \
    } while (false)

#define CHECK_EQ(a, b)                                                            \
    do {                                                                          \
        const auto& _va = (a);                                                    \
        const auto& _vb = (b);                                                    \
        if (!(_va == _vb)) {                                                      \
            std::cerr << "[FAIL] " << __FILE__ << ":" << __LINE__                 \
                      << " expected " << #a << " == " << #b << " (got " << _va   \
                      << " vs " << _vb << ")\n";                                  \
            ++g_failures;                                                         \
        }                                                                         \
    } while (false)

// Move-only element whose move constructor can be armed to throw.
// The hook only triggers on the move performed inside the queue: callers pass
// a prvalue, so C++17 guaranteed copy elision initialises push()'s parameter
// without a move, and the first move constructor invoked is the queue-internal
// one that constructs the element in storage.
struct ThrowingMoveOnly {
    static int live;
    static int moves;
    static int throws;
    static bool armed;

    explicit ThrowingMoveOnly(int v) : value(v) { ++live; }

    ThrowingMoveOnly(const ThrowingMoveOnly&) = delete;
    ThrowingMoveOnly& operator=(const ThrowingMoveOnly&) = delete;

    ThrowingMoveOnly(ThrowingMoveOnly&& other) : value(other.value) {
        ++moves;
        if (armed) {
            armed = false;
            ++throws;
            throw std::runtime_error("in-queue construction failure");
        }
        ++live;
    }

    ThrowingMoveOnly& operator=(ThrowingMoveOnly&& other) {
        if (this != &other) {
            value = other.value;
            ++moves;
        }
        return *this;
    }

    ~ThrowingMoveOnly() { --live; }

    int value;
};

int ThrowingMoveOnly::live = 0;
int ThrowingMoveOnly::moves = 0;
int ThrowingMoveOnly::throws = 0;
bool ThrowingMoveOnly::armed = false;

void reset_counters() {
    ThrowingMoveOnly::live = 0;
    ThrowingMoveOnly::moves = 0;
    ThrowingMoveOnly::throws = 0;
    ThrowingMoveOnly::armed = false;
}

struct Snap {
    std::size_t size;
    std::size_t capacity;
    std::size_t high_watermark;
    uint64_t pushed_count;
    uint64_t dropped_count;
    bool closed;
};

Snap take(const BoundedDropOldestQueue<ThrowingMoveOnly>& q) {
    const auto s = q.snapshot();
    return Snap{s.size, s.capacity, s.high_watermark, s.pushed_count,
                s.dropped_count, s.closed};
}

void check_snap(const Snap& s,
                std::size_t size,
                std::size_t capacity,
                std::size_t high_watermark,
                uint64_t pushed_count,
                uint64_t dropped_count,
                bool closed,
                int line) {
    if (s.size != size || s.capacity != capacity ||
        s.high_watermark != high_watermark || s.pushed_count != pushed_count ||
        s.dropped_count != dropped_count || s.closed != closed ||
        s.size > s.capacity) {
        std::cerr << "[FAIL] " << __FILE__ << ":" << line
                  << " expected snapshot {size=" << size
                  << ", capacity=" << capacity
                  << ", high_watermark=" << high_watermark
                  << ", pushed_count=" << pushed_count
                  << ", dropped_count=" << dropped_count
                  << ", closed=" << (closed ? "true" : "false") << "} but got {size="
                  << s.size << ", capacity=" << s.capacity
                  << ", high_watermark=" << s.high_watermark
                  << ", pushed_count=" << s.pushed_count
                  << ", dropped_count=" << s.dropped_count
                  << ", closed=" << (s.closed ? "true" : "false") << "}\n";
        ++g_failures;
    }
}

#define CHECK_SNAP(s, sz, cap, hwm, pushed, dropped, closed) \
    check_snap((s), (sz), (cap), (hwm), (pushed), (dropped), (closed), __LINE__)

std::vector<int> drain(BoundedDropOldestQueue<ThrowingMoveOnly>& q) {
    std::vector<int> values;
    ThrowingMoveOnly out(-1);
    while (q.try_pop(out)) {
        values.push_back(out.value);
    }
    return values;
}

void check_values(const std::vector<int>& got, const std::vector<int>& want,
                  int line) {
    if (got != want) {
        std::cerr << "[FAIL] " << __FILE__ << ":" << line
                  << " expected queue order [";
        for (std::size_t i = 0; i < want.size(); ++i) {
            std::cerr << (i ? "," : "") << want[i];
        }
        std::cerr << "] but got [";
        for (std::size_t i = 0; i < got.size(); ++i) {
            std::cerr << (i ? "," : "") << got[i];
        }
        std::cerr << "]\n";
        ++g_failures;
    }
}

#define CHECK_VALUES(got, want) check_values((got), (want), __LINE__)

// Returns true only when pushing a prvalue with the throw hook armed threw the
// exact original exception from inside the queue.
bool push_expect_throw(BoundedDropOldestQueue<ThrowingMoveOnly>& q,
                       int value,
                       bool* evicted,
                       int line) {
    const int throws_before = ThrowingMoveOnly::throws;
    ThrowingMoveOnly::armed = true;
    bool threw = false;
    bool wrong_exception = false;
    try {
        q.push(ThrowingMoveOnly(value), evicted);
    } catch (const std::runtime_error& e) {
        threw = true;
        if (std::string(e.what()) != "in-queue construction failure") {
            wrong_exception = true;
        }
    } catch (...) {
        wrong_exception = true;
    }
    ThrowingMoveOnly::armed = false;
    if (!threw || wrong_exception ||
        ThrowingMoveOnly::throws != throws_before + 1) {
        std::cerr << "[FAIL] " << __FILE__ << ":" << line
                  << " expected original std::runtime_error propagated from "
                     "in-queue construction\n";
        ++g_failures;
        return false;
    }
    return true;
}

void test_move_only_type_contract() {
    static_assert(!std::is_copy_constructible<ThrowingMoveOnly>::value,
                  "test element must be move-only");
    static_assert(std::is_move_constructible<ThrowingMoveOnly>::value,
                  "test element must be movable");
    static_assert(
        std::is_same<decltype(std::declval<BoundedDropOldestQueue<int>&>().push(
                         std::declval<int>(), static_cast<bool*>(nullptr))),
                     bool>::value,
        "push(T, bool*) must keep its signature");
    reset_counters();
    {
        BoundedDropOldestQueue<ThrowingMoveOnly> q(2);
        bool evicted = false;
        CHECK_TRUE(q.push(ThrowingMoveOnly(1), &evicted));
        CHECK_TRUE(!evicted);
        CHECK_TRUE(q.push(ThrowingMoveOnly(2), &evicted));
        CHECK_TRUE(!evicted);
        CHECK_TRUE(q.push(ThrowingMoveOnly(3), &evicted));
        CHECK_TRUE(evicted);
        CHECK_SNAP(take(q), 2, 2, 2, 3, 1, false);
        CHECK_VALUES(drain(q), (std::vector<int>{2, 3}));
    }
    CHECK_EQ(ThrowingMoveOnly::live, 0);
}

// Non-full queue: construction failure must leave everything untouched.
void test_non_full_push_throws_strong_guarantee() {
    reset_counters();
    {
        BoundedDropOldestQueue<ThrowingMoveOnly> q(4);
        bool evicted = false;
        CHECK_TRUE(q.push(ThrowingMoveOnly(10), &evicted));
        CHECK_TRUE(q.push(ThrowingMoveOnly(20), &evicted));
        CHECK_TRUE(!evicted);
        const Snap before = take(q);
        CHECK_SNAP(before, 2, 4, 2, 2, 0, false);
        const int live_before = ThrowingMoveOnly::live;

        evicted = true;
        if (push_expect_throw(q, 99, &evicted, __LINE__)) {
            CHECK_TRUE(!evicted);
            CHECK_EQ(ThrowingMoveOnly::live, live_before);
            const Snap after = take(q);
            CHECK_SNAP(after, 2, 4, 2, 2, 0, false);
            CHECK_TRUE(after.size == before.size);
            CHECK_TRUE(after.high_watermark == before.high_watermark);
            CHECK_TRUE(after.pushed_count == before.pushed_count);
            CHECK_TRUE(after.dropped_count == before.dropped_count);
            CHECK_TRUE(after.closed == before.closed);
        }

        // Repeated failures stay harmless.
        for (int i = 0; i < 3; ++i) {
            evicted = true;
            if (push_expect_throw(q, 100 + i, &evicted, __LINE__)) {
                CHECK_TRUE(!evicted);
                CHECK_SNAP(take(q), 2, 4, 2, 2, 0, false);
                CHECK_EQ(ThrowingMoveOnly::live, live_before);
            }
        }

        // Order preserved and normal operation recovers.
        CHECK_VALUES(drain(q), (std::vector<int>{10, 20}));
        CHECK_SNAP(take(q), 0, 4, 2, 2, 0, false);

        CHECK_TRUE(q.push(ThrowingMoveOnly(30), &evicted));
        CHECK_TRUE(!evicted);
        CHECK_SNAP(take(q), 1, 4, 2, 3, 0, false);
        CHECK_TRUE(q.push(ThrowingMoveOnly(40)));
        CHECK_TRUE(q.push(ThrowingMoveOnly(50)));
        CHECK_TRUE(q.push(ThrowingMoveOnly(60), &evicted));
        CHECK_TRUE(!evicted);
        CHECK_SNAP(take(q), 4, 4, 4, 6, 0, false);
        CHECK_TRUE(q.push(ThrowingMoveOnly(70), &evicted));
        CHECK_TRUE(evicted);
        CHECK_SNAP(take(q), 4, 4, 4, 7, 1, false);
        CHECK_VALUES(drain(q), (std::vector<int>{40, 50, 60, 70}));
    }
    CHECK_EQ(ThrowingMoveOnly::live, 0);
}

// Full queue: the old front must NOT be evicted when the new element fails to
// be constructed. The pre-fix implementation popped first and failed here.
void test_full_push_throws_keeps_front() {
    reset_counters();
    {
        BoundedDropOldestQueue<ThrowingMoveOnly> q(3);
        bool evicted = false;
        CHECK_TRUE(q.push(ThrowingMoveOnly(1)));
        CHECK_TRUE(q.push(ThrowingMoveOnly(2)));
        CHECK_TRUE(q.push(ThrowingMoveOnly(3)));
        CHECK_SNAP(take(q), 3, 3, 3, 3, 0, false);
        const int live_before = ThrowingMoveOnly::live;
        CHECK_EQ(live_before, 3);

        evicted = true;
        if (push_expect_throw(q, 4, &evicted, __LINE__)) {
            CHECK_TRUE(!evicted);
            CHECK_EQ(ThrowingMoveOnly::live, live_before);
            CHECK_SNAP(take(q), 3, 3, 3, 3, 0, false);
        }

        evicted = true;
        if (push_expect_throw(q, 5, &evicted, __LINE__)) {
            CHECK_TRUE(!evicted);
            CHECK_EQ(ThrowingMoveOnly::live, live_before);
            CHECK_SNAP(take(q), 3, 3, 3, 3, 0, false);
        }

        // Front element 1 must still be present and first.
        CHECK_VALUES(drain(q), (std::vector<int>{1, 2, 3}));
        CHECK_SNAP(take(q), 0, 3, 3, 3, 0, false);
    }
    CHECK_EQ(ThrowingMoveOnly::live, 0);
}

// Full queue that already has drops recorded: counters must not move on throw.
void test_full_after_drops_throws_preserves_counters() {
    reset_counters();
    {
        BoundedDropOldestQueue<ThrowingMoveOnly> q(3);
        bool evicted = false;
        for (int i = 1; i <= 5; ++i) {
            CHECK_TRUE(q.push(ThrowingMoveOnly(i), &evicted));
            CHECK_EQ(evicted, i > 3);
        }
        CHECK_SNAP(take(q), 3, 3, 3, 5, 2, false);
        const int live_before = ThrowingMoveOnly::live;

        evicted = true;
        if (push_expect_throw(q, 6, &evicted, __LINE__)) {
            CHECK_TRUE(!evicted);
            CHECK_EQ(ThrowingMoveOnly::live, live_before);
            CHECK_SNAP(take(q), 3, 3, 3, 5, 2, false);
        }

        // Successful push afterwards still drops exactly one and reports it.
        CHECK_TRUE(q.push(ThrowingMoveOnly(7), &evicted));
        CHECK_TRUE(evicted);
        CHECK_SNAP(take(q), 3, 3, 3, 6, 3, false);
        CHECK_VALUES(drain(q), (std::vector<int>{4, 5, 7}));
    }
    CHECK_EQ(ThrowingMoveOnly::live, 0);
}

// Capacity 1: the single existing element survives a failed replacement.
void test_capacity_one_throws_preserves_element() {
    reset_counters();
    {
        BoundedDropOldestQueue<ThrowingMoveOnly> one(1);
        bool evicted = false;
        CHECK_TRUE(one.push(ThrowingMoveOnly(7), &evicted));
        CHECK_TRUE(!evicted);
        const int live_before = ThrowingMoveOnly::live;
        CHECK_EQ(live_before, 1);

        evicted = true;
        if (push_expect_throw(one, 8, &evicted, __LINE__)) {
            CHECK_TRUE(!evicted);
            CHECK_EQ(ThrowingMoveOnly::live, live_before);
            CHECK_SNAP(take(one), 1, 1, 1, 1, 0, false);
        }
        CHECK_VALUES(drain(one), (std::vector<int>{7}));
        CHECK_SNAP(take(one), 0, 1, 1, 1, 0, false);
    }
    CHECK_EQ(ThrowingMoveOnly::live, 0);
}

// High watermark only grows on success; closed pushes never construct.
void test_high_watermark_and_closed() {
    reset_counters();
    {
        BoundedDropOldestQueue<ThrowingMoveOnly> q(3);
        bool evicted = false;
        CHECK_TRUE(q.push(ThrowingMoveOnly(1)));
        CHECK_SNAP(take(q), 1, 3, 1, 1, 0, false);

        evicted = true;
        if (push_expect_throw(q, 2, &evicted, __LINE__)) {
            CHECK_TRUE(!evicted);
            CHECK_SNAP(take(q), 1, 3, 1, 1, 0, false);
        }

        CHECK_TRUE(q.push(ThrowingMoveOnly(3)));
        CHECK_SNAP(take(q), 2, 3, 2, 2, 0, false);
        CHECK_TRUE(q.push(ThrowingMoveOnly(4)));
        CHECK_SNAP(take(q), 3, 3, 3, 3, 0, false);

        q.close();
        CHECK_SNAP(take(q), 3, 3, 3, 3, 0, true);
        const int throws_before = ThrowingMoveOnly::throws;
        evicted = true;
        // Closed push must report false without moving or touching counters.
        CHECK_TRUE(!q.push(ThrowingMoveOnly(5), &evicted));
        CHECK_TRUE(!evicted);
        CHECK_EQ(ThrowingMoveOnly::throws, throws_before);
        CHECK_SNAP(take(q), 3, 3, 3, 3, 0, true);

        CHECK_VALUES(drain(q), (std::vector<int>{1, 3, 4}));

        q.reset();
        CHECK_SNAP(take(q), 0, 3, 0, 0, 0, false);
        CHECK_TRUE(q.push(ThrowingMoveOnly(6), &evicted));
        CHECK_TRUE(!evicted);
        CHECK_SNAP(take(q), 1, 3, 1, 1, 0, false);
        CHECK_VALUES(drain(q), (std::vector<int>{6}));
    }
    CHECK_EQ(ThrowingMoveOnly::live, 0);
}

// Concurrency contract: every observed snapshot remains self-consistent and
// final counters account for exactly the successful pushes.
void test_concurrent_throws_and_snapshots() {
    reset_counters();
    constexpr std::size_t kCapacity = 8;
    constexpr int kProducers = 2;
    constexpr int kAttemptsPerProducer = 4000;
    constexpr int kThrowEvery = 5;

    using Queue = BoundedDropOldestQueue<ThrowingMoveOnly>;
    Queue q(kCapacity);
    std::atomic<bool> go{false};
    std::atomic<bool> done{false};
    std::atomic<int> invariant_failures{0};
    std::atomic<int> unexpected_throws{0};
    std::atomic<int> missing_throws{0};
    std::atomic<uint64_t> successful_pushes{0};
    std::atomic<int> finished_producers{0};
    std::atomic<bool> observer_ready{false};

    std::thread observer([&]() {
        while (!go.load(std::memory_order_acquire)) {
            std::this_thread::yield();
        }
        observer_ready.store(true, std::memory_order_release);
        uint64_t prev_pushed = 0;
        uint64_t prev_dropped = 0;
        std::size_t prev_hwm = 0;
        while (!done.load(std::memory_order_acquire)) {
            const Queue::Snapshot s = q.snapshot();
            const bool ok =
                s.capacity == kCapacity && s.size <= s.capacity &&
                s.high_watermark <= s.capacity &&
                s.size <= s.high_watermark &&
                s.dropped_count <= s.pushed_count &&
                s.high_watermark <= s.pushed_count &&
                s.size ==
                    static_cast<std::size_t>(s.pushed_count - s.dropped_count) &&
                s.pushed_count >= prev_pushed &&
                s.dropped_count >= prev_dropped &&
                s.high_watermark >= prev_hwm && !s.closed;
            if (!ok) {
                invariant_failures.fetch_add(1, std::memory_order_relaxed);
                return;
            }
            prev_pushed = s.pushed_count;
            prev_dropped = s.dropped_count;
            prev_hwm = s.high_watermark;
        }
    });

    std::thread producers[kProducers];
    for (int p = 0; p < kProducers; ++p) {
        producers[p] = std::thread([&, p]() {
            while (!go.load(std::memory_order_acquire)) {
                std::this_thread::yield();
            }
            bool evicted = false;
            for (int i = 0; i < kAttemptsPerProducer; ++i) {
                const bool should_throw = (i % kThrowEvery) == (p + 1) % kThrowEvery;
                const int value = p * kAttemptsPerProducer + i;
                // Only arm right before a push; the queue mutex serialises all
                // internal moves so the armed hook can only fire inside push.
                evicted = true;
                bool threw = false;
                bool ok = false;
                {
                    // Arm under a global handshake: since the hook is a static
                    // flag, guard arm+push through a simple spin lock.
                    static std::atomic_flag arm_lock = ATOMIC_FLAG_INIT;
                    while (arm_lock.test_and_set(std::memory_order_acquire)) {
                    }
                    ThrowingMoveOnly::armed = should_throw;
                    try {
                        ok = q.push(ThrowingMoveOnly(value), &evicted);
                    } catch (const std::runtime_error&) {
                        threw = true;
                    }
                    ThrowingMoveOnly::armed = false;
                    arm_lock.clear(std::memory_order_release);
                }
                if (should_throw) {
                    if (!threw) {
                        missing_throws.fetch_add(1, std::memory_order_relaxed);
                    }
                    if (evicted) {
                        unexpected_throws.fetch_add(1, std::memory_order_relaxed);
                    }
                } else {
                    if (threw || !ok) {
                        unexpected_throws.fetch_add(1, std::memory_order_relaxed);
                    }
                    if (ok) {
                        successful_pushes.fetch_add(1, std::memory_order_relaxed);
                    }
                }
                if ((i & 63) == 0) {
                    std::this_thread::yield();
                }
            }
            finished_producers.fetch_add(1, std::memory_order_release);
        });
    }

    go.store(true, std::memory_order_release);
    for (int p = 0; p < kProducers; ++p) {
        producers[p].join();
    }
    done.store(true, std::memory_order_release);
    observer.join();

    CHECK_EQ(invariant_failures.load(), 0);
    CHECK_EQ(unexpected_throws.load(), 0);
    CHECK_EQ(missing_throws.load(), 0);

    const uint64_t pushed = successful_pushes.load();
    const auto final_snap = q.snapshot();
    const Snap final_view{final_snap.size, final_snap.capacity,
                          final_snap.high_watermark, final_snap.pushed_count,
                          final_snap.dropped_count, final_snap.closed};
    CHECK_SNAP(final_view, kCapacity, kCapacity, kCapacity, pushed,
               pushed - kCapacity, false);
    const std::size_t popped = drain(q).size();
    CHECK_EQ(popped, kCapacity);
    CHECK_EQ(ThrowingMoveOnly::live, 0);
}

}  // namespace

int main() {
    test_move_only_type_contract();
    test_non_full_push_throws_strong_guarantee();
    test_full_push_throws_keeps_front();
    test_full_after_drops_throws_preserves_counters();
    test_capacity_one_throws_preserves_element();
    test_high_watermark_and_closed();
    test_concurrent_throws_and_snapshots();
    if (g_failures != 0) {
        std::cerr << g_failures << " check(s) failed\n";
        return 1;
    }
    return 0;
}