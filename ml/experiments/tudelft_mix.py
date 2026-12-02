"""합성 데이터(v017)에 TU Delft 실제 사람 MISC 행을 섞어 학습하면 달라지나 (v018과 같은 학습 설정)

    python3 ml/experiments/tudelft_mix.py ml/data/raw/ATDOMS.mat [--data v017] [--models v018]

TU Delft 행: ml/verify/tudelft_replay.py와 같은 변환 (17명 x 조건 4개, 앞뒤 0.3 Hz 사인 → 50 km/h 가상 주행 → C++ featurize).
  라벨 = 다음 300초 안 실제 MISC 보고의 최대 >= k. 승객 피처는 MSSQ·민감도, 나머지 없는 피처는 NaN (학습의 그룹 드롭아웃과 같은 모양).
비교 (사람 단위로 나눠서, 학습에 쓴 사람은 시험에 안 씀):
  1. TU Delft 사람 5묶음 교차: A 합성만(train.fit_all), B 합성 + 나머지 TU Delft 사람 → 빠진 TU Delft 사람에서 ROC/PR-AUC.
     참고로 저장된 v018 모델, oman_score 피처만
  2. 합성 사람 1묶음(GroupKFold 5의 0번): A 합성만, B 합성 + TU Delft 전부 → 합성 시험 사람에서 (섞어도 나빠지지 않나)
결과: 새 버전 폴더 ml/out/runs/vNNN/ (kind experiment): report.json, report.md, tudelft_rows.npz
"""
import argparse
import json
import pathlib
import sys
import tempfile
import time

import lightgbm as lgb
import numpy as np
import scipy.io as sio
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.model_selection import GroupKFold

ML = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ML))
sys.path.insert(0, str(ML / "train"))
sys.path.insert(0, str(ML / "verify"))
import common as C  # noqa: E402
import oman  # noqa: E402
import runs  # noqa: E402
import trip as tripio  # noqa: E402
import tudelft_replay as TR  # noqa: E402
from train import fit_all, predict  # noqa: E402


def tudelft_rows(mat, v0_kmh=50.0, seed=0):
    A = sio.loadmat(mat, squeeze_me=True, struct_as_record=False)["ATDOMS"]
    X, Y, person, ride, t_all, fut_all = [], [], [], [], [], []
    with tempfile.TemporaryDirectory() as td:
        for pi, p in enumerate(A._fieldnames):
            mssq = float(getattr(A, p).MSSQ.Score)
            for c, amp in TR.AMPS.items():
                seg, tr, yr = TR.session(getattr(getattr(A, p), c))
                n = int((tr[-1] + 10) * TR.FS)
                acc = TR.stimulus(seg, n, amp)
                rng = np.random.default_rng([seed, pi, int(c[1])])
                path = pathlib.Path(td) / "trip.bin"
                tripio.write_trip(path, TR.make_trip(acc, v0_kmh / 3.6, rng))
                t, Xv = tripio.featurize(path, pathlib.Path(td) / "features.bin")
                Xs = tripio.full_vector(Xv, mssq, float(oman.sensitivity(mssq)), np.nan, 0.0)
                win = lambda tt: yr[(tr > tt) & (tr <= tt + 300)]
                fut = np.array([np.nanmax(w) if tt + 300 <= tr[-1] and np.isfinite(w := win(tt)).any() else np.nan
                                for tt in t])
                v = np.isfinite(fut)
                X.append(Xs[v]); t_all.append(t[v]); fut_all.append(fut[v])
                Y.append(np.column_stack([(fut[v] >= k) for k in C.K]).astype(np.float32))
                person.append(np.full(int(v.sum()), 10000 + pi)); ride.append(np.full(int(v.sum()), 100000 + pi * 10 + int(c[1])))
    cat = np.concatenate
    return {"X": cat(X), "y": cat(Y), "person_id": cat(person), "ride_id": cat(ride), "t": cat(t_all), "future_max": cat(fut_all)}


