// P5(기기 관리)·P6(통신) 메시지 (QNX MsgSend / MsgReceive). messages.hpp(0x8001~0x8006)에 이어지는 번호.
// 모두 고정 크기 POD. 받는 쪽은 받자마자 복사하고 바로 회신한 뒤 처리한다 (messages.hpp와 같은 규칙).
// 문서: docs/controller/RF_MESSAGES.md. 기기 메시지(JSON)는 protocol/PROTOCOL.md §3.
//
// 보내는 방향 (교착 방지: MsgSend는 회신까지 멈추므로 서로에게 보내는 짝이 없게 한다)
//   P4 → P5 → P6(받기 스레드)     명령이 내려가는 방향
//   P2 → P6(받기 스레드)          MOT 10 Hz
//   turn_sig → P6(받기 스레드)    깜빡이 방향 TURN (바뀔 때 + 1초마다)
//   P6(UART 스레드) → P5, P4      기기에서 들어온 것
//   P6(UART 스레드) → P2          GPS 속도 (#18). P2→P6(MOTION)과 짝이지만 P6 쪽 받는 이가 받기 스레드(바로 회신,
//                                 MsgSend 안 함)라 고리가 닫히지 않는다 (RF_MESSAGES.md §2-2)
//   P4 → P5 → P6(받기 스레드)     위험 확률 RISK_FWD → OUT_RISK (#19). 명령과 같은 방향
//   P5는 P4에게 먼저 보내지 않는다. P4가 10초마다 보내는 DEV_SYNC의 회신으로 등록 목록을 준다.
//   P6의 받기 스레드는 MsgSend 하지 않는다.
#pragma once
#include <cstdint>

#include "messages.hpp"

