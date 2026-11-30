#!/bin/sh
# LIVE: 실제 IMU(MPU-6050)로 P1~P6을 띄운다 (보드에서, 저장소 루트에서 실행).
#   controller/qnx/run_live.sh <out_dir> <vehicle_type>
# Ctrl-C를 누르면 P1이 RIDE_END를 보내고 끝난 뒤, 나머지 프로세스를 내린다. 결과: <out_dir>/cycles.csv, p*.out, p*.err, state/ (STATE를 주면 그 폴더)
# 환경 변수
#   FAKE_IMU=1     가짜 IMU (IMU 없이 경로 시험)          DURATION_S=N  N초 주행 후 자동으로 끝
#   RF=0           P5·P6 없이 (P4 --hud 고정 등록)        SER=/dev/ser3 ESP32 UART
#   HUD=1          RF일 때도 HUD(송풍·앰비언트)가 연결돼 있다고 보고 P4에 --hud (HUD 기기 없이 Tier 1·2 시험)
#   I2C=/dev/i2c1  IMU 버스                               MODELS=…      기본 ml/out/runs/<CURRENT>/models
#   LOGS=DIR       P7 주행 로그 폴더 (기본 ~/mermaid/logs)  P7=0          로거 없이
#   CONFIG=DIR     P4 정책 설정 폴더 (기본 controller/config. V3 모델은 thresholds.json kind response3인 폴더). P7도 이 폴더를 meta에 적음
#   STATE=DIR      상태 폴더 (기본 <out_dir>/state). 실차는 start.sh가 고정 폴더 ~/mermaid/state를 줘서 다음 시작에 이어진다
#   DEVICE_ID=ID   P7 주행 파일 이름의 기기 이름 (기본 pi01)
#   AUTO_LEVEL=1   P1이 첫 정지 2초로 장착 기울기를 재서 바로잡음 (기본 꺼짐, DATA_LOGGING.md §4-4)
#   ACCEL_CAL=F    가속도 센서 오차 보정 파일 (6면 측정 결과, 기본 없음 = 보정 안 함, DATA_LOGGING.md §4-3)
#   XSLOPE=1       P2가 ay에서 횡단 경사를 GPS로 빼고 1초 기록을 <out>/p2_xslope.csv에 (기본 꺼짐, FEATURES.md)
#   XSLOPE_WINDOW=S  그 창 길이 [초] (기본 30)
# 시작 순서: P6 → P5 → P7 로거 → P4 → P3 → P2 → P1. LIVE는 센서 오류 뒤 새 주행이 이어질 수 있어서
# P2~P4를 --once 없이 띄운다. 상태(state/)는 지우지 않는다 (자이로 바이어스, 허용도, 프로필이 이어짐).
B=${BUILD:-build}
MODELS=${MODELS:-ml/out/runs/$(cat ml/out/runs/CURRENT 2>/dev/null)/models}
[ -f "$MODELS/models.json" ] || { echo "models not found: $MODELS (ml/runs.py use vNNN)" >&2; exit 2; }
out=$1; vt=$2
[ -n "$vt" ] || { echo "usage: $0 <out_dir> <vehicle_type>" >&2; exit 2; }
STATE=${STATE:-$out/state}
mkdir -p "$out" "$STATE"
trap '' INT  # Ctrl-C는 P1(앞에서 도는 프로세스)만 받는다. 이 스크립트는 정리를 위해 남는다

pids=""
rf4="--hud"; rf2=""
if [ "${RF:-1}" != "0" ]; then
    rf4="--rf"; rf2="--motion"
    [ "${HUD:-0}" != "0" ] && rf4="--rf --hud"
    $B/p6_comm --dev "${SER:-/dev/ser3}" > "$out/p6.out" 2>&1 &
    pids="$pids $!"
    sleep 1
    $B/p5_devmgr --state "$STATE" > "$out/p5.out" 2>&1 &
    pids="$pids $!"
    sleep 1
fi
p7pid=""
if [ "${P7:-1}" != "0" ] && [ -x "$B/p7_logger" ]; then
    # 장착값은 P1이 읽는 것과 같은 저장소 파일 (release에는 없다: 차마다 다른 하드웨어 값)
    $B/p7_logger --dir "${LOGS:-$HOME/mermaid/logs}" --device-id "${DEVICE_ID:-pi01}" --config "${CONFIG:-controller/config}" \
        --mount controller/config/imu_mount.json > "$out/p7.out" 2>&1 &
    p7pid=$!
fi
$B/p4_policy --config "${CONFIG:-controller/config}" --state "$STATE" --log "$out/cycles.csv" $rf4 > "$out/p4.out" 2> "$out/p4.err" &
pids="$pids $!"
[ "$rf4" = "--rf" ] && sleep 2  # P6이 기억해 둔 SCR·PROF가 P4에 닿을 때까지
# V3(ctx_gru): 승객별 과거 토큰은 $STATE/ctx (V1 모델이면 P3가 쓰지 않음)
$B/p3_infer --models "$MODELS" --ctx-state "$STATE/ctx" --vehicle-type "$vt" > "$out/p3.out" 2> "$out/p3.err" &
pids="$pids $!"
xs=""; [ -n "$XSLOPE" ] && [ "$XSLOPE" != "0" ] && xs="--xslope --xslope-log $out/p2_xslope.csv"
[ -n "$xs" ] && [ -n "$XSLOPE_WINDOW" ] && xs="$xs --xslope-window $XSLOPE_WINDOW"
$B/p2_feat $rf2 $xs > "$out/p2.out" 2> "$out/p2.err" &
pids="$pids $!"

fake=""; [ -n "$FAKE_IMU" ] && [ "$FAKE_IMU" != "0" ] && fake="--fake-imu"
dur=""; [ -n "$DURATION_S" ] && dur="--duration-s $DURATION_S"
lvl=""; [ -n "$AUTO_LEVEL" ] && [ "$AUTO_LEVEL" != "0" ] && lvl="--auto-level"
acal=""; [ -n "$ACCEL_CAL" ] && acal="--accel-cal $ACCEL_CAL"
echo "LIVE: Ctrl-C to end the ride"
$B/p1_acq --live --i2c "${I2C:-/dev/i2c1}" --state "$STATE" $fake $dur $lvl $acal > "$out/p1.out" 2> "$out/p1.err"
r1=$?
sleep 2  # RIDE_END가 P2 → P3 → P4로 지나가고, V3면 P3가 주행 토큰을 저장하게
for p in $pids; do kill "$p" 2>/dev/null; done
if [ -n "$p7pid" ]; then
    sleep 2  # P7은 RIDE_END 뒤 2초 동안 늦은 로그를 받고 주행 파일을 닫는다
    kill "$p7pid" 2>/dev/null
fi
wait 2>/dev/null
echo "p1 exit code: $r1"
cat "$out/p1.out"
[ -n "$p7pid" ] && tail -3 "$out/p7.out"  # RIDE_CLOSED <파일> <이유>, P7 통계
for f in "$out"/p*.err; do [ -s "$f" ] && { echo "--- $f"; tail -20 "$f"; }; done
[ $r1 -eq 0 ]
