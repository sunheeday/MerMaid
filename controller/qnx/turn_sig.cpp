// turn_sig: 깜빡이 터치 센서 2개(TTP223B)를 읽어 P6에 TURN을 보낸다 → P6이 HUD 연결에 M11 TURN 한 줄.
//   turn_sig [--right-gpio 17] [--left-gpio 27] [--power-gpio 22] [--active-low] [--no-setup] [--period-ms 20] [--prio P]
//   turn_sig --stdin          센서 없이: 표준 입력 한 줄 "1" = 센서1 터치, "2" = 센서2 터치 (맥 시험, 중계 서버)
//
// 센서1 = 우회전, 센서2 = 좌회전. 터치할 때마다 그쪽 깜빡이를 켜고 끈다 (판단은 common/turn.hpp).
// 배선 (Pi 4, 실제 핀 번호): 센서1 SIG → 핀 11 (GPIO17), VCC → 핀 17 (3.3 V), GND → 핀 14
//                           센서2 SIG → 핀 13 (GPIO27), VCC → 핀 15 (GPIO22, 출력 HIGH = 3.3 V), GND → 핀 20
//   3.3 V 핀은 1번(IMU)과 17번뿐이라 센서2 전원은 GPIO22를 출력 HIGH로 켜서 쓴다 (센서는 수 mA라 충분).
//   GPIO22는 부팅 직후 입력이라, 그동안 센서2는 꺼져 있다. --power-gpio -1이면 전원 핀을 건드리지 않음.
//   VCC를 5 V(핀 2·4)에 잇지 않는다 (출력도 5 V가 되어 GPIO가 상한다).
// GPIO 설정 (QNX): 시작할 때 `gpio-bcm2711 set 22 op dh` (센서2 전원)와 `gpio-bcm2711 set 17,27 ip pd`
//   (입력 + 풀다운)을 하고 0.5초 기다린다 (센서가 전원을 받고 기준을 잡는 시간). --no-setup이면 건너뜀 (start.sh가 미리 함).
//   BCM2711 GPIO 레지스터(0xFE200000)의 GPLEV0를 읽기 전용으로 매핑해 읽는다. root로 실행 (start.sh처럼 su 뒤).
// 보내기: 바뀔 때 바로, 그 밖에는 1초마다 같은 값 (P6은 3초 동안 아무것도 안 오면 꺼짐으로 본다).
//   P6의 받기 스레드에 보낸다 (P2의 MOTION과 같은 길, RF_MESSAGES.md §2-2). P6이 없으면 세기만 하고 계속 읽는다.
// stdout: 바뀔 때마다 "TURN <L|R|off> ..." 한 줄, 60초마다 stat 한 줄.
#include <poll.h>
#include <unistd.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

#include "ipc.hpp"
#include "rf_messages.hpp"
#include "turn.hpp"

#ifdef __QNX__
#include <sys/mman.h>
#endif

using namespace mm;

namespace {

int64_t now_ms() { return static_cast<int64_t>(ipc::now_ns() / 1000000ULL); }

// BCM2711 (Pi 4, low peripheral 모드) GPIO. UART3 드라이버 주소 0xfe201600과 같은 블록
#ifdef __QNX__
constexpr uint64_t kGpioBase = 0xFE200000ULL;
#endif
constexpr size_t kGplev0 = 0x34 / 4;  // GPIO 0~31 입력 값

class Gpio {
public:
    bool open() {
#ifdef __QNX__
        void* p = mmap_device_memory(nullptr, 0x100, PROT_READ | PROT_NOCACHE, 0, kGpioBase);
        if (p == MAP_FAILED) {
            std::fprintf(stderr, "turn_sig: GPIO 매핑 실패: %s (root로 실행했나?)\n", std::strerror(errno));
            return false;
        }
        regs_ = static_cast<volatile uint32_t*>(p);
        return true;
#else
        std::fprintf(stderr, "turn_sig: 이 빌드는 GPIO를 못 읽음 (QNX 전용). --stdin으로 시험\n");
        return false;
#endif
    }
    bool level(int pin) const { return regs_ && (regs_[kGplev0] >> pin) & 1u; }

private:
    volatile uint32_t* regs_ = nullptr;
};

// 표준 입력에서 온 줄을 모아 "1"/"2"를 돌려준다 (없으면 0). 끝(EOF)이면 eof = true
int read_tap(std::string& buf, bool& eof) {
    char c[64];
    const ssize_t n = read(0, c, sizeof c);
    if (n <= 0) {
        eof = true;
        return 0;
    }
    buf.append(c, static_cast<size_t>(n));
    int tap = 0;
    size_t i;
    while ((i = buf.find('\n')) != std::string::npos) {
        std::string line = buf.substr(0, i);
        buf.erase(0, i + 1);
        while (!line.empty() && (line.back() == '\r' || line.back() == ' ')) line.pop_back();
        if (line == "1" || line == "2") tap = line[0] - '0';  // 같은 묶음에 여러 개면 마지막만 (한 번에 하나씩 보내 주세요)
    }
    return tap;
}

}  // namespace

