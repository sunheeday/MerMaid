#!/bin/sh
# P8 sync agent (docs/architecture/CLOUD_PLAN.md C3, §11-2·3·4): 닫힌 주행을 올리고(차 → S3), 배정된 모델을 받는다(S3 → 차).
# QNX sh와 Mac sh에서 똑같이 돈다. curl과 sha256 도구(sha256sum / shasum / openssl) 하나가 있어야 한다.
#   sh sync.sh once   <MM>          한 바퀴: 시각 확인 → 업로드 → 모델 폴링. 다른 sync가 돌고 있으면 그냥 끝
#   sh sync.sh loop   <MM> [초]      once를 계속 (기본 900초 = 15분). start.sh가 뒤에서 띄운다
#   sh sync.sh upload <MM>          업로드만
#   sh sync.sh poll   <MM>          모델 폴링만
# <MM> = 차의 mermaid 폴더 (deploy.sh와 같음). 설정은 <MM>/state/sync.conf (sh 문법, 없으면 아무것도 안 함):
#   API=https://dxxxx.cloudfront.net     로그 서버 (/api/uploads)
#   CDN=https://dxxxx.cloudfront.net     모델 배포 (/releases/assign/<기기>.json, /releases/<id>/...). 보통 API와 같음
#   DEVICE_ID=pi01                       없으면 start.sh와 같은 pi01
#   CURL_OPTS="--cacert /path/ca.pem"    선택 (보드에 인증서 묶음이 없을 때)
# API 키: <MM>/state/api.key (한 줄, chmod 600). 결과 기록: <MM>/deploy/sync.log
#
# 업로드 (서버 B2): logs/rides/<ride_id>.sqlite 중 .uploaded·.rejected가 없는 닫힌 파일만 (.open.sqlite는 건드리지 않음)
#   1. POST $API/api/uploads?format=sh {ride_id, sha256, size} → 200 exists면 끝, 아니면 url과 헤더
#   2. PUT url (S3 서명 URL이면 S3로 바로. 헤더를 그대로 붙여야 서명이 맞는다)
#   3. POST $API/api/uploads/<ride_id>/complete {sha256} → 201/200이면 <ride_id>.uploaded (P7은 공간이 모자라면 이것만 지움)
#   409(같은 id 다른 내용)·422(서버 검증 실패)는 <ride_id>.rejected를 만들고 다시 보내지 않는다. 그 밖의 실패는 다음 바퀴에 다시
# 모델 폴링 (그림의 S3 → Inference "Model polling"):
#   $CDN/releases/assign/<DEVICE_ID>.json, 없으면 default.json → release_id. CURRENT와 같으면 끝
#   차에 없으면 FILES와 파일을 deploy/releases/<id>.part/로 받고 deploy.sh install (sha256 확인, 주행 중이면 CURRENT를 안 바꿈)
#   이미 놓여 있으면(주행 중이라 미뤘거나 되돌리는 배정) install이 바꾸기만 한다. 새 모델은 다음 시작부터
# 종료 코드: 0 정상, 1 일부 실패(다음 바퀴에 다시), 2 설정 없음, 4 시계가 맞지 않음(NTP 전에는 HTTPS 인증서 검사가 실패)
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
DEPLOY_SH=$HERE/deploy.sh

die() { echo "sync: $*" >&2; exit 1; }

sha_of() {
    if command -v sha256sum > /dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
    elif command -v shasum > /dev/null 2>&1; then shasum -a 256 "$1" | cut -d' ' -f1
    elif command -v openssl > /dev/null 2>&1; then openssl dgst -sha256 "$1" | sed 's/.*= *//'
    fi
}

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" >> "$MM/deploy/sync.log"; echo "sync: $*" >&2; }

