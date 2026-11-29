#!/bin/sh
# 실차·시연 시작 한 줄: UART3 켜기 → 남은 프로그램 정리 → P6→P5→P7→P4→P3→P2→P1 → 이미 붙어 있던 폰 다시 등록
#   su  →  sh /data/home/qnxuser/mermaid/rf-log/controller/bringup/start.sh [분 (기본 120)]
# 실제 IMU, 모델 MODELS(기본 v007), 주행 로그(P7), HUD가 연결돼 있다고 보고 송풍·앰비언트도 켬 (HUD=0이면 끔).
# 깜빡이 터치 센서(TURN=0이면 끔): 센서2 전원 GPIO22(핀 15)를 켜고 입력 GPIO17·27(핀 11·13)을 설정한 뒤 turn_sig를 띄움.
#   배선: 센서1 SIG 11 · VCC 17 · GND 14 / 센서2 SIG 13 · VCC 15 · GND 20 (controller/qnx/turn_sig.cpp). root 필요
# 책상 위 시험: FAKE_P3=0.95 P6_VERBOSE=1 sh start.sh 10 → 모델 대신 고정 위험 확률, P6이 MOT·TURN 줄까지 p6.out에 (run_live.sh)
# 결과: out/drive_<월일_시분초>/ (p*.out, cycles.csv, logs/rides/*.sqlite). 끝내기: stop.sh
# root가 아니면 UART3를 켤 수 없다 (이미 켜져 있으면 qnxuser로도 됨).
MIN=${1:-120}
REPO=${REPO:-/data/home/qnxuser/mermaid/rf-log}  # 다른 빌드 폴더로 시험: REPO=/data/home/qnxuser/mermaid/<폴더> sh .../start.sh
MODELS=${MODELS:-/data/home/qnxuser/mermaid/repo/ml/out/runs/v007/models}
if [ ! -e /dev/ser3 ]; then
    if [ "$(id -u)" = "0" ]; then
        echo "UART3 켜는 중..."
        sh /data/home/qnxuser/uart3.sh > /dev/null 2>&1
    else
        echo "UART3(/dev/ser3)가 꺼져 있습니다. su 로 root가 된 뒤 다시 실행하세요"; exit 1
    fi
fi
[ -e /dev/ser3 ] || { echo "UART3 켜기 실패 (/dev/ser3 없음)"; exit 1; }
[ -f "$MODELS/models.json" ] || { echo "모델 없음: $MODELS"; exit 1; }
cd "$REPO" || exit 1
slay -f p1_acq p2_feat p3_infer fake_p3 p4_policy p5_devmgr p6_comm p7_logger turn_sig 2>/dev/null
sleep 1
R=out/drive_$(date +%m%d_%H%M%S)
mkdir -p "$R"
TURN=${TURN:-1}
if [ "$TURN" != "0" ]; then
    if [ "$(id -u)" != "0" ]; then
        echo "깜빡이 센서는 root가 필요해서 건너뜀 (su 뒤 다시 실행하거나 TURN=0)"; TURN=0
    elif [ ! -x build/turn_sig ]; then
        echo "build/turn_sig 없음: 깜빡이 센서 건너뜀 (cmake --build build)"; TURN=0
    else
        # 센서2 전원 먼저 (핀 15 = GPIO22를 출력 HIGH = 3.3 V), 그다음 입력 핀 (풀다운: 선이 빠지면 0)
        gpio-bcm2711 set 22 op dh && gpio-bcm2711 set 17,27 ip pd || { echo "GPIO 설정 실패: 깜빡이 센서 건너뜀"; TURN=0; }
        sleep 1  # 센서가 전원을 받고 기준을 잡는 시간. 이때 센서에 손대지 않기
    fi
fi
echo "센서를 2초 동안 움직이지 마세요 (자이로 보정)"
HUD=${HUD:-1} RF=1 MODELS="$MODELS" LOGS=$R/logs DURATION_S=$((MIN * 60)) \
    nohup sh controller/qnx/run_live.sh "$R" 1 > "$R.run.log" 2>&1 &
# 깜빡이: P6이 없어도 1초마다 다시 보내므로 순서는 상관없다. 핀 설정은 위에서 했으므로 --no-setup
[ "$TURN" != "0" ] && nohup build/turn_sig --no-setup > "$R/turn.out" 2>&1 &
# 폰이 P6보다 먼저 브리지에 붙어 있어도 P6이 스스로 다시 끊어 등록한다 (#16: 시작 DROP 1초 뒤 한 번 더,
# 모르는 연결에서 줄이 오면 그 연결에 DROP). 예전의 수동 "0|DROP" 쓰기는 P6과 같은 UART에 겹쳐 쓸 수 있어 뺐다
sleep 20
n=$(pidin -F "%N" | grep -E "p[1-7]_|fake_p3" | sort -u | wc -l | tr -d ' ')
echo "------------------------------------------"
echo "프로그램 $n/7 실행 중"
if [ "$TURN" != "0" ]; then
    pidin -F "%N" | grep -q turn_sig && echo "깜빡이 센서 실행 중 (터치하면 $REPO/$R/turn.out 에 TURN 줄)" || echo "깜빡이 센서 실행 실패: $REPO/$R/turn.out"
fi
grep -q RIDE_START "$R/p1.err" 2>/dev/null && echo "주행 기록 시작됨 ($(date))" || echo "주행 시작 대기 중: 센서를 가만히 두세요 (확인: cat $REPO/$R/p1.err)"
grep "REG" "$R/p4.out" 2>/dev/null || echo "아직 등록된 기기 없음 (폰 앱을 열어 연결)"
grep "stat:" "$R/p6.out" 2>/dev/null | tail -1 | sed 's/^/P6 /'  # gps N (to P2 n, fail k): 앱 GPS가 오는지 (#18)
echo "결과 폴더: $REPO/$R  (주행 $MIN분)"
[ "$n" = "7" ] || { echo "실행 실패. 로그: $REPO/$R.run.log"; exit 1; }
