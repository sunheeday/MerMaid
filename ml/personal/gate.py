"""그림 B의 Few-shot model → Gate: 차마다 LightGBM 후보를 만들고, 그 차의 최근 주행으로 검증해 하나를 고른다 (CLOUD_PLAN §11-5).

    python3 ml/personal/gate.py base --world v028 [--rows 600000] [--rounds 300]
        합성 world(반응 라벨)로 공용 베이스 → 새 run (kind models, models.json kind gbm3). 모든 차의 출발점이자 후보 D의 바탕
    python3 ml/personal/gate.py run --device pi01 --base vNNN (--rides DIR | --parquet DIR | --world-fleet v028 --vehicle 3 --upto N)
                                    [--current vNNN] [--previous vNNN] [--since vNNN]
        그 차의 주행 → 후보 A~E → 채택 규칙 → 새 run (kind models, gbm3 + 문턱 + gate.json/gate.md). 배포는 사람이:
        python3 ml/release.py publish vNNN --to s3://… → assign <id> --device pi01

모델 (gbm3): LightGBM 하나. 입력 = 차의 infer.x(52칸, protocol 순서) 중 enabled 49칸 + 장치 번호(0 fan, 1 ambient, 2 dots) = 50칸.
  장치마다 장치 칸만 바꿔 세 번 넣어 [P(fan), P(ambient), P(dots)] = 앞으로 5분 안에 그 장치를 켤 확률 (V3 response3와 같은 뜻).
라벨: 차는 server/reaction_labels.py의 촘촘한 라벨(w=1 줄), world는 world6의 Y/W. 같은 규칙이다.

후보 (2차 보고서 §3a~c + 2026-11-28에 정한 빈칸, 메모 v2-gate-decisions):
  A 현재 모델 (--current, 없으면 베이스)       B 이어 학습: A + 새 주행으로 트리 30개 (lr 0.05, 0.1)
  C 잎 다시 맞춤: A의 트리 모양 그대로, 새 주행으로 잎 값 (decay 0, 0.5)    D 베이스 + 그 차의 라벨 전부로 트리 60개 (lr 0.05)
  E 이전 모델 (--previous, 있을 때만)
  "새 주행" = --since run(앞 게이트)이 본 주행 목록에 없는 것. 없으면 전부.
검증: 새 주행 중 가장 최근 20% (최소 5개). B·C·D 학습에 쓰지 않는다 (다음 달 학습에 들어감).
채택: 헤드는 검증에 양성 사건이 5개 이상일 때만 센다. 센 헤드의 평균 ROC가 A보다 0.01 이상 높고, 어느 헤드도 A보다 0.01 넘게
  낮지 않고, 검증 주행을 다시 뽑은 bootstrap 200번 중 80% 이상에서 A를 이겨야 한다. 통과한 후보 중 이득이 가장 큰 것,
  0.002 안이면 덜 바꾸는 쪽 (A > C > E > B > D). 통과가 없거나, 새 주행이 5개 미만이거나, 누적 양성 사건이 10개 미만이면 A.
  "양성 사건" = 주행·승객·장치마다 양성 줄이 있으면 1 (차의 양성 토큰 수와 같음).
문턱: 고른 모델로 같은 검증 줄에서 장치마다 "거짓 자동 켜기가 시간당 fan 1.0 / ambient 0.5 / dots 0.25 이하인 가장 낮은 값"
  (0.01 간격, 10초 줄 = 10초). 양성 사건이 모자란 장치는 현재(또는 베이스) 문턱을 그대로 쓴다.
결과는 늘 새 run (덮어쓰지 않음). A를 고르면 모델 파일은 A 그대로이고 gate.json의 picked가 "A"다: 새 release가 필요 없다.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import pathlib
import sys
import time
from dataclasses import dataclass

import numpy as np

ML = pathlib.Path(__file__).resolve().parents[1]
REPO = ML.parent
sys.path.insert(0, str(ML))
sys.path.insert(0, str(ML / "train"))
sys.path.insert(0, str(REPO))
import common as C  # noqa: E402
import runs  # noqa: E402

HEADS = ("fan", "ambient", "dots")
FPH = (1.0, 0.5, 0.25)            # 장치별 거짓 자동 켜기 상한 (시간당), controller/config/thresholds.json V3 규칙과 같음
ROW_S = 10.0
ENABLED = [i for i, f in enumerate(C.FEATS) if f["enabled"]]
NF = len(C.FEATS)
MONO = [C.MONOTONE[i] for i in ENABLED] + [0]
PREFER = "ACEBD"                  # 이득이 비슷하면 덜 바꾸는 쪽
MIN_VAL_RIDES, VAL_FRAC = 5, 0.2
MIN_HEAD_EVENTS, MIN_CAR_EVENTS = 5, 10
GAIN, WORST, TIE, BOOT, BOOT_WIN = 0.01, -0.01, 0.002, 200, 0.8
B_ROUNDS, B_LR = 30, (0.05, 0.1)
C_DECAY = (0.0, 0.5)
D_ROUNDS, D_LR = 60, 0.05


# ----------------------------------------------------------------------------- 데이터
@dataclass
class Rows:
    """한 줄 = (주행, 승객, 주기, 장치). X는 protocol 52칸"""
    X: np.ndarray      # (n, 52) float32
    y: np.ndarray      # (n,) int8
    dev: np.ndarray    # (n,) int8
    ride: np.ndarray   # (n,) str: 주행(+승객) 단위
    order: dict        # ride → 정렬 키 (시간 순)

    def take(self, m):
        return Rows(self.X[m], self.y[m], self.dev[m], self.ride[m], self.order)

    def events(self, rides=None) -> np.ndarray:
        """장치별 양성 사건 수 (주행·승객·장치마다 양성 줄이 있으면 1)"""
        m = self.y == 1 if rides is None else (self.y == 1) & np.isin(self.ride, list(rides))
        out = np.zeros(3, int)
        for j in range(3):
            out[j] = len(np.unique(self.ride[m & (self.dev == j)]))
        return out


def stack(X52, dev):
    return np.hstack([X52[:, ENABLED], dev.reshape(-1, 1).astype(np.float32)]).astype(np.float32)


def world_rows(npz, vehicle=None, upto=None, max_rows=None, seed=0) -> Rows:
    """world6 npz (base 또는 fleet) → Rows. 이름으로 protocol 52칸에 맞춘다 (world에 없는 칸 = NaN)"""
    d = np.load(npz, allow_pickle=False)
    names = list(d["feature_names"])
    cols = [names.index(n) if n in names else -1 for n in C.NAMES]
    keep = np.ones(len(d["ride_id"]), bool)
    if vehicle is not None:
        keep &= d["vehicle_id"] == vehicle
    if upto is not None:
        keep &= d["trip_order"] <= upto
    idx = np.flatnonzero(keep)
    Xw, Y, W = d["X"][idx], d["Y"][idx], d["W"][idx]
    X = np.full((len(idx), NF), np.nan, np.float32)
    for i, c in enumerate(cols):
        if c >= 0:
            X[:, i] = Xw[:, c]
    rid = d["ride_id"][idx]
    order_src = d["trip_order"][idx] if "trip_order" in d.files else d["ride_order"][idx]
    order = {f"w{r}": float(o) for r, o in zip(rid, order_src)}
    Xs, ys, ds, rs = [], [], [], []
    for j in range(3):
        m = W[:, j] > 0
        Xs.append(X[m]); ys.append(Y[m, j]); ds.append(np.full(int(m.sum()), j, np.int8)); rs.append(rid[m])
    out = Rows(np.concatenate(Xs), np.concatenate(ys).astype(np.int8), np.concatenate(ds),
               np.array([f"w{r}" for r in np.concatenate(rs)]), order)
    if max_rows and len(out.y) > max_rows:
        out = out.take(np.sort(np.random.default_rng(seed).choice(len(out.y), max_rows, replace=False)))
    return out


def _ride_order(ride_id: str) -> float:
    dev, sess, n = ride_id.rsplit("-", 2)
    return int(sess) * 1000 + int(n)


def car_rows(rides) -> Rows:
    """server.reaction_labels.Ride 목록 + 주기별 입력 x → Rows. x는 (주행, seq, 승객=폰) 로 붙인다"""
    Xs, ys, ds, rs, order = [], [], [], [], {}
    for ride, xs in rides:
        from server import reaction_labels as rl

        dense, _ = rl.label(ride)
        for r in dense:
            if r["w"] <= 0:
                continue
            x = xs.get((r["seq"], r["passenger"]))
            if x is None:
                continue
            key = f"{ride.ride_id}/{r['passenger']}"
            Xs.append(x); ys.append(r["y"]); ds.append(rl.DEVICES.index(r["device"])); rs.append(key)
            order[key] = _ride_order(ride.ride_id)
    if not Xs:
        return Rows(np.zeros((0, NF), np.float32), np.zeros(0, np.int8), np.zeros(0, np.int8), np.zeros(0, str), {})
    return Rows(np.array(Xs, np.float32), np.array(ys, np.int8), np.array(ds, np.int8), np.array(rs), order)


def from_ride_files(folder) -> Rows:
    from server import reaction_labels as rl
    from server.ridefile import RideFile

    out = []
    for f in sorted(pathlib.Path(folder).glob("*.sqlite")):
        if f.name.endswith(".open.sqlite"):
            continue
        ride = rl.from_ride_file(f)
        if not ride.cycles:
            continue
        with RideFile(f) as rf:
            xs = {(r["seq"], r["phone"]): r["x"].astype(np.float32) for r in rf.infer_rows(with_x=True)}
        out.append((ride, xs))
    return car_rows(out)


def from_parquet(folder) -> Rows:
    from server import reaction_labels as rl
    from server.parquet_db import ParquetDB

    db = ParquetDB(folder)
    out = []
    for ride in rl.from_parquet(db):
        t = db.query("SELECT seq, phone, x FROM cycles WHERE ride_id = ?", [ride.ride_id]).to_pydict()
        xs = {(int(s), p): np.asarray(x, np.float32) for s, p, x in zip(t["seq"], t["phone"], t["x"])}
        out.append((ride, xs))
    return car_rows(out)


# ----------------------------------------------------------------------------- 모델
def params(n_rows, seed, lr=None):
    p = dict(C.PARAMS, seed=seed, num_threads=4, monotone_constraints=MONO)
    p["min_data_in_leaf"] = int(min(100, max(5, n_rows // 20)))
    if lr is not None:
        p["learning_rate"] = lr
    return p


def predict(model: str, X52, dev):
    import lightgbm as lgb

    return np.nan_to_num(lgb.Booster(model_str=model).predict(stack(X52, dev)), nan=0.0)


def boost(model: str, R: Rows, rounds, lr, seed=0) -> str:
    import lightgbm as lgb

    if len(R.y) == 0 or R.y.min() == R.y.max():
        return model
    m = lgb.train(params(len(R.y), seed, lr), lgb.Dataset(stack(R.X, R.dev), R.y), num_boost_round=rounds,
                  init_model=lgb.Booster(model_str=model))
    return m.model_to_string()


def refit(model: str, R: Rows, decay) -> str:
    import lightgbm as lgb

    if len(R.y) == 0 or R.y.min() == R.y.max():
        return model
    return lgb.Booster(model_str=model).refit(stack(R.X, R.dev), R.y, decay_rate=decay).model_to_string()


def train_base(R: Rows, rounds=300, seed=0) -> str:
    """합성 베이스: 그룹 드롭아웃 사본을 더해 학습 (ml/train과 같은 증강)"""
    import lightgbm as lgb

    rng = np.random.default_rng(seed)
    Xd = C.group_dropout(R.X, R.ride, rng)
    X = np.vstack([stack(R.X, R.dev), stack(Xd, R.dev)])
    y = np.concatenate([R.y, R.y])
    p = dict(C.PARAMS, seed=seed, num_threads=8, monotone_constraints=MONO)
    return lgb.train(p, lgb.Dataset(X, y), num_boost_round=rounds).model_to_string()


# ----------------------------------------------------------------------------- 채점과 채택
def _roc(y, p):
    from sklearn.metrics import roc_auc_score

    return float(roc_auc_score(y, p)) if 0 < y.mean() < 1 else None


def thresholds(p, R: Rows, fallback):
    """장치마다 거짓 자동 켜기/시간 ≤ FPH인 가장 낮은 문턱. 양성 사건이 모자라면 fallback"""
    ev = R.events()
    out, info = {}, {}
    for j in range(3):
        m = R.dev == j
        hours = m.sum() * ROW_S / 3600
        if ev[j] < MIN_HEAD_EVENTS or hours <= 0:
            out[j] = fallback[j]
            info[HEADS[j]] = {"from": "kept", "events": int(ev[j])}
            continue
        neg = p[m][R.y[m] == 0]
        th = next((t for t in np.round(np.arange(0.01, 1.0, 0.01), 2) if (neg >= t).sum() / hours <= FPH[j]), 0.99)
        out[j] = float(th)
        info[HEADS[j]] = {"from": "validation", "events": int(ev[j]), "false_per_hour": float((neg >= th).sum() / hours),
                          "recall_rows": float((p[m][R.y[m] == 1] >= th).mean()) if (R.y[m] == 1).any() else None}
    return out, info


def judge(preds: dict, val: Rows, seed=0) -> dict:
    """preds: 후보 → 검증 줄 확률. → 장치별 ROC, 이득, bootstrap, 통과 여부, 고른 후보"""
    ev = val.events()
    heads = [j for j in range(3) if ev[j] >= MIN_HEAD_EVENTS]
    out = {"val_events": {HEADS[j]: int(ev[j]) for j in range(3)}, "heads": [HEADS[j] for j in heads], "cands": {}}
    roc = {c: {j: _roc(val.y[val.dev == j], p[val.dev == j]) for j in range(3)} for c, p in preds.items()}
    heads = [j for j in heads if all(roc[c][j] is not None for c in preds)]
    out["heads"] = [HEADS[j] for j in heads]
    if not heads:
        out["picked"], out["why"] = "A", "no head with enough validation events"
        out["cands"] = {c: {"roc": {HEADS[j]: roc[c][j] for j in range(3)}} for c in preds}
        return out
    rides = np.unique(val.ride)
    rng = np.random.default_rng(seed)
    boots = [rng.choice(rides, len(rides), replace=True) for _ in range(BOOT)]
    by_ride = {r: np.flatnonzero(val.ride == r) for r in rides}
    boot_idx = [np.concatenate([by_ride[r] for r in b]) for b in boots]

    def mean_roc(p, idx):
        v = [_roc(val.y[idx][val.dev[idx] == j], p[idx][val.dev[idx] == j]) for j in heads]
        return None if any(x is None for x in v) else float(np.mean(v))

    a_boot = [mean_roc(preds["A"], i) for i in boot_idx]
    for c, p in preds.items():
        gains = [roc[c][j] - roc["A"][j] for j in heads]
        d = {"roc": {HEADS[j]: roc[c][j] for j in range(3)}, "gain": float(np.mean(gains)), "worst": float(min(gains))}
        if c != "A":
            wins = [(cb is not None and ab is not None and cb > ab) for cb, ab in zip((mean_roc(p, i) for i in boot_idx), a_boot)]
            d["boot_win"] = float(np.mean(wins))
            d["accept"] = bool(d["gain"] >= GAIN and d["worst"] >= WORST and d["boot_win"] >= BOOT_WIN)
        out["cands"][c] = d
    ok = [c for c, d in out["cands"].items() if d.get("accept")]
    if not ok:
        out["picked"], out["why"] = "A", "no candidate passed"
        return out
    best = max(out["cands"][c]["gain"] for c in ok)
    near = [c for c in ok if out["cands"][c]["gain"] >= best - TIE]
    out["picked"] = min(near, key=lambda c: (PREFER.index(c[0]), c))
    out["why"] = f"gain {out['cands'][out['picked']]['gain']:+.4f} (best {best:+.4f})"
    return out


def gate(base: str, cur: str | None, prev: str | None, R: Rows, seen: set, seed=0):
    """→ (고른 모델 문자열, 검증 Rows, 보고서)"""
    A = cur or base
    rides = sorted(set(R.ride), key=lambda r: (R.order[r], r))
    new = [r for r in rides if r not in seen]
    rep = {"rides": rides, "new_rides": len(new), "car_events": {HEADS[j]: int(e) for j, e in enumerate(R.events())}}
    n_val = max(MIN_VAL_RIDES, math.ceil(VAL_FRAC * len(new)))
    if len(new) < MIN_VAL_RIDES + 1:
        rep.update(picked="A", why=f"only {len(new)} new rides (need > {MIN_VAL_RIDES})")
        return A, None, rep
    if R.events().sum() < MIN_CAR_EVENTS:
        rep.update(picked="A", why=f"only {int(R.events().sum())} positive events on this car (need {MIN_CAR_EVENTS})")
        return A, None, rep
    val_r = new[-n_val:]
    is_val = np.isin(R.ride, val_r)
    val, train_new, train_all = R.take(is_val), R.take(np.isin(R.ride, new[:-n_val])), R.take(~is_val)
    rep.update(val_rides=val_r, train_new_rows=int(len(train_new.y)), train_all_rows=int(len(train_all.y)))
    cands = {"A": A}
    for lr in B_LR:
        cands[f"B lr{lr}"] = boost(A, train_new, B_ROUNDS, lr, seed)
    for dc in C_DECAY:
        cands[f"C decay{dc}"] = refit(A, train_new, dc)
    cands["D"] = boost(base, train_all, D_ROUNDS, D_LR, seed)
    if prev:
        cands["E"] = prev
    preds = {c: predict(m, val.X, val.dev) for c, m in cands.items()}
    j = judge(preds, val, seed)
    rep.update(j)
    return cands[j["picked"]], val, rep


# ----------------------------------------------------------------------------- run 쓰기
def model_text(run) -> str:
    m = json.loads((runs.resolve(run) / "models" / "models.json").read_text())
    if m.get("kind") != "gbm3":
        sys.exit(f"{runs.resolve(run).name} is not a gbm3 model (kind {m.get('kind')})")
    return (runs.resolve(run) / "models" / m["files"]["model"]).read_text()


def base_th(run) -> list:
    t = json.loads((runs.resolve(run) / "thresholds.json").read_text())["base_th"]
    return [float(t[str(j + 1)]) for j in range(3)]


def write_models(md: pathlib.Path, model: str) -> None:
    """P3가 읽는 models/ 폴더 (controller/common/gbm3.hpp)"""
    md.mkdir(parents=True)
    (md / "model.txt").write_text(model)
    sha = hashlib.sha256((md / "model.txt").read_bytes()).hexdigest()
    (md / "models.json").write_text(json.dumps({
        "kind": "gbm3", "feature_order_version": C.FO["version"], "n_features": NF, "heads": list(HEADS),
        "inputs": [C.NAMES[i] for i in ENABLED] + ["device"], "device_codes": {h: j for j, h in enumerate(HEADS)},
        "files": {"model": "model.txt"}, "sha256": {"model.txt": sha}}, indent=1) + "\n")


def write_run(kind_note: str, model: str, th: list, th_info: dict, inputs: dict, params_: dict, report: dict | None) -> pathlib.Path:
    out = runs.new("models", kind_note, inputs=inputs, params=params_)
    write_models(out / "models", model)
    (out / "thresholds.json").write_text(json.dumps({
        "placeholder": False, "kind": "response3", "feature_order_version": C.FO["version"], "source": kind_note,
        "rule": {str(j + 1): f"smallest threshold with false auto-ons per hour <= {FPH[j]} (head {HEADS[j]}, 10 s rows, grid 0.01)"
                 for j in range(3)},
        "base_th": {str(j + 1): th[j] for j in range(3)}, "fit": th_info}, indent=2) + "\n")
    if report is not None:
        (out / "gate.json").write_text(json.dumps(report, indent=1) + "\n")
        (out / "gate.md").write_text(report_md(report, out.name))
    return out


def report_md(r: dict, name: str) -> str:
    L = [f"# 게이트 {name}: {r.get('device', '')} → {r['picked']}", "", f"- 이유: {r.get('why', '')}",
         f"- 주행 {len(r['rides'])}개 (새 {r['new_rides']}), 차의 양성 사건 {r['car_events']}"]
    if "val_rides" in r:
        L += [f"- 검증 주행 {len(r['val_rides'])}개, 검증 양성 사건 {r['val_events']}, 센 헤드 {r['heads']}", "",
              "| 후보 | fan | ambient | dots | 평균 이득 | 가장 나쁜 헤드 | bootstrap 승률 | 통과 |", "|---|---|---|---|---|---|---|---|"]
        f = lambda v: "-" if v is None else f"{v:.3f}"
        for c, d in r["cands"].items():
            L.append(f"| {c} | " + " | ".join(f(d["roc"][h]) for h in HEADS) +
                     f" | {d.get('gain', 0):+.4f} | {d.get('worst', 0):+.4f} | {f(d.get('boot_win'))} | {'예' if d.get('accept') else ''} |")
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 ml/personal/gate.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("base")
    b.add_argument("--world", required=True, help="world run (base.npz) e.g. v028")
    b.add_argument("--rows", type=int, default=600_000)
    b.add_argument("--rounds", type=int, default=300)
    r = sub.add_parser("run")
    r.add_argument("--device", required=True)
    r.add_argument("--base", required=True, help="gbm3 base run")
    src = r.add_mutually_exclusive_group(required=True)
    src.add_argument("--rides", help="folder of ride files (*.sqlite)")
    src.add_argument("--parquet", help="B3 Parquet index folder")
    src.add_argument("--world-fleet", help="world run with fleet.npz: a simulated car (with --vehicle, --upto)")
    r.add_argument("--vehicle", type=int)
    r.add_argument("--upto", type=int, help="fleet: trips with trip_order <= this (the car's history so far)")
    r.add_argument("--current", help="gbm3 run the car runs now (default: the base)")
    r.add_argument("--previous", help="gbm3 run the car ran before (candidate E)")
    r.add_argument("--since", help="previous gate run: its rides are not 'new'")
    r.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)
    t0 = time.time()
    if a.cmd == "base":
        w = runs.resolve(a.world)
        R = world_rows(w / "base.npz", max_rows=a.rows)
        persons = np.unique(R.ride)
        rng = np.random.default_rng(0)
        hold = set(rng.choice(persons, max(1, len(persons) // 10), replace=False))
        held = np.isin(R.ride, list(hold))
        model = train_base(R.take(~held), a.rounds)
        V = R.take(held)
        th, info = thresholds(predict(model, V.X, V.dev), V, [0.5, 0.5, 0.5])
        roc = {HEADS[j]: _roc(V.y[V.dev == j], predict(model, V.X[V.dev == j], V.dev[V.dev == j])) for j in range(3)}
        out = write_run(f"gbm3 shared base (few-shot LightGBM, 49 inputs + device) on world {w.name} base.npz",
                        model, th, info, {"world": w / "base.npz"},
                        {"rows": int(len(R.y)), "rounds": a.rounds, "heldout_rides": int(held.sum()), "heldout_roc": roc}, None)
        print(f"{out.name}: base, held-out ROC {roc}, thresholds {th} ({time.time() - t0:.0f}s)")
        return 0
    base = model_text(a.base)
    cur = model_text(a.current) if a.current else None
    prev = model_text(a.previous) if a.previous else None
    if a.rides:
        R, src_in = from_ride_files(a.rides), {"rides": a.rides}
    elif a.parquet:
        R, src_in = from_parquet(a.parquet), {"parquet": a.parquet}
    else:
        if a.vehicle is None:
            sys.exit("--world-fleet needs --vehicle")
        R = world_rows(runs.resolve(a.world_fleet) / "fleet.npz", vehicle=a.vehicle, upto=a.upto)
        src_in = {"world_fleet": runs.resolve(a.world_fleet) / "fleet.npz"}
    seen = set(json.loads((runs.resolve(a.since) / "gate.json").read_text())["rides"]) if a.since else set()
    model, val, rep = gate(base, cur, prev, R, seen, a.seed)
    rep["device"] = a.device
    fallback = base_th(a.current or a.base)
    if val is not None and rep["picked"] != "A":
        th, info = thresholds(predict(model, val.X, val.dev), val, fallback)
    else:
        th, info = fallback, {"from": "kept (A)"}
    inputs = {"base": runs.resolve(a.base), **src_in}
    for k in ("current", "previous", "since"):
        if getattr(a, k):
            inputs[k] = runs.resolve(getattr(a, k))
    out = write_run(f"gate {a.device}: picked {rep['picked']} ({rep.get('why', '')})", model, th, info, inputs,
                    {"vehicle": a.vehicle, "upto": a.upto, "seed": a.seed}, rep)
    print((out / "gate.md").read_text())
    print(f"{out.name} ({time.time() - t0:.0f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