setup() {
    MM=$1
    [ -d "$MM" ] || die "no folder $MM"
    mkdir -p "$MM/deploy/releases" "$MM/logs/rides"
    conf=$MM/state/sync.conf
    [ -f "$conf" ] || { echo "sync: no $conf, nothing to do" >&2; exit 2; }
    API=""; CDN=""; DEVICE_ID=""; CURL_OPTS=""
    . "$conf"
    DEVICE_ID=${DEVICE_ID:-pi01}
    CDN=${CDN:-$API}
    KEY=$(cat "$MM/state/api.key" 2>/dev/null || true)
    case $DEVICE_ID in ""|*/*|.*) die "bad DEVICE_ID $DEVICE_ID" ;; esac
    command -v curl > /dev/null 2>&1 || die "curl not found"
}

clock_ok() {
    [ "$(date -u +%Y)" -ge 2024 ] 2>/dev/null
}

# 로그에 넣을 짧은 글 (QNX head에 -c가 없을 수 있어 cut)
short() { cat "$@" 2>/dev/null | head -n 5 | tr '\n' ' ' | cut -c1-200; }

# curl 한 번: 본문은 $TMP/body, 상태 코드는 stdout ("000"이면 연결 실패)
req() {
    # shellcheck disable=SC2086
    curl -sS $CURL_OPTS -o "$TMP/body" -w '%{http_code}' "$@" 2> "$TMP/err" || true
}

upload_one() {  # <파일>
    f=$1; name=$(basename "$f"); id=${name%.sqlite}; dir=$(dirname "$f")
    sha=$(sha_of "$f")
    [ -n "$sha" ] || { log "upload $id: no sha256 tool"; return 1; }
    size=$(wc -c < "$f" | tr -d ' ')
    code=$(req -m 30 -X POST -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
        -d "{\"ride_id\": \"$id\", \"sha256\": \"$sha\", \"size\": $size}" "$API/api/uploads?format=sh")
    case $code in
    200|201) ;;
    409|422) log "upload $id: refused $code $(short "$TMP/body")"; : > "$dir/$id.rejected"; return 1 ;;
    *) log "upload $id: start failed $code $(short "$TMP/err" "$TMP/body")"; return 1 ;;
    esac
    if grep -q '"status": *"exists"' "$TMP/body"; then
        : > "$dir/$id.uploaded"; log "upload $id: already on the server"; return 0
    fi
    url=$(sed -n 's/^url //p' "$TMP/body")
    auth=$(sed -n 's/^auth //p' "$TMP/body")
    [ -n "$url" ] || { log "upload $id: no url in reply"; return 1; }
    case $url in /*) url=$API$url ;; esac
    # 헤더를 위치 인자로 (공백이 든 값도 그대로)
    set --
    while IFS= read -r line; do
        case $line in "header "*) set -- "$@" -H "${line#header }" ;; esac
    done < "$TMP/body"
    [ "$auth" = "1" ] && set -- "$@" -H "X-API-Key: $KEY"
    code=$(req -m 900 -X PUT -T "$f" "$@" "$url")
    case $code in
    200|201|412) ;;  # 412: 앞 바퀴에서 이미 올라감 (덮어쓰기 금지)
    *) log "upload $id: PUT failed $code $(short "$TMP/body")"; return 1 ;;
    esac
    code=$(req -m 120 -X POST -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
        -d "{\"sha256\": \"$sha\"}" "$API/api/uploads/$id/complete")
    case $code in
    200|201) : > "$dir/$id.uploaded"; log "upload $id: ok $code ($size bytes)" ;;
    409|422) log "upload $id: refused $code $(short "$TMP/body")"; : > "$dir/$id.rejected"; return 1 ;;
    *) log "upload $id: complete failed $code"; return 1 ;;
    esac
}

do_upload() {
    [ -n "$API" ] || { echo "sync: no API in sync.conf, skip upload" >&2; return 0; }
    [ -n "$KEY" ] || { log "upload: no $MM/state/api.key"; return 1; }
    rc=0; n=0
    for f in "$MM"/logs/rides/*.sqlite; do
        [ -f "$f" ] || continue
        case $f in *.open.sqlite|*.broken*) continue ;; esac
        base=${f%.sqlite}
        [ -e "$base.uploaded" ] || [ -e "$base.rejected" ] && continue
        upload_one "$f" || rc=1
        n=$((n + 1))
    done
    [ "$n" -gt 0 ] || echo "sync: nothing to upload" >&2
    return $rc
}

fetch() {  # <url> <파일>
    mkdir -p "$(dirname "$2")"
    # shellcheck disable=SC2086
    code=$(curl -sS $CURL_OPTS -m 300 -o "$2" -w '%{http_code}' "$1" 2> "$TMP/err" || true)
    [ "$code" = "200" ]
}

do_poll() {
    [ -n "$CDN" ] || { echo "sync: no CDN in sync.conf, skip poll" >&2; return 0; }
    dep=$MM/deploy; rel=$dep/releases
    code=$(req -m 30 "$CDN/releases/assign/$DEVICE_ID.json")
    case $code in
    200) ;;
    403|404) code=$(req -m 30 "$CDN/releases/assign/default.json") ;;  # S3(OAC)는 없는 키에 403
    esac
    case $code in
    200) ;;
    403|404) echo "sync: no release assigned" >&2; return 0 ;;
    *) log "poll: failed $code $(short "$TMP/err")"; return 1 ;;
    esac
    id=$(sed -n 's/^ *"release_id": *"\([^"]*\)".*/\1/p' "$TMP/body" | head -1)
    case $id in ""|*/*|.*|*[!A-Za-z0-9_.-]*) log "poll: bad release id '$id'"; return 1 ;; esac
    cur=$(cat "$dep/CURRENT" 2>/dev/null || true)
    [ "$id" = "$cur" ] && { echo "sync: release $id is current" >&2; return 0; }
    if [ ! -f "$rel/$id/FILES" ]; then
        part=$rel/$id.part
        rm -rf "$part"
        fetch "$CDN/releases/$id/FILES" "$part/FILES" || { log "poll: cannot get $id/FILES"; rm -rf "$part"; return 1; }
        fetch "$CDN/releases/$id/release.json" "$part/release.json" || { log "poll: cannot get $id/release.json"; rm -rf "$part"; return 1; }
        while read -r _sha _size path; do
            [ -n "$path" ] || continue
            case $path in /*|*..*) log "poll: bad path $path in $id"; rm -rf "$part"; return 1 ;; esac
            fetch "$CDN/releases/$id/$path" "$part/$path" || { log "poll: cannot get $id/$path"; rm -rf "$part"; return 1; }
        done < "$part/FILES"
    fi
    out=$(sh "$DEPLOY_SH" install "$MM" "$id" 2>&1); rc=$?
    case $rc in
    0) log "poll: installed $id (was ${cur:--}), used from the next start" ;;
    3) log "poll: $id stored, ride in progress: switch on a later round" ;;
    *) log "poll: install $id failed: $(echo "$out" | tail -1)"; return 1 ;;
    esac
    return 0
}

lock() {
    pidf=$MM/deploy/sync.pid
    if [ -f "$pidf" ] && kill -0 "$(cat "$pidf" 2>/dev/null)" 2>/dev/null; then
        echo "sync: another sync is running (pid $(cat "$pidf"))" >&2; exit 0
    fi
    echo $$ > "$pidf"
    TMP=$MM/deploy/.sync.$$
    mkdir -p "$TMP"
    trap 'rm -rf "$TMP"; rm -f "$pidf"' EXIT INT TERM
}

once() {
    clock_ok || { log "clock not set ($(date -u)), skip"; return 4; }
    r=0
    do_upload || r=1
    do_poll || r=1
    return $r
}

cmd=${1:-}
[ $# -ge 2 ] || die "usage: sync.sh once|loop|upload|poll <MM> [seconds]"
setup "$2"
case $cmd in
once) lock; once; exit $? ;;
upload) lock; clock_ok || exit 4; do_upload; exit $? ;;
poll) lock; clock_ok || exit 4; do_poll; exit $? ;;
loop)
    every=${3:-900}
    lock
    while :; do
        once
        sleep "$every"
    done
    ;;
*) die "usage: sync.sh once|loop|upload|poll <MM> [seconds]" ;;
esac
