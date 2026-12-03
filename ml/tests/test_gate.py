"""게이트 (ml/personal/gate.py): 채택 규칙, 차의 C++ gbm3(controller/common/gbm3.cpp)와 같은 확률인지.

C++ 비교는 LightGBM을 붙여 빌드한 폴더가 있을 때만 (MM_BUILD_LGBM, 기본 build-lgbm):
  cmake -S controller -B build-lgbm -G Ninja -DMM_LIGHTGBM_LIB=<pip lightgbm>/lib/lib_lightgbm.dylib && cmake --build build-lgbm
"""
import os
import pathlib
import subprocess
import sys

import numpy as np
import pytest

ML = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ML / "personal"))
import gate as G  # noqa: E402

TOOL = pathlib.Path(os.environ.get("MM_BUILD_LGBM", str(ML.parent / "build-lgbm"))) / "gbm3_predict"


def fake_rows(n_rides=40, per=60, seed=0, signal=1.0):
    """장치마다 피처 0번(enabled 첫 칸)이 클수록 켤 확률이 높은 차. 주행 순서 = 번호"""
    rng = np.random.default_rng(seed)
    n = n_rides * per
    X = rng.normal(size=(n, G.NF)).astype(np.float32)
    X[rng.random(X.shape) < 0.05] = np.nan
    dev = np.tile(np.arange(3, dtype=np.int8), n // 3 + 1)[:n]
    f0 = np.nan_to_num(X[:, G.ENABLED[0]])
    y = (rng.random(n) < 1 / (1 + np.exp(-(signal * f0 - 1.5 + 0.3 * dev)))).astype(np.int8)
    ride = np.repeat([f"r{i:03d}" for i in range(n_rides)], per)
    return G.Rows(X, y, dev, ride, {f"r{i:03d}": float(i) for i in range(n_rides)})


@pytest.fixture(scope="module")
def base():
    return G.train_base(fake_rows(200, 60, seed=1, signal=0.2), rounds=40)


def test_keep_A_when_too_little(base):
    R = fake_rows(5)
    _, val, rep = G.gate(base, None, None, R, set())
    assert rep["picked"] == "A" and val is None and "new rides" in rep["why"]
    R = fake_rows(40)
    R.y[:] = 0
    R.y[:3] = 1
    _, _, rep = G.gate(base, None, None, R, set())
    assert rep["picked"] == "A" and "positive events" in rep["why"]
    _, _, rep = G.gate(base, None, None, fake_rows(40), set(R.ride))  # 새 주행 없음
    assert rep["picked"] == "A"


def test_learns_a_stronger_signal(base):
    """이 차는 베이스보다 신호가 강하다: 배우는 후보가 통과해야 하고, 검증은 가장 최근 20% 주행"""
    R = fake_rows(60, seed=2, signal=2.0)
    model, val, rep = G.gate(base, None, None, R, set())
    assert rep["picked"] != "A", rep
    assert rep["val_rides"] == [f"r{i:03d}" for i in range(48, 60)]
    assert set(np.unique(val.ride)) == set(rep["val_rides"])
    d = rep["cands"][rep["picked"]]
    assert d["accept"] and d["gain"] >= G.GAIN and d["boot_win"] >= G.BOOT_WIN
    th, info = G.thresholds(G.predict(model, val.X, val.dev), val, [0.5] * 3)
    assert all(0 < t < 1 for t in th.values())


def test_judge_rules():
    """규칙만: 이득 0.01, 가장 나쁜 헤드 −0.01, 0.002 안이면 덜 바꾸는 쪽"""
    R = fake_rows(30, seed=3, signal=2.0)
    yv = R.y.astype(float)
    base_p = 0.5 + 0.1 * (yv - 0.5) + np.random.default_rng(0).normal(0, 0.3, len(yv))
    better = base_p + 0.25 * (yv - 0.5)
    preds = {"A": base_p, "D": better, "C decay0.5": better + 1e-9, "B lr0.1": base_p - 0.3 * (yv - 0.5)}
    j = G.judge(preds, R)
    assert j["cands"]["D"]["accept"] and j["cands"]["C decay0.5"]["accept"] and not j["cands"]["B lr0.1"]["accept"]
    assert j["picked"] == "C decay0.5", "same gain: least change wins"


@pytest.mark.skipif(not TOOL.exists(), reason="build gbm3_predict first (see module docstring)")
def test_same_probabilities_as_car(base, tmp_path):
    md = tmp_path / "models"
    G.write_models(md, base)
    R = fake_rows(4, 50, seed=4)
    X = R.X.astype(np.float64)
    X[:, [i for i in range(G.NF) if i not in G.ENABLED]] = np.nan  # P3처럼 disabled 칸은 NaN
    (tmp_path / "X.bin").write_bytes(X.tobytes())
    out = subprocess.run([str(TOOL), str(md), str(tmp_path / "X.bin")], capture_output=True, text=True, check=True).stdout
    cpp = np.array([[float(v) for v in ln.split()] for ln in out.splitlines()])
    py = np.column_stack([G.predict(base, X.astype(np.float32), np.full(len(X), j, np.int8)) for j in range(3)])
    assert cpp.shape == (len(X), 3)
    assert np.abs(cpp - py).max() < 1e-6, np.abs(cpp - py).max()  # Python은 float32 입력
    py64 = np.column_stack([__import__("lightgbm").Booster(model_str=base).predict(
        np.hstack([X[:, G.ENABLED], np.full((len(X), 1), j)])) for j in range(3)])
    assert np.abs(cpp - py64).max() < 1e-12, "same float64 input: same numbers"
    # 입력 이름이 protocol에 없으면 거부
    import json

    m = json.loads((md / "models.json").read_text())
    m["inputs"][0] = "no_such_feature"
    (md / "models.json").write_text(json.dumps(m))
    r = subprocess.run([str(TOOL), str(md), str(tmp_path / "X.bin")], capture_output=True, text=True)
    assert r.returncode == 1 and "not in the protocol" in r.stderr
