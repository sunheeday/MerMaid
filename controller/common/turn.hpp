// 깜빡이 터치 센서 판단 (turn_sig가 씀). 표준 C++17만 → Mac에서 테스트 (tests/test_turn.cpp).
// 센서 2개 (TTP223B, 손을 대고 있는 동안 HIGH): 1 = 우회전, 2 = 좌회전.
//   터치(떼었다 → 닿음)할 때마다 그쪽 깜빡이를 켜고 끈다. 반대쪽이 켜져 있을 때 터치하면 그쪽으로 바뀐다.
//   흔들림: 같은 값이 kTurnDebounceMs 동안 이어져야 바뀐 것으로 본다.
//   시작할 때 이미 닿아 있던 센서는 터치로 세지 않는다 (떼었다가 다시 닿아야 함).
#pragma once
#include <cstdint>

#include "rf_messages.hpp"

namespace mm::turn {

constexpr int64_t kTurnDebounceMs = 30;

class Toggle {
public:
    // 읽을 때마다 부른다 (예: 20 ms마다). 돌려주는 값 = 지금 깜빡이 방향
    msg::TurnDir feed(bool right, bool left, int64_t now_ms) {
        if (step(r_, right, now_ms)) dir_ = dir_ == msg::TurnDir::Right ? msg::TurnDir::Off : msg::TurnDir::Right;
        if (step(l_, left, now_ms)) dir_ = dir_ == msg::TurnDir::Left ? msg::TurnDir::Off : msg::TurnDir::Left;
        return dir_;
    }
    // 손으로 한 번 터치한 것과 같음 (맥 시험의 --stdin: 1 = 센서1, 2 = 센서2)
    msg::TurnDir tap(int sensor) {
        if (sensor == 1 || sensor == 2) touches_++;
        if (sensor == 1) dir_ = dir_ == msg::TurnDir::Right ? msg::TurnDir::Off : msg::TurnDir::Right;
        if (sensor == 2) dir_ = dir_ == msg::TurnDir::Left ? msg::TurnDir::Off : msg::TurnDir::Left;
        return dir_;
    }
    msg::TurnDir dir() const { return dir_; }
    uint64_t touches() const { return touches_; }

private:
    struct Input {
        bool started = false;
        bool stable = false;    // 흔들림을 걸러 낸 값
        bool pending = false;   // 바뀌는 중인 값
        int64_t since = 0;      // pending이 시작된 시각
    };
    // 떼었다 → 닿음이 확정되면 true
    bool step(Input& in, bool raw, int64_t now) {
        if (!in.started) {
            in.started = true;
            in.stable = in.pending = raw;
            return false;
        }
        if (raw == in.stable) {
            in.pending = raw;
            return false;
        }
        if (raw != in.pending) {
            in.pending = raw;
            in.since = now;
        }
        if (now - in.since < kTurnDebounceMs) return false;
        in.stable = raw;
        if (raw) touches_++;
        return raw;
    }
    Input r_, l_;
    msg::TurnDir dir_ = msg::TurnDir::Off;
    uint64_t touches_ = 0;
};

inline const char* name(msg::TurnDir d) {
    return d == msg::TurnDir::Left ? "L" : d == msg::TurnDir::Right ? "R" : "off";
}

}  // namespace mm::turn
