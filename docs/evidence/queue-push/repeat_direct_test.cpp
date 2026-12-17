#include "edge_vision/ring_buffer.hpp"
#include "test_common.hpp"

namespace {

struct MoveFailure {
    int value;
};

struct Item {
    explicit Item(int v, bool fail = false) : value(v), fail_on_move(fail) {}
    Item(const Item&) = delete;
    Item& operator=(const Item&) = delete;
    Item(Item&& other) : Item(other.value, other.fail_on_move) {
        if (fail_on_move) {
            throw MoveFailure{value};
        }
    }
    Item& operator=(Item&&) noexcept = default;

    int value;
    bool fail_on_move;
};

using Queue = edge_vision::BoundedDropOldestQueue<Item>;

void check_failed_push(Queue& q) {
    const auto before = q.snapshot();
    bool evicted = true;
    bool caught = false;
    try {
        // C++17 constructs the by-value argument directly. Only insertion moves it.
        q.push(Item(99, true), &evicted);
    } catch (const MoveFailure& failure) {
        EV_ASSERT_EQ(failure.value, 99);
        caught = true;
    }
    EV_ASSERT_TRUE(caught);
    const auto after = q.snapshot();
    EV_ASSERT_EQ(after.size, before.size);
    EV_ASSERT_EQ(after.capacity, before.capacity);
    EV_ASSERT_EQ(after.high_watermark, before.high_watermark);
    EV_ASSERT_EQ(after.pushed_count, before.pushed_count);
    EV_ASSERT_EQ(after.dropped_count, before.dropped_count);
    EV_ASSERT_EQ(after.closed, before.closed);
    EV_ASSERT_TRUE(!evicted);
}

void test_preserves_fifo_and_prior_drops() {
    Queue q(2);
    EV_ASSERT_TRUE(q.push(Item(1)));
    EV_ASSERT_TRUE(q.push(Item(2)));
    EV_ASSERT_TRUE(q.push(Item(3)));
    check_failed_push(q);

    Item out(0);
    EV_ASSERT_TRUE(q.try_pop(out));
    EV_ASSERT_EQ(out.value, 2);
    check_failed_push(q);
    EV_ASSERT_TRUE(q.try_pop(out));
    EV_ASSERT_EQ(out.value, 3);
    EV_ASSERT_TRUE(!q.try_pop(out));
}

void test_retry_and_lifecycle() {
    Queue q(1);
    check_failed_push(q);
    EV_ASSERT_TRUE(q.push(Item(1)));
    check_failed_push(q);

    bool evicted = false;
    EV_ASSERT_TRUE(q.push(Item(2), &evicted));
    EV_ASSERT_TRUE(evicted);
    EV_ASSERT_EQ(q.pushed_count(), 2u);
    EV_ASSERT_EQ(q.dropped_count(), 1u);
    EV_ASSERT_EQ(q.high_watermark(), 1u);

    q.close();
    EV_ASSERT_TRUE(!q.push(Item(99, true), &evicted));
    EV_ASSERT_TRUE(!evicted);
    Item out(0);
    EV_ASSERT_TRUE(q.try_pop(out));
    EV_ASSERT_EQ(out.value, 2);
    q.reset();
    EV_ASSERT_TRUE(q.push(Item(3)));
    EV_ASSERT_EQ(q.pushed_count(), 1u);
    EV_ASSERT_EQ(q.dropped_count(), 0u);
}

}  // namespace

int main() {
    test_preserves_fifo_and_prior_drops();
    test_retry_and_lifecycle();
    return 0;
}
