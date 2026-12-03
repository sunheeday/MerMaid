#!/bin/sh
# 차의 배포 폴더 관리 (docs/architecture/CLOUD_PLAN.md C3a). QNX sh와 Mac sh에서 똑같이 돈다.
#   sh deploy.sh verify  <release 폴더>          FILES의 크기(와 sha256 도구가 있으면 해시)를 확인
#   sh deploy.sh install <MM> <release_id>       <MM>/deploy/releases/<id>.part → <id>, PREVIOUS ← CURRENT, CURRENT ← id
#                                                (.part 없이 <id>가 이미 놓여 있으면 바꾸기만. sync.sh가 미뤘던 것·되돌리기에 씀)
#   sh deploy.sh pick    <MM>                    시작할 때 쓸 release id (CURRENT, 깨졌으면 PREVIOUS). 없으면 빈 줄, 종료 1
#   sh deploy.sh rollback <MM>                   CURRENT ↔ PREVIOUS
#   sh deploy.sh status  <MM>
# <MM> = 차의 mermaid 폴더 (Pi: /data/home/qnxuser/mermaid). 그 안:
#   state/   고정 상태 (자이로 바이어스, 허용도, 프로필, calib/, ctx/). 주행마다 새로 만들지 않는다
#   logs/    P7 주행 파일 (rides/)과 session_count. 고정이라 ride_id가 겹치지 않는다
#   deploy/releases/<id>/  release.json, FILES, models/, config/ (한 번 놓으면 바꾸지 않는다)
#   deploy/CURRENT, PREVIOUS  release id 한 줄 (임시 파일 → mv)
# 주행 중(logs/rides/*.open.sqlite가 있음)에는 install·rollback을 하지 않는다 (FORCE=1이면 함). 새 모델은 다음 시작부터.
set -u

die() { echo "deploy: $*" >&2; exit 1; }

# 바이트 수 (QNX에 stat -c가 없어 wc -c)
size_of() { wc -c < "$1" | tr -d ' '; }

# sha256 (도구가 없으면 빈 값: 크기만 확인)
sha_of() {
    if command -v sha256sum > /dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
    elif command -v shasum > /dev/null 2>&1; then shasum -a 256 "$1" | cut -d' ' -f1
    elif command -v openssl > /dev/null 2>&1; then openssl dgst -sha256 "$1" | sed 's/.*= *//'
    fi
}

