#include "edge_vision/ring_buffer.hpp"
#include "test_common.hpp"

#include <cstddef>
#include <cstdint>
#include <exception>
#include <stdexcept>
#include <utility>

namespace {

using edge_vision::BoundedDropOldestQueue;

// Exception type carrying a payload so we can verify the original exception
// object (not a copy with a different payload) is propagated unchanged.
struct QueueThrow : std::runtime_error {
    int code;
    explicit QueueThrow(int c) : std::runtime_error("element move threw"), code(c) {}
};

// Move-only element whose move constructor throws exactly once when armed.
// The prvalue argument to push() is elided into the by-value parameter, so the
// move performed inside the queue is the first (and only) move in push().
struct ThrowingMove {
    static bool armed;
    static int moves;
    static int live;

    explicit ThrowingMove(int v) : value(v) { ++live; }
    ThrowingMove(const ThrowingMove&) = delete;
    ThrowingMove& operator=(const ThrowingMove&) = delete;
    ThrowingMove& operator=(ThrowingMove&& other) noexcept {
        value = other.value;
        return *this;
    }
    ThrowingMove(ThrowingMove&& other) : value(other.value) {
        if (armed) {
            armed = false;
            throw QueueThrow(7007);
        }
        ++moves;
        ++live;
    }
    ~ThrowingMove() { --live; }