def aucs(Y, P):
    out = {}
    for j, k in enumerate(C.K):
        y = Y[:, j]
        out[k] = (float(roc_auc_score(y, P[:, j])), float(average_precision_score(y, P[:, j]))) if 0 < y.mean() < 1 else None
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mat")
    ap.add_argument("--data", default="v017")
    ap.add_argument("--models", default="v018")
    ap.add_argument("--note", default="")
    a = ap.parse_args()
    t0 = time.time()
    data_path = runs.resolve(a.data) / "dataset.npz"
    d = C.load(data_path)
    X, Y, person, ride = d["X"], d["y"].astype(np.float32), d["person_id"], d["ride_id"]
    T = tudelft_rows(a.mat)
    out = runs.new("experiment", a.note or "synthetic v017 + TU Delft real-person MISC rows, same training as v018",
                   inputs={"dataset": data_path, "tudelft": a.mat, "models": runs.resolve(a.models)})
    np.savez_compressed(out / "tudelft_rows.npz", **T)
    print(f"TU Delft rows {len(T['X'])}, persons {len(np.unique(T['person_id']))}", flush=True)
    saved = {k: lgb.Booster(model_file=str(runs.resolve(a.models) / "models" / f"model_{k}.txt")) for k in C.K}
    oi = C.NAMES.index("oman_score")

    # 1. 빠진 TU Delft 사람에서
    PA, PB, PS, YT = [], [], [], []
    rngA = np.random.default_rng(0)
    mA, _ = fit_all(X, Y, person, ride, rngA)  # 합성만 (TU Delft를 안 보므로 묶음마다 같다)
    for f, (tr, te) in enumerate(GroupKFold(5).split(T["X"], groups=T["person_id"])):
        rng = np.random.default_rng(0)
        mB, _ = fit_all(np.vstack([X, T["X"][tr]]), np.vstack([Y, T["y"][tr]]),
                        np.r_[person, T["person_id"][tr]], np.r_[ride, T["ride_id"][tr]], rng)
        PA.append(predict(mA, T["X"][te])); PB.append(predict(mB, T["X"][te]))
        PS.append(C.monotone_fix(np.column_stack([saved[k].predict(T["X"][te]) for k in C.K]))); YT.append(T["y"][te])
        print(f"tudelft fold {f} done {time.time() - t0:.0f}s", flush=True)
    YT = np.vstack(YT)
    om = np.concatenate([T["X"][te][:, oi] for _, te in GroupKFold(5).split(T["X"], groups=T["person_id"])])
    r1 = {"synthetic only (retrained)": aucs(YT, np.vstack(PA)), "synthetic + TU Delft": aucs(YT, np.vstack(PB)),
          f"saved {runs.resolve(a.models).name}": aucs(YT, np.vstack(PS)), "oman_score only": aucs(YT, np.column_stack([om] * 5))}

    # 2. 합성 시험 사람에서
    tr, te = next(iter(GroupKFold(5).split(X, groups=person)))
    mA2, _ = fit_all(X[tr], Y[tr], person[tr], ride[tr], np.random.default_rng(0))
    mB2, _ = fit_all(np.vstack([X[tr], T["X"]]), np.vstack([Y[tr], T["y"]]), np.r_[person[tr], T["person_id"]],
                     np.r_[ride[tr], T["ride_id"]], np.random.default_rng(0))
    r2 = {"synthetic only": aucs(Y[te], predict(mA2, X[te])), "synthetic + TU Delft": aucs(Y[te], predict(mB2, X[te]))}

    n_syn, n_td = len(X), len(T["X"])
    rep = {"rows": {"synthetic": n_syn, "tudelft": n_td, "tudelft_share": n_td / (n_syn + n_td),
                    "tudelft_persons": int(len(np.unique(T["person_id"]))), "synthetic_persons": int(len(np.unique(person)))},
           "tudelft_heldout_persons": r1, "synthetic_test_persons": r2, "seconds": round(time.time() - t0, 1)}
    (out / "report.json").write_text(json.dumps(rep, indent=1))
    L = [f"# 합성 + TU Delft 섞어 학습 ({out.name})", "",
         f"행: 합성 {n_syn:,} + TU Delft {n_td:,} (실제 사람 {rep['rows']['tudelft_persons']}명) = TU Delft {100 * rep['rows']['tudelft_share']:.1f}%", ""]
    for title, r in (("빠진 TU Delft 사람 (5묶음 교차)", r1), ("합성 시험 사람 (GroupKFold 0번)", r2)):
        L += [f"## {title}: ROC-AUC / PR-AUC", "", "| k | " + " | ".join(r) + " |", "|---|" + "---|" * len(r)]
        for k in C.K:
            L.append(f"| {k} | " + " | ".join("-" if r[n][k] is None else f"{r[n][k][0]:.3f} / {r[n][k][1]:.3f}" for n in r) + " |")
        L.append("")
    (out / "report.md").write_text("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
