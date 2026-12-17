#include "edge_vision/ring_buffer.hpp"
#include "test_common.hpp"

namespace {

struct MoveError {
    int value;
};

struct Item {
    int value;
    bool fail;

    explicit Item(int v, bool fail_on_move = false) : value(v), fail(fail_on_move) {}
    Item(const Item&) = delete;
    Item& operator=(const Item&) = delete;
    Item(Item&& other) : value(other.value), fail(other.fail) {
        if (fail) {
            throw MoveError{value};
        }
    }
    Item& operator=(Item&&) = default;
};

using Queue = edge_vision::BoundedDropOldestQueue<Item>;

void check_failed_push(Queue& q) {
    const auto before = q.snapshot();
    bool evicted = true;
    bool threw = false;
    try {
        // C++17 constructs the by-value parameter directly. Only insertion moves it.
        q.push(Item(42, true), &evicted);
    } catch (const MoveError& error) {
        EV_ASSERT_EQ(error.value, 42);
        threw = true;
    }
    EV_ASSERT_TRUE(threw);
    const auto after = q.snapshot();
    EV_ASSERT_EQ(after.size, before.size);
    EV_ASSERT_EQ(after.capacity, before.capacity);
    EV_ASSERT_EQ(after.high_watermark, before.high_watermark);
    EV_ASSERT_EQ(after.pushed_count, before.pushed_count);
    EV_ASSERT_EQ(after.dropped_count, before.dropped_count);
    EV_ASSERT_EQ(after.closed, before.closed);
    EV_ASSERT_TRUE(!evicted);
}

}  // namespace

int main() {
    Queue q(2);
    check_failed_push(q);
    EV_ASSERT_TRUE(q.push(Item(1)));
    check_failed_push(q);
    EV_ASSERT_TRUE(q.push(Item(2)));
    check_failed_push(q);

    Item out(0);
    EV_ASSERT_TRUE(q.try_pop(out));
    EV_ASSERT_EQ(out.value, 1);
    EV_ASSERT_TRUE(q.push(Item(3)));
    bool evicted = false;
    EV_ASSERT_TRUE(q.push(Item(4), &evicted));
    EV_ASSERT_TRUE(evicted);
    check_failed_push(q);

    q.close();
    EV_ASSERT_TRUE(!q.push(Item(5, true), &evicted));
    EV_ASSERT_TRUE(!evicted);
    EV_ASSERT_TRUE(q.try_pop(out));
    EV_ASSERT_EQ(out.value, 3);
    EV_ASSERT_TRUE(q.try_pop(out));
    EV_ASSERT_EQ(out.value, 4);
    EV_ASSERT_TRUE(!q.try_pop(out));
    q.reset();
    EV_ASSERT_TRUE(q.push(Item(6)));
    return 0;
}