    int value;
};

bool ThrowingMove::armed = false;
int ThrowingMove::moves = 0;
int ThrowingMove::live = 0;

void check_snapshot(const BoundedDropOldestQueue<ThrowingMove>::Snapshot& s,
                    std::size_t size,
                    std::size_t capacity,
                    std::size_t high_watermark,
                    uint64_t pushed_count,
                    uint64_t dropped_count,
                    bool closed) {
    EV_ASSERT_EQ(s.size, size);
    EV_ASSERT_EQ(s.capacity, capacity);
    EV_ASSERT_EQ(s.high_watermark, high_watermark);
    EV_ASSERT_EQ(s.pushed_count, pushed_count);
    EV_ASSERT_EQ(s.dropped_count, dropped_count);
    EV_ASSERT_EQ(s.closed, closed);
}

// Pops everything and verifies the exact FIFO sequence and element count.
void expect_contents(BoundedDropOldestQueue<ThrowingMove>& q,
                     int* expected,
                     std::size_t count) {
    ThrowingMove out(0);
    for (std::size_t i = 0; i < count; ++i) {
        EV_ASSERT_TRUE(q.try_pop(out));
        EV_ASSERT_EQ(out.value, expected[i]);
    }
    EV_ASSERT_TRUE(!q.try_pop(out));
}

void test_full_queue_exception_preserves_state() {
    ThrowingMove::armed = false;
    ThrowingMove::moves = 0;
    ThrowingMove::live = 0;
    {
        BoundedDropOldestQueue<ThrowingMove> q(3);
        bool evicted = false;
        EV_ASSERT_TRUE(q.push(ThrowingMove(10), &evicted));
        EV_ASSERT_TRUE(!evicted);
        EV_ASSERT_TRUE(q.push(ThrowingMove(20), &evicted));
        EV_ASSERT_TRUE(!evicted);
        EV_ASSERT_TRUE(q.push(ThrowingMove(30), &evicted));
        EV_ASSERT_TRUE(!evicted);
        check_snapshot(q.snapshot(), 3, 3, 3, 3, 0, false);

        // Push into a full queue where the element move inside the queue throws.
        evicted = true;
        bool caught = false;
        try {
            ThrowingMove::armed = true;
            EV_ASSERT_TRUE(q.push(ThrowingMove(40), &evicted));
        } catch (const QueueThrow& e) {
            caught = true;
            EV_ASSERT_EQ(e.code, 7007);
        }
        ThrowingMove::armed = false;

        EV_ASSERT_TRUE(caught);
        // The failed push must not report an eviction and must not touch the
        // queue contents, order, or any snapshot counter.
        EV_ASSERT_TRUE(!evicted);
        check_snapshot(q.snapshot(), 3, 3, 3, 3, 0, false);

        // Queue remains fully usable: the next successful push evicts the
        // original oldest element (10) and commits stats once.
        evicted = false;
        EV_ASSERT_TRUE(q.push(ThrowingMove(50), &evicted));
        EV_ASSERT_TRUE(evicted);
        check_snapshot(q.snapshot(), 3, 3, 3, 4, 1, false);

        int expected[] = {20, 30, 50};
        expect_contents(q, expected, 3);
        check_snapshot(q.snapshot(), 0, 3, 3, 4, 1, false);
    }
    EV_ASSERT_EQ(ThrowingMove::live, 0);
}

void test_failed_push_then_verify_original_order() {
    ThrowingMove::armed = false;
    ThrowingMove::moves = 0;
    ThrowingMove::live = 0;
    {
        BoundedDropOldestQueue<ThrowingMove> q(2);
        EV_ASSERT_TRUE(q.push(ThrowingMove(1)));
        EV_ASSERT_TRUE(q.push(ThrowingMove(2)));
        check_snapshot(q.snapshot(), 2, 2, 2, 2, 0, false);

        for (int attempt = 0; attempt < 3; ++attempt) {
            bool evicted = true;
            bool caught = false;
            try {
                ThrowingMove::armed = true;
                EV_ASSERT_TRUE(q.push(ThrowingMove(100 + attempt), &evicted));
            } catch (const QueueThrow&) {
                caught = true;
            }
            ThrowingMove::armed = false;
            EV_ASSERT_TRUE(caught);
            EV_ASSERT_TRUE(!evicted);
            check_snapshot(q.snapshot(), 2, 2, 2, 2, 0, false);
        }
        int expected[] = {1, 2};
        expect_contents(q, expected, 2);
        check_snapshot(q.snapshot(), 0, 2, 2, 2, 0, false);
    }
    EV_ASSERT_EQ(ThrowingMove::live, 0);
}

void test_capacity_one_exception_preserves_state() {
    ThrowingMove::armed = false;
    ThrowingMove::moves = 0;
    ThrowingMove::live = 0;
    {
        BoundedDropOldestQueue<ThrowingMove> q(1);
        EV_ASSERT_TRUE(q.push(ThrowingMove(5)));
        check_snapshot(q.snapshot(), 1, 1, 1, 1, 0, false);

        bool evicted = true;
        bool caught = false;
        try {
            ThrowingMove::armed = true;
            EV_ASSERT_TRUE(q.push(ThrowingMove(6), &evicted));
        } catch (const QueueThrow& e) {
            caught = true;
            EV_ASSERT_EQ(e.code, 7007);
        }
        ThrowingMove::armed = false;

        EV_ASSERT_TRUE(caught);
        EV_ASSERT_TRUE(!evicted);
        check_snapshot(q.snapshot(), 1, 1, 1, 1, 0, false);

        evicted = false;
        EV_ASSERT_TRUE(q.push(ThrowingMove(7), &evicted));
        EV_ASSERT_TRUE(evicted);
        check_snapshot(q.snapshot(), 1, 1, 1, 2, 1, false);
        int expected[] = {7};
        expect_contents(q, expected, 1);
    }
    EV_ASSERT_EQ(ThrowingMove::live, 0);
}

void test_non_full_and_empty_queue_exception_preserves_state() {
    ThrowingMove::armed = false;
    ThrowingMove::moves = 0;
    ThrowingMove::live = 0;
    {
        BoundedDropOldestQueue<ThrowingMove> q(4);

        // Empty queue: throwing move must leave stats all zero.
        bool evicted = true;
        bool caught = false;
        try {
            ThrowingMove::armed = true;
            EV_ASSERT_TRUE(q.push(ThrowingMove(1), &evicted));
        } catch (const QueueThrow&) {
            caught = true;
        }
        ThrowingMove::armed = false;
        EV_ASSERT_TRUE(caught);
        EV_ASSERT_TRUE(!evicted);
        check_snapshot(q.snapshot(), 0, 4, 0, 0, 0, false);

        EV_ASSERT_TRUE(q.push(ThrowingMove(2)));
        EV_ASSERT_TRUE(q.push(ThrowingMove(3)));
        check_snapshot(q.snapshot(), 2, 4, 2, 2, 0, false);

        // Not full: throwing move must leave size, contents, and counters.
        evicted = true;
        caught = false;
        try {
            ThrowingMove::armed = true;
            EV_ASSERT_TRUE(q.push(ThrowingMove(4), &evicted));
        } catch (const QueueThrow&) {
            caught = true;
        }
        ThrowingMove::armed = false;
        EV_ASSERT_TRUE(caught);
        EV_ASSERT_TRUE(!evicted);
        check_snapshot(q.snapshot(), 2, 4, 2, 2, 0, false);

        int expected[] = {2, 3};
        expect_contents(q, expected, 2);
    }
    EV_ASSERT_EQ(ThrowingMove::live, 0);
}

void test_closed_full_queue_push_never_moves_or_throws() {
    ThrowingMove::armed = false;
    ThrowingMove::moves = 0;
    ThrowingMove::live = 0;
    {
        BoundedDropOldestQueue<ThrowingMove> q(2);
        EV_ASSERT_TRUE(q.push(ThrowingMove(1)));
        EV_ASSERT_TRUE(q.push(ThrowingMove(2)));
        q.close();
        check_snapshot(q.snapshot(), 2, 2, 2, 2, 0, true);

        const int moves_before = ThrowingMove::moves;
        bool evicted = true;
        bool caught = false;
        try {
            ThrowingMove::armed = true;  // would throw if the element were moved
            EV_ASSERT_TRUE(!q.push(ThrowingMove(3), &evicted));
        } catch (...) {
            caught = true;
        }
        ThrowingMove::armed = false;
        EV_ASSERT_TRUE(!caught);
        EV_ASSERT_TRUE(!evicted);
        EV_ASSERT_EQ(ThrowingMove::moves, moves_before);
        check_snapshot(q.snapshot(), 2, 2, 2, 2, 0, true);

        int expected[] = {1, 2};
        expect_contents(q, expected, 2);
        check_snapshot(q.snapshot(), 0, 2, 2, 2, 0, true);

        q.reset();
        check_snapshot(q.snapshot(), 0, 2, 0, 0, 0, false);
        EV_ASSERT_TRUE(q.push(ThrowingMove(9)));
        check_snapshot(q.snapshot(), 1, 2, 1, 1, 0, false);
        int expected2[] = {9};
        expect_contents(q, expected2, 1);
    }
    EV_ASSERT_EQ(ThrowingMove::live, 0);
}

}  // namespace

int main() {
    test_full_queue_exception_preserves_state();
    test_failed_push_then_verify_original_order();
    test_capacity_one_exception_preserves_state();
    test_non_full_and_empty_queue_exception_preserves_state();
    test_closed_full_queue_push_never_moves_or_throws();
    return 0;
}