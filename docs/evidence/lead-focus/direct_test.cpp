#include "edge_vision/ring_buffer.hpp"
#include "test_common.hpp"

namespace {

struct MoveError {
    int value;
};

struct Item {
    int value;

    explicit Item(int v) : value(v) {}
    Item(const Item&) = delete;
    Item& operator=(const Item&) = delete;
    Item(Item&& other) : value(other.value) {
        if (value < 0) {
            throw MoveError{value};
        }
    }
    Item& operator=(Item&&) noexcept = default;
};

using Queue = edge_vision::BoundedDropOldestQueue<Item>;

void check_failed_push(Queue& q) {
    const auto before = q.snapshot();
    bool evicted = true;
    try {
        // C++17 constructs the parameter directly. Only insertion moves it.
        q.push(Item(-42), &evicted);
        EV_ASSERT_TRUE(false);
    } catch (const MoveError& error) {
        EV_ASSERT_EQ(error.value, -42);
    }
    const auto after = q.snapshot();
    EV_ASSERT_EQ(after.size, before.size);
    EV_ASSERT_EQ(after.capacity, before.capacity);
    EV_ASSERT_EQ(after.high_watermark, before.high_watermark);
    EV_ASSERT_EQ(after.pushed_count, before.pushed_count);
    EV_ASSERT_EQ(after.dropped_count, before.dropped_count);
    EV_ASSERT_EQ(after.closed, before.closed);
    EV_ASSERT_TRUE(!evicted);
}

void test_preserves_fifo() {
    Queue q(2);
    EV_ASSERT_TRUE(q.push(Item(1)));
    check_failed_push(q);
    EV_ASSERT_TRUE(q.push(Item(2)));
    EV_ASSERT_TRUE(q.push(Item(3)));
    check_failed_push(q);

    Item out(0);
    EV_ASSERT_TRUE(q.try_pop(out));
    EV_ASSERT_EQ(out.value, 2);
    EV_ASSERT_TRUE(q.try_pop(out));
    EV_ASSERT_EQ(out.value, 3);
    EV_ASSERT_TRUE(!q.try_pop(out));
}

void test_retry_and_close() {
    Queue q(1);
    EV_ASSERT_TRUE(q.push(Item(7)));
    check_failed_push(q);
    bool evicted = false;
    EV_ASSERT_TRUE(q.push(Item(8), &evicted));
    EV_ASSERT_TRUE(evicted);
    const auto s = q.snapshot();
    EV_ASSERT_EQ(s.high_watermark, 1u);
    EV_ASSERT_EQ(s.pushed_count, 2u);
    EV_ASSERT_EQ(s.dropped_count, 1u);

    q.close();
    EV_ASSERT_TRUE(!q.push(Item(-42), &evicted));
    EV_ASSERT_TRUE(!evicted);
    Item out(0);
    EV_ASSERT_TRUE(q.try_pop(out));
    EV_ASSERT_EQ(out.value, 8);
    q.reset();
    check_failed_push(q);
    EV_ASSERT_TRUE(q.push(Item(9)));
    EV_ASSERT_TRUE(q.try_pop(out));
    EV_ASSERT_EQ(out.value, 9);
}

}  // namespace

int main() {
    test_preserves_fifo();
    test_retry_and_close();
    return 0;
}
