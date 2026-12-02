"""반응 라벨 빌더 (server/reaction_labels.py): 손으로 만든 주행의 라벨, 주행 파일·Parquet 색인에서 같은 결과,
차의 C++ 라벨러(controller/tools/ctx_label_replay)와 같은 토큰인지 무작위 주행 300개로.

C++ 비교는 빌드 폴더에 ctx_label_replay가 있을 때만 (cmake --build build --target ctx_label_replay, MM_BUILD로 다른 폴더).
무작위 음성(clean에서 고름)은 차가 std::shuffle이라 같은 주기일 수 없다. 개수와 'clean 후보 안'인지만 본다.
"""
import json
import os
import sqlite3
import subprocess

import numpy as np
import pytest

from conftest import REPO, make_ride
from server import reaction_labels as rl
from server.parquet_db import ParquetDB
from server.ridefile import RideFile

REPLAY = os.path.join(os.environ.get("MM_BUILD", str(REPO / "build")), "ctx_label_replay")


def cyc(p, seq, t, ok=(1, 1, 1)):
    return {"kind": "LAB_CYC", "sender": p, "value": json.dumps({"seq": seq, "t": t, "ok": list(ok)})}


def ev(who, t, dev, on, user):
    return {"kind": "LAB_EV", "sender": who, "value": json.dumps({"t": t, "dev": dev, "on": int(on), "user": int(user)})}


def by(rows, p, dev):
    return {r["seq"]: r for r in rows if r["passenger"] == p and r["device"] == rl.DEVICES[dev]}


def test_rules_one_passenger():
    """fan을 직접 켬 → 앞 5분 양성. dots 자동 켜짐을 10초 만에 끔 → 음성. ambient는 아무 일 없음 → clean"""
    rows = []
    for s in range(120):  # 0 … 1190초
        t = 10.0 * s
        # 자격은 그 주기의 결정·그 뒤 OVR보다 먼저 기록: fan은 600 주기 뒤에 켜고 700 주기 뒤에 끔, dots는 400 주기가 켜고 410 뒤에 끔
        ok = (int(t <= 600 or t > 700), 1, int(not (400 < t <= 410)))
        rows.append(cyc("pa", s, t, ok))
        if t == 600:
            rows.append(ev("pa", t, rl.FAN, True, True))  # 사람이 켬 (OVR은 마지막 주기 t)
        if t == 700:
            rows.append(ev("pa", t, rl.FAN, False, True))
        if t == 400:
            rows.append(ev("pa", t, rl.DOTS, True, False))  # 정책이 켬
        if t == 410:
            rows.append(ev("pa", t, rl.DOTS, False, True))  # 10초 만에 끔
    r = rl.parse("pi01-00001-001", rows)
    assert r.t_end == 1190.0
    dense, picks = rl.label(r)
    fan = by(dense, "pa", rl.FAN)
    assert [s for s, x in fan.items() if x["why"] == "pos"] == list(range(30, 61))  # 300 ≤ t ≤ 600
    assert all(fan[s]["y"] == 1 and fan[s]["w"] == 1 for s in range(30, 61))
    assert fan[61]["w"] == 0 and fan[69]["w"] == 0  # 켜져 있어 자격 없음
    assert fan[70]["w"] == 0 and fan[81]["w"] == 0 and fan[82]["why"] == "clean"  # 끈 뒤 120초 (700 ≤ t < 820)
    assert fan[88]["why"] == "clean" and fan[89]["w"] == 0  # 주행 끝 300초 전보다 앞 (t < 890)
    dots = by(dense, "pa", rl.DOTS)
    assert dots[40]["why"] == "neg" and dots[40]["y"] == 0  # 켜기 직전 주기 (같은 시각 = 그 주기의 결정)
    assert dots[10]["w"] == 0 and dots[9]["why"] == "clean"  # 켜기 앞 300초는 음성 후보가 아님
    amb = by(dense, "pa", rl.AMBIENT)
    assert {x["why"] for s, x in amb.items() if s < 89} == {"clean"}
    assert ("pa", 60, rl.FAN, 1) in picks and ("pa", 40, rl.DOTS, 0) in picks
    assert sum(1 for k in picks if k[2] == rl.DOTS) == 2 and sum(1 for k in picks if k[2] == rl.AMBIENT) == 2
    assert all(x["pick"] == ((x["passenger"], x["seq"], rl.DEVICES.index(x["device"]), x["y"]) in picks) for x in dense)
    assert rl.label(r)[1] == picks  # ride_id로 시드를 정해 다시 돌려도 같음


