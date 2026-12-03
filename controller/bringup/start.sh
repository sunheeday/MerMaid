#!/bin/sh
# 실차·시연 시작 한 줄: UART3 켜기 → 남은 프로그램 정리 → P6→P5→P7→P4→P3→P2→P1 → 이미 붙어 있던 폰 다시 등록
#   su  →  sh /data/home/qnxuser/mermaid/rf-log/controller/bringup/start.sh [분 (기본 120)]
# 실제 IMU, 주행 로그(P7), HUD가 연결돼 있다고 보고 송풍·앰비언트도 켬 (HUD=0이면 끔).
# 고정 폴더 (docs/architecture/CLOUD_PLAN.md C3a, MERMAID_HOME 기본 /data/home/qnxuser/mermaid):
#   state/   자이로 바이어스, 허용도, 프로필, 개인 보정 calib/, V3 승객 토큰 ctx/ — 다음 시작에 이어진다
#   logs/    P7 주행 파일 rides/*.sqlite와 session_count — 고정이라 ride_id(<기기>-<세션>-<주행>)가 겹치지 않는다
#   deploy/  모델 release (sync.sh가 서버에서 받거나, python3 ml/release.py push vNNN 으로 Mac에서 보냄). CURRENT를 쓰고, 깨졌으면 PREVIOUS
# 모델·문턱을 손으로 정하려면 MODELS=… CONFIG=… (둘 다). 결과 폴더 out/drive_<월일_시분초>/ 에는 p*.out, cycles.csv만.
# 끝내기: stop.sh. root가 아니면 UART3를 켤 수 없다 (이미 켜져 있으면 qnxuser로도 됨).
MIN=${1:-120}
MM=${MERMAID_HOME:-/data/home/qnxuser/mermaid}
REPO=${REPO:-$MM/rf-log}
STATE=$MM/state
LOGS=$MM/logs
DEVICE_ID=${DEVICE_ID:-pi01}
if [ ! -e /dev/ser3 ]; then
    if [ "$(id -u)" = "0" ]; then
        echo "UART3 켜는 중..."
        sh /data/home/qnxuser/uart3.sh > /dev/null 2>&1
    else
        echo "UART3(/dev/ser3)가 꺼져 있습니다. su 로 root가 된 뒤 다시 실행하세요"; exit 1
    fi
fi
[ -e /dev/ser3 ] || { echo "UART3 켜기 실패 (/dev/ser3 없음)"; exit 1; }
cd "$REPO" || exit 1
mkdir -p "$STATE" "$LOGS" "$MM/deploy/releases"
# 고정 logs/를 처음 쓸 때: 예전 주행 폴더(out/drive_*)의 파일은 모두 세션 1이었다. 그 다음 번호부터 (ride_id 겹침 방지)
if [ ! -f "$LOGS/session_count" ]; then
    old=$(ls -d out/drive_* 2>/dev/null | wc -l | tr -d ' ')
    [ "$old" -gt 0 ] && echo "$old" > "$LOGS/session_count"
fi
if [ -n "${MODELS:-}" ] && [ -n "${CONFIG:-}" ]; then
    RELEASE="(MODELS 직접 지정)"
else
    RELEASE=$(sh controller/bringup/deploy.sh pick "$MM")
    [ -n "$RELEASE" ] || { echo "배포된 모델 없음: sh controller/bringup/sync.sh once $MM 또는 Mac에서 python3 ml/release.py push vNNN"; exit 1; }
    MODELS=$MM/deploy/releases/$RELEASE/models
    CONFIG=$MM/deploy/releases/$RELEASE/config
fi
[ -f "$MODELS/models.json" ] || { echo "모델 없음: $MODELS"; exit 1; }
slay -f p1_acq p2_feat p3_infer p4_policy p5_devmgr p6_comm p7_logger 2>/dev/null
sleep 1
R=out/drive_$(date +%m%d_%H%M%S)
echo "센서를 2초 동안 움직이지 마세요 (자이로 보정)"
HUD=${HUD:-1} RF=1 MODELS="$MODELS" CONFIG="$CONFIG" STATE="$STATE" LOGS="$LOGS" DEVICE_ID="$DEVICE_ID" DURATION_S=$((MIN * 60)) \
    nohup sh controller/qnx/run_live.sh "$R" 1 > "$R.run.log" 2>&1 &
# P8 sync (controller/bringup/sync.sh): 닫힌 주행 올리기 + 배정된 모델 받기, 15분마다. state/sync.conf가 있을 때만.
# 이미 돌고 있으면 sync.sh가 바로 끝난다. 주행 중에는 모델을 받아 두기만 하고 다음 시작부터 쓴다. stop.sh는 끄지 않는다
if [ -f "$STATE/sync.conf" ]; then
    if command -v nice > /dev/null 2>&1; then
        nohup nice -n 10 sh controller/bringup/sync.sh loop "$MM" > /dev/null 2>&1 &
    else
        nohup sh controller/bringup/sync.sh loop "$MM" > /dev/null 2>&1 &
    fi
fi
# 폰이 P6보다 먼저 브리지에 붙어 있어도 P6이 스스로 다시 끊어 등록한다 (#16: 시작 DROP 1초 뒤 한 번 더,
# 모르는 연결에서 줄이 오면 그 연결에 DROP). 예전의 수동 "0|DROP" 쓰기는 P6과 같은 UART에 겹쳐 쓸 수 있어 뺐다
sleep 20
n=$(pidin -F "%N" | grep -E "p[1-7]_" | sort -u | wc -l | tr -d ' ')
echo "------------------------------------------"
echo "프로그램 $n/7 실행 중"
grep -q RIDE_START "$R/p1.err" 2>/dev/null && echo "주행 기록 시작됨 ($(date))" || echo "주행 시작 대기 중: 센서를 가만히 두세요 (확인: cat $REPO/$R/p1.err)"
grep "REG" "$R/p4.out" 2>/dev/null || echo "아직 등록된 기기 없음 (폰 앱을 열어 연결)"
grep "stat:" "$R/p6.out" 2>/dev/null | tail -1 | sed 's/^/P6 /'  # gps N (to P2 n, fail k): 앱 GPS가 오는지 (#18)
echo "모델: $RELEASE  세션: $(cat "$LOGS/session_count" 2>/dev/null)  주행 파일: $LOGS/rides"
echo "결과 폴더: $REPO/$R  (주행 $MIN분)"
[ "$n" = "7" ] || { echo "실행 실패. 로그: $REPO/$R.run.log"; exit 1; }