int main(int argc, char** argv) {
    int right_pin = 17, left_pin = 27, power_pin = 22, period_ms = 20, prio = 10;
    bool active_low = false, setup = true, use_stdin = false;
    for (int i = 1; i < argc; i++) {
        const std::string a = argv[i];
        const bool more = i + 1 < argc;
        if (a == "--right-gpio" && more) right_pin = std::atoi(argv[++i]);
        else if (a == "--left-gpio" && more) left_pin = std::atoi(argv[++i]);
        else if (a == "--power-gpio" && more) power_pin = std::atoi(argv[++i]);
        else if (a == "--period-ms" && more) period_ms = std::atoi(argv[++i]);
        else if (a == "--prio" && more) prio = std::atoi(argv[++i]);
        else if (a == "--active-low") active_low = true;
        else if (a == "--no-setup") setup = false;
        else if (a == "--stdin") use_stdin = true;
        else {
            std::fprintf(stderr,
                         "usage: turn_sig [--right-gpio 17] [--left-gpio 27] [--power-gpio 22|-1] [--active-low] [--no-setup] "
                         "[--period-ms 20] [--prio P] | --stdin\n");
            return 2;
        }
    }
    const bool bad_power = power_pin != -1 && (power_pin < 0 || power_pin > 27 || power_pin == right_pin || power_pin == left_pin);
    if (right_pin < 0 || right_pin > 27 || left_pin < 0 || left_pin > 27 || right_pin == left_pin || bad_power || period_ms < 5 ||
        period_ms > 200) {
        std::fprintf(stderr, "turn_sig: 핀은 GPIO 0~27 중 서로 다른 것 (전원 핀은 -1 가능), --period-ms는 5~200\n");
        return 2;
    }
    setvbuf(stdout, nullptr, _IOLBF, 0);
    ipc::set_priority(prio, "turn_sig");

    Gpio gpio;
    if (!use_stdin) {
        if (setup) {
            if (power_pin >= 0) {
                const std::string pw = "gpio-bcm2711 set " + std::to_string(power_pin) + " op dh";
                if (std::system(pw.c_str()) != 0) std::fprintf(stderr, "turn_sig: '%s' 실패 (센서2 전원 없음)\n", pw.c_str());
            }
            const std::string cmd = "gpio-bcm2711 set " + std::to_string(right_pin) + "," + std::to_string(left_pin) + " ip " +
                                    (active_low ? "pu" : "pd");
            if (std::system(cmd.c_str()) != 0) std::fprintf(stderr, "turn_sig: '%s' 실패 (핀 설정 없이 계속)\n", cmd.c_str());
            usleep(500 * 1000);  // 센서가 전원을 받고 기준을 잡는 동안 (이때 닿아 있어도 터치로 세지 않음)
        }
        if (!gpio.open()) return 1;
    }

    ipc::Client p6(msg::kNameP6, 20 * 1000000ULL);  // P6 받기 스레드는 바로 회신한다. 20 ms면 넉넉
    turn::Toggle tg;
    msg::Turn m;
    uint64_t sent = 0, fail = 0;
    int64_t next_send = 0, next_stat = now_ms() + 60000;
    std::string buf;
    bool eof = false;
    std::printf("turn_sig up: %s, right GPIO%d, left GPIO%d, power GPIO%d%s\n", use_stdin ? "stdin" : "gpio", right_pin,
                left_pin, power_pin, active_low ? ", active low" : "");

    for (;;) {
        const int64_t now = now_ms();
        msg::TurnDir dir;
        int tap = 0;
        if (use_stdin) {
            pollfd pfd{0, POLLIN, 0};
            if (!eof && poll(&pfd, 1, period_ms) > 0) tap = read_tap(buf, eof);
            else if (eof) usleep(static_cast<useconds_t>(period_ms) * 1000);
            dir = tap ? tg.tap(tap) : tg.dir();
        } else {
            const bool r = gpio.level(right_pin) != active_low, l = gpio.level(left_pin) != active_low;
            dir = tg.feed(r, l, now);
            usleep(static_cast<useconds_t>(period_ms) * 1000);
        }
        const bool changed = dir != m.dir;
        if (changed) {
            m.dir = dir;
            std::printf("TURN %s (touches %llu)\n", turn::name(dir), static_cast<unsigned long long>(tg.touches()));
        }
        if (changed || now >= next_send) {
            next_send = now + 1000;
            if (p6.send(&m, sizeof m)) sent++;
            else fail++;
        }
        if (now >= next_stat) {
            next_stat = now + 60000;
            std::printf("stat: dir %s, touches %llu, sent %llu, fail %llu\n", turn::name(m.dir),
                        static_cast<unsigned long long>(tg.touches()), static_cast<unsigned long long>(sent),
                        static_cast<unsigned long long>(fail));
        }
    }
}