def test_shared_device_and_auto():
    """공용 fan을 pb가 켜면 pa에게는 양성도 음성 후보도 아님. 공용 자동 켜짐을 둔 것은 누구의 양성도 아님. 내 dots 자동을 둠 → 양성"""
    rows = []
    for s in range(100):
        t = 10.0 * s
        for p in ("pa", "pb"):
            rows.append(cyc(p, s, t))
        if t == 500:
            rows.append(ev("pb", t, rl.FAN, True, True))
            rows.append(ev("", t, rl.AMBIENT, True, False))
            rows.append(ev("pa", t, rl.DOTS, True, False))
    r = rl.parse("x-1-1", rows)
    dense, picks = rl.label(r)
    fa, fb = by(dense, "pa", rl.FAN), by(dense, "pb", rl.FAN)
    assert fb[50]["why"] == "pos" and fb[20]["why"] == "pos" and fb[19]["why"] == "clean"
    assert fa[50]["w"] == 0 and fa[20]["w"] == 0 and fa[19]["why"] == "clean"
    assert not any(k[3] for k in picks if k[2] == rl.AMBIENT)
    assert ("pa", 50, rl.DOTS, 1) in picks and not any(k[3] for k in picks if k[0] == "pb" and k[2] == rl.DOTS)


def test_ride_file_and_parquet(tmp_path):
    """주행 파일의 ctx 줄 → 같은 라벨. Parquet 색인(B3)에서 읽어도 같음. LAB 줄이 없는 주행은 빠짐"""
    f = make_ride(tmp_path / "pi01-00001-001.sqlite", cycles=3)
    g = make_ride(tmp_path / "pi01-00001-002.sqlite", cycles=3)
    con = sqlite3.connect(f)
    ns = 2_000_000_000
    for i, row in enumerate([cyc("phone-a", 0, 9.99), cyc("phone-a", 1, 19.99), ev("phone-a", 19.99, 2, True, True),
                             cyc("phone-a", 2, 29.99, (1, 1, 0))]):
        con.execute("INSERT INTO ctx VALUES (?, ?, ?, ?, ?)", (ns + i, 1.0 + i, row["sender"], row["kind"], row["value"]))
    con.commit()
    con.close()
    a = rl.from_ride_file(f)
    assert a.t_end == pytest.approx(29.99) and len(a.cycles["phone-a"]) == 3 and len(a.events) == 1
    db = ParquetDB(tmp_path / "pq")
    for x in (f, g):
        with RideFile(x) as rf:
            db.insert_ride(rf, "0" * 64, x.stat().st_size, "2026-12-01T00:00:00Z")
    got = rl.from_parquet(db)
    assert [r.ride_id for r in got] == ["pi01-00001-001"]
    assert got[0] == a
    assert rl.label(got[0]) == rl.label(a)
    assert rl.label(a)[1] == [("phone-a", 1, 2, 1)]
    out = tmp_path / "labels.parquet"
    assert rl.main(["--dir", str(tmp_path / "pq"), "--out", str(out)]) == 0
    import pyarrow.parquet as pq
    t = pq.read_table(out)
    assert t.schema == rl.SCHEMA and t.num_rows == 9
    with pytest.raises(SystemExit):
        rl.main(["--dir", str(tmp_path / "pq"), "--out", str(out)])  # 덮어쓰지 않음


