"""그림 B 반응 라벨 빌더 (docs/architecture/CLOUD_PLAN.md C4 B): 주행 기록 → 승객·주기·장치마다 '켤까' 라벨과 문맥 토큰.

    python -m server.reaction_labels RIDE.sqlite [...]                     주행 파일에서 (요약 출력)
    python -m server.reaction_labels --dir PARQUET [--ride ID] [--out labels.parquet]   B3 색인에서 (DATABASE_URL=parquet:// 도 됨)

입력은 차의 P4가 라벨러(controller/common/ctx_label.cpp)에 넣은 것을 그대로 남긴 ctx 줄이다 (V3 response3 모델일 때만, DATA_LOGGING §6-2).
  LAB_CYC  sender 승객, {"seq","t","ok":[fan, ambient, dots]}   이번 주기 결정 전에 그 장치를 켤 수 있었나 (자격)
  LAB_EV   sender 누구 몫, {"t","dev","on","user"}              사람이 켜고 끔(user 1, sender = 누른 사람·dots면 폰 주인)
                                                                  또는 정책 자동(user 0, dots면 폰 주인, 공용 장치면 "")
규칙은 차와 같다 (ctx_label.hpp 머리말). 승객·장치마다 켜기 사건을 나눈다:
  양성  그 사람이 직접 켬, 또는 내 폰 dots가 자동으로 켜졌는데 quick_off_s 넘게 둠
  음성  자동으로 켜졌는데 그 사람이 quick_off_s 안에 끔
  제외  공용 장치를 남이 켬, 공용 장치의 자동 켜짐(누구 몫인지 모름) 등
  앵커  사건 시각 이하의 마지막 자격 있는 주기 (같은 시각 = 그 주기의 결정 / 그 주기 뒤의 OVR)

출력 1: 촘촘한 라벨 (학습용, world6의 Y/W와 같은 뜻). 기록된 승객·주기·장치마다 한 줄:
  y=1 w=1 "pos"    자격 있고, 그 뒤 horizon_s 안에(t ≤ 켜기 ≤ t + horizon) 양성 켜기가 있다
  y=0 w=1 "neg"    음성 사건의 앵커 주기
  y=0 w=1 "clean"  자격 있고, horizon_s 안에 어떤 켜기도 없고, 끈 뒤 after_off_s 지났고, 주행 끝 horizon_s 전보다 앞
  y=0 w=0 ""       답이 분명하지 않음 (자격 없음, 제외 사건 앞, 끈 직후, 주행 끝 5분)
출력 2: 토큰 (pick, 차의 Labeler::picks와 같은 규칙): 승객·장치마다 양성 1개(마지막 양성 사건의 앵커), 음성 ≤2개
  (음성 사건의 앵커를 최근 것부터, 모자라면 clean에서 무작위). 무작위 부분만 차와 다르다 (차는 std::shuffle, 여기는
  ride_id로 시드를 정한 numpy). 양성·음성 사건 몫은 C++와 같아야 한다 (server/tests/test_reaction_labels.py가
  controller/tools/ctx_label_replay로 확인).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pyarrow as pa

DEVICES = ("fan", "ambient", "dots")
FAN, AMBIENT, DOTS = 0, 1, 2
HORIZON_S = 300.0
QUICK_OFF_S = 30.0
AFTER_OFF_S = 120.0
NEG_PER_RIDE = 2

SCHEMA = pa.schema([("ride_id", pa.string()), ("passenger", pa.string()), ("seq", pa.int64()), ("t", pa.float64()),
                    ("device", pa.string()), ("ok", pa.bool_()), ("y", pa.int8()), ("w", pa.float32()),
                    ("why", pa.string()), ("pick", pa.bool_())])


@dataclass
class Cycle:
    seq: int
    t: float
    ok: tuple[bool, bool, bool]


@dataclass
class Event:
    t: float
    dev: int
    who: str
    on: bool
    user: bool


@dataclass
class Ride:
    ride_id: str
    cycles: dict[str, list[Cycle]] = field(default_factory=dict)  # 승객 → 주기 (기록 순)
    events: list[Event] = field(default_factory=list)              # 기록 순
    t_end: float | None = None


def parse(ride_id: str, rows, t_end: float | None = None) -> Ride:
    """ctx 줄 (기록 순: mono_ns, rowid / Parquet events의 i) → Ride. LAB_CYC·LAB_EV만 본다"""
    r = Ride(ride_id, t_end=t_end)
    for row in rows:
        kind = row["kind"]
        if kind not in ("LAB_CYC", "LAB_EV"):
            continue
        v = json.loads(row["value"])
        who = row["sender"] or ""
        if kind == "LAB_CYC":
            ok = tuple(bool(x) for x in v["ok"])
            if len(ok) != 3:
                raise ValueError(f"{ride_id}: LAB_CYC ok needs 3 values: {row['value']}")
            r.cycles.setdefault(who, []).append(Cycle(int(v["seq"]), float(v["t"]), ok))
        else:
            dev = int(v["dev"])
            if 0 <= dev < 3:
                user = bool(v["user"])
                r.events.append(Event(float(v["t"]), dev, who if user or dev == DOTS else "", bool(v["on"]), user))
    if r.t_end is None:  # 차는 마지막 RISK의 t (P4 last_t). 주기 기록이 없으면 마지막 LAB_CYC
        ts = [c.t for cs in r.cycles.values() for c in cs]
        r.t_end = max(ts) if ts else 0.0
    return r


POS, NEG, EXCL = "pos", "neg", "excl"


def _split(ride: Ride, p: str, j: int, ev: list[Event]):
    """한 승객·장치의 켜기 사건 [(t, 종류)]와 끈 시각들 (ctx_label.cpp picks 앞부분 그대로)"""
    shared = j != DOTS

    def mine(e: Event) -> bool:
        return e.dev == j and (shared or e.who == p)

    ons, offs = [], []
    for i, e in enumerate(ev):
        if not mine(e):
            continue
        if not e.on:
            offs.append(e.t)
            continue
        if e.user:
            k = POS if e.who == p else EXCL
        else:
            off = next((q for q in ev[i + 1:] if q.dev == j and not q.on and (shared or q.who == p)), None)
            quick = off is not None and off.t - e.t <= QUICK_OFF_S
            if quick and off.user and off.who == p:
                k = NEG
            elif not quick and not shared:
                k = POS
            else:
                k = EXCL
        ons.append((e.t, k))
    return ons, offs


def _anchor(C: list[Cycle], j: int, te: float) -> int:
    best = -1
    for c, cy in enumerate(C):
        if cy.t <= te and cy.ok[j]:
            best = c
    return best


def _clean(C: list[Cycle], j: int, ons, offs, t_end: float) -> np.ndarray:
    t = np.array([c.t for c in C], dtype=np.float64)
    ok = np.array([c.ok[j] for c in C], dtype=bool) & (t < t_end - HORIZON_S)
    for te, _ in ons:
        ok &= ~((te >= t) & (te <= t + HORIZON_S))
    for f in offs:
        ok &= ~((t >= f) & (t < f + AFTER_OFF_S))
    return ok


def seed_of(ride_id: str) -> int:
    return int.from_bytes(hashlib.sha256(ride_id.encode()).digest()[:8], "little")


def label(ride: Ride, rng: np.random.Generator | None = None) -> tuple[list[dict], list[tuple[str, int, int, int]]]:
    """→ (촘촘한 라벨 줄, 토큰 [(승객, seq, 장치, 라벨)] 차의 picks 순서)"""
    rng = rng if rng is not None else np.random.default_rng(seed_of(ride.ride_id))
    ev = sorted(ride.events, key=lambda e: e.t)  # 안정 정렬 (같은 시각은 기록 순, C++ stable_sort와 같음)
    rows, picks = [], []
    for p in sorted(ride.cycles):  # std::map 순서 (UTF-8 바이트 순 = 코드 포인트 순)
        C = ride.cycles[p]
        for j in range(3):
            ons, offs = _split(ride, p, j, ev)
            n = len(C)
            y = np.zeros(n, np.int8)
            w = np.zeros(n, np.float32)
            why = [""] * n
            t = np.array([c.t for c in C], dtype=np.float64)
            ok = np.array([c.ok[j] for c in C], dtype=bool)
            # 촘촘한 라벨
            clean = _clean(C, j, ons, offs, ride.t_end)
            for c in np.flatnonzero(clean):
                w[c], why[c] = 1.0, "clean"
            for te, k in ons:
                if k == NEG:
                    a = _anchor(C, j, te)
                    if a >= 0 and why[a] != "pos":
                        y[a], w[a], why[a] = 0, 1.0, "neg"
            for te, k in ons:
                if k == POS:
                    for c in np.flatnonzero(ok & (t <= te) & (t >= te - HORIZON_S)):
                        y[c], w[c], why[c] = 1, 1.0, "pos"
            # 토큰 (차와 같은 순서로 고름)
            used = np.zeros(n, bool)
            pos = -1
            for te, k in ons:
                if k == POS:
                    a = _anchor(C, j, te)
                    if a >= 0:
                        pos = a
            mine = []
            if pos >= 0:
                mine.append((p, C[pos].seq, j, 1))
                used[pos] = True
            neg = 0
            for te, k in reversed(ons):
                if neg >= NEG_PER_RIDE:
                    break
                if k == NEG:
                    a = _anchor(C, j, te)
                    if a >= 0 and not used[a]:
                        mine.append((p, C[a].seq, j, 0))
                        used[a] = True
                        neg += 1
            if neg < NEG_PER_RIDE:
                cand = np.flatnonzero(clean & ~used)
                if len(cand):
                    for c in rng.choice(cand, size=min(NEG_PER_RIDE - neg, len(cand)), replace=False):
                        mine.append((p, C[int(c)].seq, j, 0))
                        used[int(c)] = True
            picks += mine
            for c in range(n):
                rows.append({"ride_id": ride.ride_id, "passenger": p, "seq": C[c].seq, "t": C[c].t, "device": DEVICES[j],
                             "ok": bool(ok[c]), "y": int(y[c]), "w": float(w[c]), "why": why[c], "pick": bool(used[c])})
    picks.sort()
    return rows, picks


def candidates(ride: Ride) -> dict[tuple[str, int], dict]:
    """시험용: 승객·장치마다 양성 앵커 seq, 음성 사건 앵커 seq 목록(최근 것부터), clean 주기 seq 집합"""
    ev = sorted(ride.events, key=lambda e: e.t)
    out = {}
    for p, C in ride.cycles.items():
        for j in range(3):
            ons, offs = _split(ride, p, j, ev)
            pos = [C[a].seq for te, k in ons if k == POS for a in [_anchor(C, j, te)] if a >= 0]
            neg = [C[a].seq for te, k in reversed(ons) if k == NEG for a in [_anchor(C, j, te)] if a >= 0]
            clean = {C[c].seq for c in np.flatnonzero(_clean(C, j, ons, offs, ride.t_end))}
            out[(p, j)] = {"pos": pos[-1] if pos else None, "neg": neg, "clean": clean}
    return out


# ---------- 읽기 ----------
def from_ride_file(path: str | Path) -> Ride:
    from server.ridefile import RideFile
    with RideFile(path) as rf:
        ts = [d["t"] for d in rf.decision_rows() if d["t"] is not None]
        return parse(rf.ride_id, rf.ctx_rows(), max(ts) if ts else None)


def from_parquet(db, ride_id: str | None = None) -> list[Ride]:
    """B3 색인 (server.parquet_db.ParquetDB) → 주행마다 Ride. LAB 줄이 없는 주행(V1 모델, 옛 파일)은 뺀다"""
    where = "WHERE kind IN ('LAB_CYC', 'LAB_EV')" + (" AND ride_id = ?" if ride_id else "")
    ev = db.query(f"SELECT ride_id, sender, kind, value FROM events {where} ORDER BY ride_id, i",
                  [ride_id] if ride_id else []).to_pylist()
    ends = {r["ride_id"]: r["t_end"] for r in db.query(
        "SELECT ride_id, max(t) AS t_end FROM decisions GROUP BY ride_id").to_pylist()}
    by: dict[str, list[dict]] = {}
    for r in ev:
        by.setdefault(r["ride_id"], []).append(r)
    return [parse(rid, rows, ends.get(rid)) for rid, rows in sorted(by.items())]


def table(rides: list[Ride]) -> pa.Table:
    rows = []
    for r in rides:
        rows += label(r)[0]
    return pa.Table.from_pylist(rows, schema=SCHEMA)


def _summary(r: Ride) -> str:
    rows, picks = label(r)
    n = {k: sum(1 for x in rows if x["why"] == k) for k in ("pos", "neg", "clean")}
    return (f"{r.ride_id}: passengers {len(r.cycles)}, cycles {sum(len(c) for c in r.cycles.values())}, "
            f"events {len(r.events)}, rows pos {n['pos']} neg {n['neg']} clean {n['clean']}, "
            f"tokens {len(picks)} (pos {sum(k[3] for k in picks)})")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m server.reaction_labels", description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="*", type=Path, help="ride files (.sqlite)")
    ap.add_argument("--dir", help="Parquet index folder (default: DATABASE_URL parquet://)")
    ap.add_argument("--ride")
    ap.add_argument("--out", type=Path, help="write the dense labels as one Parquet file")
    a = ap.parse_args(argv)
    if a.files:
        rides = [from_ride_file(f) for f in a.files]
    else:
        import os
        from server.parquet_db import ParquetDB
        url = os.environ.get("DATABASE_URL", "")
        if not a.dir and not url.startswith("parquet:"):
            ap.error("give ride files, --dir, or DATABASE_URL=parquet:///DIR")
        rides = from_parquet(ParquetDB(a.dir) if a.dir else ParquetDB.from_url(url), a.ride)
    for r in rides:
        print(_summary(r))
    if not rides:
        print("no rides with LAB_CYC / LAB_EV (V3 response3 rides only)", file=sys.stderr)
    if a.out:
        if a.out.exists():
            sys.exit(f"{a.out} exists (outputs are never overwritten)")
        import pyarrow.parquet as pq
        pq.write_table(table(rides), a.out)
        print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
