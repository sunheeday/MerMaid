// 깜빡이 테스트: 터치 판단(common/turn.hpp)과 P6 코어의 M11 TURN (common/comm.cpp on_turn)
#include <cstdio>
#include <string>
#include <vector>

#include "comm.hpp"
#include "turn.hpp"

using namespace mm;
using msg::TurnDir;

static int failures = 0;
#define CHECK(cond, ...)                                     \
    do {                                                     \
        if (!(cond)) {                                       \
            failures++;                                      \
            std::printf("FAIL %s:%d: ", __FILE__, __LINE__); \
            std::printf(__VA_ARGS__);                        \
            std::printf("\n");                               \
        }                                                    \
    } while (0)

// t부터 dur ms 동안 20 ms마다 같은 값
static TurnDir hold(turn::Toggle& tg, bool r, bool l, int64_t& t, int64_t dur) {
    TurnDir d = tg.dir();
    for (int64_t end = t + dur; t < end; t += 20) d = tg.feed(r, l, t);
    return d;
}

static void toggle() {
    turn::Toggle tg;
    int64_t t = 0;
    CHECK(hold(tg, false, false, t, 200) == TurnDir::Off, "starts off");
    CHECK(hold(tg, true, false, t, 200) == TurnDir::Right, "touch 1 -> right");
    CHECK(hold(tg, false, false, t, 200) == TurnDir::Right, "release keeps right (toggle, not hold)");
    turn::Toggle t1;
    int64_t s = 0;
    hold(t1, false, false, s, 100);
    CHECK(hold(t1, true, false, s, 1000) == TurnDir::Right && t1.touches() == 1, "a long touch counts once");
    turn::Toggle t2;
    int64_t u = 0;
    hold(t2, false, false, u, 100);
    hold(t2, true, false, u, 100);
    hold(t2, false, false, u, 100);
    CHECK(hold(t2, true, false, u, 100) == TurnDir::Off, "touch 1 again -> off");
    CHECK(hold(t2, false, true, u, 100) == TurnDir::Left, "touch 2 -> left");
    hold(t2, false, false, u, 100);
    CHECK(hold(t2, true, false, u, 100) == TurnDir::Right, "touch 1 while left -> right");
    CHECK(t2.touches() == 4, "4 touches counted (%llu)", static_cast<unsigned long long>(t2.touches()));

    // 흔들림: 20 ms짜리 튐은 무시 (30 ms 이상 이어져야 함)
    turn::Toggle t3;
    int64_t v = 0;
    hold(t3, false, false, v, 100);
    t3.feed(true, false, v);
    v += 20;
    t3.feed(false, false, v);
    v += 20;
    CHECK(hold(t3, false, false, v, 100) == TurnDir::Off && t3.touches() == 0, "20 ms glitch ignored");

    // 시작할 때 이미 닿아 있던 센서는 터치가 아니다
    turn::Toggle t4;
    int64_t w = 0;
    CHECK(hold(t4, true, false, w, 300) == TurnDir::Off, "touched at start is not a touch");
    hold(t4, false, false, w, 100);
    CHECK(hold(t4, true, false, w, 100) == TurnDir::Right, "release and touch -> right");

    turn::Toggle t5;
    CHECK(t5.tap(2) == TurnDir::Left && t5.tap(2) == TurnDir::Off && t5.tap(1) == TurnDir::Right && t5.tap(9) == TurnDir::Right,
          "tap (stdin)");
}

static std::vector<std::string> lines(const comm::Actions& a) {
    std::vector<std::string> v;
    for (const auto& x : a)
        if (const auto* u = std::get_if<comm::UartLine>(&x)) v.push_back(u->text);
    return v;
}
static std::string hello(const char* role, const char* dev) {
    return std::string("{\"t\":\"HELLO\",\"role\":\"") + role + "\",\"dev\":\"" + dev + "\",\"v\":1}";
}

static void p6() {
    comm::Comm c(nullptr, 0);
    c.on_uart_line("0|CONNECT", 0);
    c.on_uart_line("0|" + hello("app", "phone-a"), 1);
    c.on_uart_line("1|CONNECT", 0);
    auto a = lines(c.on_uart_line("1|" + hello("hud", "hud-01"), 2));
    CHECK(a.empty(), "no turn_sig yet: HUD HELLO sends no TURN (%zu)", a.size());

    msg::Turn m;
    m.dir = TurnDir::Right;
    a = lines(c.on_turn(m, 100));
    CHECK(a.size() == 1 && a[0] == "1|{\"t\":\"TURN\",\"dir\":\"R\"}", "change -> HUD only, not the phone");
    CHECK(lines(c.on_turn(m, 1100)).empty(), "same value every second is not resent");

    c.on_uart_line("2|CONNECT", 1200);
    a = lines(c.on_uart_line("2|" + hello("hud", "hud-01"), 1201));
    CHECK(a.size() == 1 && a[0] == "2|{\"t\":\"TURN\",\"dir\":\"R\"}", "new HUD gets R right away, only on its connection");

    m.dir = TurnDir::Left;
    a = lines(c.on_turn(m, 1300));
    CHECK(a.size() == 2 && a[0] == "1|{\"t\":\"TURN\",\"dir\":\"L\"}" && a[1] == "2|{\"t\":\"TURN\",\"dir\":\"L\"}",
          "both HUD connections get L");

    // turn_sig가 조용해짐 → 3초 뒤 꺼짐 (HB 줄과 함께 나온다)
    bool off = false;
    for (const auto& l : lines(c.on_tick(1300 + 2900))) off |= l.find("TURN") != std::string::npos;
    CHECK(!off && c.turn() == TurnDir::Left, "still L before 3 s");
    for (const auto& l : lines(c.on_tick(1300 + 3000))) off |= l == "1|{\"t\":\"TURN\",\"dir\":\"off\"}";
    CHECK(off && c.turn() == TurnDir::Off, "silent turn_sig -> off after 3 s");

    msg::Turn bad;
    bad.dir = static_cast<TurnDir>(7);
    CHECK(lines(c.on_turn(bad, 5000)).empty() && c.turn() == TurnDir::Off, "bad dir ignored");
}

int main() {
    toggle();
    p6();
    std::printf("%s\n", failures ? "test_turn: FAILED" : "test_turn: all passed");
    return failures ? 1 : 0;
}