verify() {
    d=$1
    [ -f "$d/FILES" ] || { echo "no FILES in $d" >&2; return 1; }
    [ -f "$d/release.json" ] || { echo "no release.json in $d" >&2; return 1; }
    n=0
    while read -r sha size path; do
        [ -n "$path" ] || continue
        case $path in /*|*..*) echo "bad path $path" >&2; return 1 ;; esac
        [ -f "$d/$path" ] || { echo "missing $path" >&2; return 1; }
        [ "$(size_of "$d/$path")" = "$size" ] || { echo "size mismatch $path" >&2; return 1; }
        got=$(sha_of "$d/$path")
        if [ -n "$got" ] && [ "$got" != "$sha" ]; then echo "sha256 mismatch $path" >&2; return 1; fi
        n=$((n + 1))
    done < "$d/FILES"
    [ "$n" -gt 0 ] || { echo "FILES is empty" >&2; return 1; }
    for f in models/models.json config/thresholds.json config/policy.json; do
        grep -q " $f\$" "$d/FILES" || { echo "release lacks $f" >&2; return 1; }
    done
    return 0
}

# 시작할 때 빠르게: 필수 파일이 있는지만 (해시는 받을 때 확인했다)
usable() {
    [ -n "$1" ] && [ -f "$1/models/models.json" ] && [ -f "$1/config/thresholds.json" ] && [ -f "$1/config/policy.json" ]
}

set_pointer() {  # <deploy> <CURRENT|PREVIOUS> <id>
    echo "$3" > "$1/.$2.tmp" && mv -f "$1/.$2.tmp" "$1/$2"
}

riding() {
    ls "$1"/logs/rides/*.open.sqlite > /dev/null 2>&1
}

cmd=${1:-}
case $cmd in
verify)
    [ $# -eq 2 ] || die "usage: deploy.sh verify <dir>"
    verify "$2" || exit 1
    echo "ok $2"
    ;;
install)
    [ $# -eq 3 ] || die "usage: deploy.sh install <MM> <release_id>"
    mm=$2; id=$3; dep=$mm/deploy; rel=$dep/releases
    case $id in ""|*/*|.*) die "bad release id $id" ;; esac
    if [ ! -d "$rel/$id.part" ]; then
        # 이미 놓인 release로 바꾸기만 (주행 중이라 미뤘던 것, 이전 release로 되돌리는 배정)
        usable "$rel/$id" || die "no $rel/$id.part"
    else
        verify "$rel/$id.part" || { rm -rf "$rel/$id.part"; die "release $id failed verification, removed"; }
        if [ -d "$rel/$id" ]; then
            cmp -s "$rel/$id/FILES" "$rel/$id.part/FILES" || die "release $id already exists with different files"
            rm -rf "$rel/$id.part"
        else
            mv "$rel/$id.part" "$rel/$id" || die "cannot place $id"
        fi
    fi
    if riding "$mm" && [ "${FORCE:-0}" != "1" ]; then
        echo "deploy: ride in progress, $id is stored but CURRENT not changed (run install again after the ride)" >&2
        exit 3
    fi
    cur=$(cat "$dep/CURRENT" 2>/dev/null || true)
    if [ "$cur" != "$id" ]; then
        [ -n "$cur" ] && set_pointer "$dep" PREVIOUS "$cur"
        set_pointer "$dep" CURRENT "$id"
    fi
    echo "CURRENT=$id PREVIOUS=$(cat "$dep/PREVIOUS" 2>/dev/null || echo -)"
    ;;
pick)
    [ $# -eq 2 ] || die "usage: deploy.sh pick <MM>"
    dep=$2/deploy
    for p in CURRENT PREVIOUS; do
        id=$(cat "$dep/$p" 2>/dev/null || true)
        if [ -n "$id" ] && usable "$dep/releases/$id"; then
            if [ "$p" = PREVIOUS ]; then  # P8이 다음 보고에 알린다
                echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) CURRENT $(cat "$dep/CURRENT" 2>/dev/null) unusable, started $id" >> "$dep/fallback.log"
                echo "deploy: CURRENT unusable, using PREVIOUS $id" >&2
            fi
            echo "$id"
            exit 0
        fi
    done
    echo ""
    exit 1
    ;;
rollback)
    [ $# -eq 2 ] || die "usage: deploy.sh rollback <MM>"
    dep=$2/deploy
    prev=$(cat "$dep/PREVIOUS" 2>/dev/null || true)
    cur=$(cat "$dep/CURRENT" 2>/dev/null || true)
    [ -n "$prev" ] && usable "$dep/releases/$prev" || die "no usable PREVIOUS"
    if riding "$2" && [ "${FORCE:-0}" != "1" ]; then die "ride in progress"; fi
    set_pointer "$dep" CURRENT "$prev"
    [ -n "$cur" ] && set_pointer "$dep" PREVIOUS "$cur"
    echo "CURRENT=$prev PREVIOUS=${cur:--}"
    ;;
status)
    [ $# -eq 2 ] || die "usage: deploy.sh status <MM>"
    dep=$2/deploy
    echo "CURRENT=$(cat "$dep/CURRENT" 2>/dev/null || echo -) PREVIOUS=$(cat "$dep/PREVIOUS" 2>/dev/null || echo -)"
    ls "$dep/releases" 2>/dev/null | sed 's/^/release /'
    echo "session_count=$(cat "$2/logs/session_count" 2>/dev/null || echo -)"
    riding "$2" && echo "ride in progress" || true
    ;;
*)
    die "usage: deploy.sh verify|install|pick|rollback|status ..."
    ;;
esac
