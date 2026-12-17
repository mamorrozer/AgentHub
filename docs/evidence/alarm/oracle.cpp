#include "edge_vision/stream_health.hpp"

#include <array>
#include <cstdint>
#include <cstdlib>
#include <iostream>
#include <type_traits>
#include <utility>

using edge_vision::WindowAlarm;
using edge_vision::PipelineMetrics;
using edge_vision::PipelineState;

static_assert(std::is_default_constructible_v<WindowAlarm>);
static_assert(noexcept(std::declval<WindowAlarm&>().reset()));
static_assert(noexcept(std::declval<WindowAlarm&>().update(
    std::declval<const PipelineMetrics&>(), std::declval<const PipelineMetrics&>())));
static_assert(noexcept(std::declval<const WindowAlarm&>().active()));

namespace {
enum Symbol {Ok, Drop, Blind, Retry, Fatal, Idle, Reset, Clear, Count};
struct Input { PipelineMetrics a{}, b{}; };
std::array<Input,Count> inputs;
std::array<int,6> trace;

bool bad(int s) { return s==Drop || s==Blind || s==Retry; }

// Derive the last decisive suffix, without maintaining the implementation's counters.
bool expected(int i) {
    for (;i>=0;--i) {
        if (trace[i]==Fatal) return true;
        if (trace[i]==Reset || trace[i]==Clear) return false;
        if (i>0 && trace[i]==Ok && trace[i-1]==Ok) return false;
        if (i>1 && bad(trace[i]) && bad(trace[i-1]) && bad(trace[i-2])) return true;
    }
    return false;
}

void require(bool ok, unsigned id, int pos) {
    if (!ok) {
        std::cerr << "mismatch trace " << id << " position " << pos << '\n';
        std::exit(1);
    }
}
}

int main() {
    for (auto& x:inputs) {
        x.b.state=PipelineState::Running;
        x.b.frames_captured=20;
        x.b.frames_inferred=19;
    }
    inputs[Drop].b.frames_dropped=1;
    inputs[Blind].b.frames_inferred=0;
    inputs[Retry].b.state=PipelineState::Reconnecting;
    inputs[Retry].a.frames_captured=23;
    inputs[Fatal].b.permanent_failure=true;
    inputs[Fatal].b.state=PipelineState::Reconnecting;
    inputs[Fatal].a.frames_dropped=7;
    inputs[Idle].b.frames_captured=0;
    inputs[Idle].b.frames_inferred=0;
    inputs[Reset].a.reconnect_count=42;
    constexpr unsigned n=Count*Count*Count*Count*Count*Count;
    WindowAlarm independent;
    for (unsigned id=0;id<n;++id) {
        WindowAlarm alarm;
        require(!alarm.active(),id,-1);
        unsigned v=id;
        for (int i=0;i<6;++i) {
            int s=v%Count;
            v/=Count;
            trace[i]=s;
            if (s==Clear) alarm.reset();
            else require(alarm.update(inputs[s].a,inputs[s].b)==expected(i),id,i);
            require(alarm.active()==expected(i) && !independent.active(),id,i);
        }
    }
    std::cout << n << " sequences PASS\n";
}