def random_ride(rng, k):
    """P4처럼: 주기마다 승객의 자격, 자동 명령은 그 주기의 t, 사람 조작은 마지막 주기의 t. 같은 시각 사건이 자주 겹치게"""
    ps = [f"p{i}" for i in range(rng.integers(1, 4))]
    n = int(rng.integers(20, 160))
    on = {}  # (장치, 주인) → 켜짐
    rows = []
    for s in range(n):
        t = 10.0 * s + 0.01 * int(rng.integers(0, 3))
        for p in ps:
            ok = [int(not on.get((0, ""), False) and rng.random() < 0.9), int(not on.get((1, ""), False) and rng.random() < 0.7),
                  int(not on.get((2, p), False) and rng.random() < 0.6)]
            rows.append(cyc(p, s, t, ok))
        for _ in range(int(rng.integers(0, 3)) if rng.random() < 0.3 else 0):
            dev = int(rng.integers(0, 3))
            p = ps[int(rng.integers(0, len(ps)))]
            key = (dev, p if dev == 2 else "")
            want = not on.get(key, False)
            user = rng.random() < 0.5
            if rng.random() < 0.1:
                want = not want  # 이미 켜진 것을 또 켬 같은 이상한 줄도
            on[key] = want
            who = p if (user or dev == 2) else ""
            rows.append(ev(who, t, dev, want, user))
    return rl.parse(f"r{k}-00001-001", rows, t_end=10.0 * (n - 1) + float(rng.integers(0, 3)) if rng.random() < 0.5 else None)


def replay(ride, seed=7):
    lines = []
    for p in ride.cycles:  # 원래 기록 순서는 주기별이지만 라벨러는 승객별로 모으므로 순서 무관
        for c in ride.cycles[p]:
            lines.append(f"LAB_CYC\t{p}\t" + json.dumps({"seq": c.seq, "t": c.t, "ok": [int(x) for x in c.ok]}))
    for e in ride.events:
        lines.append(f"LAB_EV\t{e.who}\t" + json.dumps({"t": e.t, "dev": e.dev, "on": int(e.on), "user": int(e.user)}))
    lines.append("END\t\t" + json.dumps({"t": ride.t_end}))
    out = subprocess.run([REPLAY, str(seed)], input="\n".join(lines) + "\n", capture_output=True, text=True, check=True).stdout
    return [(p, int(s), int(d), int(lab)) for p, s, d, lab in (ln.split("\t") for ln in out.splitlines())]


@pytest.mark.skipif(not os.path.exists(REPLAY), reason="build ctx_label_replay first")
def test_same_tokens_as_car():
    rng = np.random.default_rng(20261201)
    n_pos = n_neg_ev = n_clean = 0
    for k in range(300):
        ride = random_ride(rng, k)
        cpp = replay(ride)
        py = rl.label(ride)[1]
        cand = rl.candidates(ride)
        for (p, j), c in cand.items():
            mine_c = sorted(x for x in cpp if x[0] == p and x[2] == j)
            mine_p = sorted(x for x in py if x[0] == p and x[2] == j)
            assert [x for x in mine_c if x[3]] == [x for x in mine_p if x[3]], (k, p, j)  # 양성: 똑같이
            assert len(mine_c) == len(mine_p), (k, p, j, mine_c, mine_p)
            det = list(dict.fromkeys(s for s in c["neg"] if s != c["pos"]))[:rl.NEG_PER_RIDE]
            neg_c = {x[1] for x in mine_c if not x[3]}
            assert set(det) <= neg_c, (k, p, j)  # 음성 사건(자동 켜짐을 바로 끔): 똑같이
            assert neg_c - set(det) <= c["clean"], (k, p, j)  # 나머지는 같은 clean 후보에서
            n_pos += sum(x[3] for x in mine_c)
            n_neg_ev += len(det)
            n_clean += len(neg_c) - len(det)
    assert n_pos > 50 and n_neg_ev > 10 and n_clean > 200, (n_pos, n_neg_ev, n_clean)  # 시험이 모든 갈래를 지났는지