namespace mm::msg {

enum RfType : uint16_t {
    DEV_HELLO = 0x8010,   // P6 -> P5, 기기가 HELLO를 보냄
    DEV_BYE = 0x8011,     // P6 -> P5, 브리지가 DISCONNECT를 알림
    DEV_SYNC = 0x8012,    // P4 -> P5, 10초마다 (하트비트 겸). 회신: DevSyncReply
    CTX_SCREEN = 0x8020,  // P6 -> P4, M03 SCR
    CTX_OVR = 0x8021,     // P6 -> P4, M05 OVR
    CTX_PROF = 0x8022,    // P6 -> P4, M06 PROF
    // 0x8023: 비워 둠 (M04 MISC 제거, PROTOCOL.md §3). 번호를 재사용하지 않음
    TIER_CMD = 0x8030,    // P4 -> P5, 기기 하나 ON/OFF (policy.hpp의 Command)
    RISK_FWD = 0x8031,    // P4 -> P5, 폰 하나의 위험 확률 5개 (앱 대시보드 표시용, #19)
    OUT_INT = 0x8040,     // P5 -> P6, M01 INT를 보낼 것
    OUT_STREAM = 0x8041,  // P5 -> P6, 이 연결에 MOT를 보낼지
    OUT_PROF = 0x8042,    // P5 -> P6, M06 PROF(저장된 프로필)를 보낼 것
    OUT_DROP = 0x8043,    // P5 -> P6, 연결을 끊을 것
    OUT_RESYNC = 0x8044,  // P5 -> P6, P5가 (다시) 시작함: 등록된 기기를 DEV_HELLO로 다시 알려 달라
    OUT_RISK = 0x8045,    // P5 -> P6, M10 RISK를 이 연결에 보낼 것 (#19)
    MOTION = 0x8050,      // P2 -> P6, 100 ms마다 (constants.json mot_period_ms)
    GPS_SPEED = 0x8051,   // P6 -> P2, 폰의 M09 GPS 속도 (1~10 Hz, #18)
    TURN = 0x8052,        // turn_sig -> P6, 깜빡이(터치 센서) 방향. 바뀔 때 바로 + 1초마다 같은 값 (M11 TURN)
};

constexpr int kMaxConn = 9;          // 브리지 연결 번호 0~8 (PROTOCOL.md §1)
constexpr uint8_t kConnAll = 0xFF;   // UART "ALL"

constexpr const char* kNameP5 = "mermaid_p5";
constexpr const char* kNameP6 = "mermaid_p6";

enum class Role : uint8_t { App = 0, Hud = 1 };

// ---- P6 -> P5 ----
struct DevHello {
    Hdr h{DEV_HELLO, 0, 0};
    uint8_t conn = 0;
    Role role = Role::App;
    uint16_t ver = 0;
    char dev[kIdLen] = {};  // 폰: 앱 UUID / HUD: 항상 hud-01
    // 이 연결에 P6이 마지막으로 보낸 INT (bit t-1 = Tier t). P5가 다시 시작했을 때 Tier 상태를 되찾는 데 쓴다.
    // int_known의 bit가 0이면 그 Tier의 INT를 아직 보낸 적 없음 (새 연결)
    uint8_t int_known = 0;
    uint8_t int_on = 0;
};

struct DevBye {
    Hdr h{DEV_BYE, 0, 0};
    uint8_t conn = 0;  // kConnAll: 전부 (P6이 다시 시작해서 모든 연결을 끊었음)
};

// ---- P4 -> P5 (회신 있음) ----
struct DevSync {
    Hdr h{DEV_SYNC, 0, 0};
    uint64_t seq = 0;
};

struct DevEntry {
    char dev[kIdLen] = {};
    Role role = Role::App;
    uint8_t screen = 0;  // 마지막 M03 (등록 직후는 0)
    uint8_t att = 0;
};

struct DevSyncReply {
    uint32_t n = 0;
    DevEntry e[kMaxConn];
};

// ---- P6 -> P4 ----
// sender: 보낸 기기의 ID (폰 UUID 또는 hud-01). policy.hpp의 on_screen / on_override / on_profile 인자와 같다
struct CtxScreen {
    Hdr h{CTX_SCREEN, 0, 0};
    char sender[kIdLen] = {};
    uint8_t on = 0;
    uint8_t att = 0;  // HUD는 항상 0
};

struct CtxOvr {
    Hdr h{CTX_OVR, 0, 0};
    char sender[kIdLen] = {};
    char device[kIdLen] = {};  // 대상: airflow-01, display-01, 또는 보낸 폰 자신의 ID
    uint8_t on = 0;
};

struct CtxProf {
    Hdr h{CTX_PROF, 0, 0};
    char phone[kIdLen] = {};
    double mssq = 0;  // MSSQ-Short 원점수 0~54
    double sens = 1;  // 설문 민감도 0.5~2.0 (Policy::on_profile의 sens0)
};

// ---- P4 -> P5 ----
struct TierCmd {
    Hdr h{TIER_CMD, 0, 0};
    char device[kIdLen] = {};  // airflow-01, display-01, 폰 ID
    uint8_t tier = 0;          // 1 송풍, 2 앰비언트, 3 점 찍기
    uint8_t on = 0;
};

// P4가 RISK(P3)를 처리할 때 폰마다 하나. "default"(폰 없음) 행은 보내지 않는다. 회신 없음 (빈 회신)
struct RiskFwd {
    Hdr h{RISK_FWD, 0, 0};
    char device[kIdLen] = {};  // 폰 ID
    double p[5] = {};          // P(MISC>=2), ..., P(MISC>=6), 개인 보정 뒤 (P4가 판단에 쓰는 값)
};

// ---- P5 -> P6 ----
struct OutInt {
    Hdr h{OUT_INT, 0, 0};
    uint8_t conn = 0;  // 0~8 또는 kConnAll
    uint8_t tier = 0;
    uint8_t on = 0;
};

struct OutStream {
    Hdr h{OUT_STREAM, 0, 0};
    uint8_t conn = 0;  // 0~8 또는 kConnAll
    uint8_t on = 0;    // 폰: Tier 3 ON 동안 / HUD: 등록돼 있는 동안 항상
};

struct OutProf {
    Hdr h{OUT_PROF, 0, 0};
    uint8_t conn = 0;
    double mssq = 0;
    double sens = 1;
};

struct OutDrop {
    Hdr h{OUT_DROP, 0, 0};
    uint8_t conn = 0;
};

// P5가 시작할 때 (P6에 보내기 성공할 때까지 1초마다). P6은 등록된 모든 연결의 DEV_HELLO를 다시 보낸다
struct OutResync {
    Hdr h{OUT_RESYNC, 0, 0};
};

// P5가 RISK_FWD의 기기 ID를 연결 번호로 바꾼 것. P6은 그 연결이 등록된 앱일 때만 RISK 한 줄을 쓴다
struct OutRisk {
    Hdr h{OUT_RISK, 0, 0};
    uint8_t conn = 0;
    char device[kIdLen] = {};  // 확인용 (P6이 그 연결의 기기와 같은지 본다: 그 사이 다른 기기가 같은 번호를 받았을 때)
    double p[5] = {};
};

// ---- P6 -> P2 ----
// 앱이 보낸 M09 GPS 중 속도만 (P6 규칙 통과). P2는 받자마자 회신하고 보관만 한다 (common/gps_speed.hpp)
struct GpsSpeed {
    Hdr h{GPS_SPEED, 0, 0};
    uint64_t mono_ns = 0;     // P6이 줄을 받은 단조 시각
    double spd = 0;           // m/s, 0~100
    double acc = 0;           // 수평 정확도 m, >= 0
    char phone[kIdLen] = {};
};
constexpr uint64_t kGpsSpeedTimeoutNs = 3 * 1000000ULL;  // P6 UART 스레드가 P2를 기다리는 한도 (3 ms). 실패는 세기만

// ---- P2 -> P6 ----
struct Motion {
    Hdr h{MOTION, 0, 0};
    double t = 0;    // 주행 시각 (s)
    double ax = 0;   // Wf 가중 가속도 m/s², x 전후(앞 +)
    double ay = 0;   // y 좌우 (부호는 docs/controller/RF_MESSAGES.md §5, 확정 필요)
    double pax = 0;  // 경로 예측값. 없으면 NaN → JSON에서 생략
    double pay = 0;
};

// ---- turn_sig -> P6 ----
// 깜빡이 방향 (터치 센서 2개: 1 = 우회전, 2 = 좌회전, 터치할 때마다 켜고 끔). P6이 HUD 연결에 M11 TURN 한 줄로
enum class TurnDir : uint8_t { Off = 0, Left = 1, Right = 2 };
struct Turn {
    Hdr h{TURN, 0, 0};
    TurnDir dir = TurnDir::Off;
};
constexpr int64_t kTurnStaleMs = 3000;  // turn_sig에서 이만큼 아무것도 안 오면 P6은 꺼짐으로 본다 (프로세스가 죽은 경우)

}  // namespace mm::msg
