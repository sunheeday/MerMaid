"""모델 release와 차의 배포 폴더 (ml/release.py, controller/bringup/deploy.sh). 차 대신 이 컴퓨터의 폴더(--local)에.

deploy.sh는 QNX에서 도는 그 셸 스크립트를 그대로 돌린다 (sh). 실제 Pi에서의 확인은 docs/architecture/CLOUD_PLAN.md C3a."""
import datetime
import json
import pathlib
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import release  # noqa: E402
import runs  # noqa: E402

DEPLOY = str(release.DEPLOY_SH)
V3, V1 = "v029", "v018"


def need(run):
    if not (runs.ROOT / run / "models" / "models.json").exists():
        pytest.skip(f"{run} not in this checkout")


def sh(*args, env=None):
    return subprocess.run(["sh", DEPLOY, *args], capture_output=True, text=True, env=env)


def ptr(mm, name):
    p = mm / "deploy" / name
    return p.read_text().strip() if p.exists() else None


def test_default_id_and_build(tmp_path):
    need(V3)
    rid = release.default_id(runs.ROOT / V3, datetime.date(2026, 12, 1))
    assert rid.startswith("20261201-") and rid.endswith("-v029") and release.ID_RE.match(rid)
    out = release.build(V3, tmp_path, "r1")
    rj = json.loads((out / "release.json").read_text())
    assert rj["release_id"] == "r1" and rj["model_run"] == V3 and rj["model_kind"] == "ctx_gru"
    paths = {e["path"] for e in rj["files"]}
    assert {"models/models.json", "models/weights.bin", "config/thresholds.json", "config/policy.json"} <= paths
    assert "config/imu_mount.json" not in paths, "mount is per car, not per model"
    th = json.loads((out / "config" / "thresholds.json").read_text())
    assert th["run"] == V3 and th["release"] == "r1" and th["kind"] == "response3"
    lines = (out / "FILES").read_text().splitlines()
    assert len(lines) == len(rj["files"]) and all(len(x.split(" ")) == 3 for x in lines)
    assert sh("verify", str(out)).returncode == 0
    with pytest.raises(SystemExit):
        release.build(V3, tmp_path, "r1")  # 덮어쓰지 않는다


def test_verify_catches_damage(tmp_path):
    need(V3)
    out = release.build(V3, tmp_path, "r1")
    w = out / "models" / "weights.bin"
    b = bytearray(w.read_bytes())
    b[100] ^= 1
    w.write_bytes(bytes(b))  # 크기는 같고 내용만 다름: sha256으로 잡는다
    r = sh("verify", str(out))
    assert r.returncode == 1 and "sha256 mismatch models/weights.bin" in r.stderr
    w.write_bytes(bytes(b[:-1]))
    assert "size mismatch" in sh("verify", str(out)).stderr


def test_push_switch_rollback(tmp_path):
    need(V3), need(V1)
    mm = tmp_path / "mermaid"
    assert release.push(V1, None, "", mm, "rel-v1") == 0
    assert ptr(mm, "CURRENT") == "rel-v1" and ptr(mm, "PREVIOUS") is None
    assert release.push(V3, None, "", mm, "rel-v3") == 0
    assert (ptr(mm, "CURRENT"), ptr(mm, "PREVIOUS")) == ("rel-v3", "rel-v1")
    assert not list((mm / "deploy" / "releases").glob("*.part"))
    assert sh("pick", str(mm)).stdout.strip() == "rel-v3"
    # 같은 id를 같은 내용으로 다시: 그대로 (CURRENT만 맞춤)
    assert release.push(V3, None, "", mm, "rel-v3") == 0
    assert (ptr(mm, "CURRENT"), ptr(mm, "PREVIOUS")) == ("rel-v3", "rel-v1")
    # 같은 id에 다른 내용: 거부, 놓인 것은 그대로
    assert release.push(V1, None, "", mm, "rel-v3") != 0
    assert json.loads((mm / "deploy/releases/rel-v3/release.json").read_text())["model_run"] == V3
    assert sh("rollback", str(mm)).returncode == 0
    assert (ptr(mm, "CURRENT"), ptr(mm, "PREVIOUS")) == ("rel-v1", "rel-v3")
    st = sh("status", str(mm)).stdout
    assert "CURRENT=rel-v1" in st and "release rel-v3" in st


def test_no_switch_during_a_ride(tmp_path):
    need(V3), need(V1)
    mm = tmp_path / "mermaid"
    release.push(V1, None, "", mm, "rel-v1")
    (mm / "logs" / "rides").mkdir(parents=True)
    (mm / "logs" / "rides" / "pi01-00002-001.open.sqlite").write_bytes(b"")
    assert release.push(V3, None, "", mm, "rel-v3") == 3
    assert ptr(mm, "CURRENT") == "rel-v1", "the ride keeps its model"
    assert (mm / "deploy/releases/rel-v3/release.json").exists(), "stored for the next start"
    assert sh("rollback", str(mm)).returncode == 1
    assert release.push(V3, None, "", mm, "rel-v3", force=True) == 0 and ptr(mm, "CURRENT") == "rel-v3"


def test_damaged_upload_is_removed(tmp_path):
    need(V3)
    mm = tmp_path / "mermaid"
    part = mm / "deploy" / "releases" / "bad.part"
    out = release.build(V3, tmp_path / "b", "bad")
    import shutil

    shutil.copytree(out, part)
    (part / "config" / "policy.json").write_text("{}")
    r = sh("install", str(mm), "bad")
    assert r.returncode == 1 and "failed verification" in r.stderr
    assert not part.exists() and ptr(mm, "CURRENT") is None


def test_pick_falls_back_to_previous(tmp_path):
    need(V3), need(V1)
    mm = tmp_path / "mermaid"
    release.push(V1, None, "", mm, "rel-v1")
    release.push(V3, None, "", mm, "rel-v3")
    (mm / "deploy/releases/rel-v3/models/models.json").unlink()
    r = sh("pick", str(mm))
    assert r.returncode == 0 and r.stdout.strip() == "rel-v1"
    assert "rel-v3 unusable, started rel-v1" in (mm / "deploy" / "fallback.log").read_text()
    (mm / "deploy/releases/rel-v1/config/thresholds.json").unlink()
    r = sh("pick", str(mm))
    assert r.returncode == 1 and r.stdout.strip() == ""
    assert sh("pick", str(tmp_path / "empty")).returncode == 1


def test_bad_ids_refused(tmp_path):
    for rid in ("../x", ".hidden", "a/b"):
        assert sh("install", str(tmp_path), rid).returncode == 1
    with pytest.raises(SystemExit):
        release.build(V3, tmp_path, "bad id")


def test_tar_has_no_mac_metadata(tmp_path):
    need(V3)
    import io
    import tarfile

    out = release.build(V3, tmp_path, "r1")
    names = tarfile.open(fileobj=io.BytesIO(release._tar(out))).getnames()
    assert "release.json" in names and "models/weights.bin" in names
    assert not any(n.startswith("._") or "/._" in n for n in names)


def test_publish_and_assign(tmp_path):
    """publish → releases/<id>/ (FILES 마지막), 같은 id 다른 내용 거부, assign은 previous를 남김"""
    need(V3), need(V1)
    to = release.DirTarget(tmp_path / "bucket")
    assert release.publish(V3, to, "rel-v3") == "rel-v3"
    base = tmp_path / "bucket" / "releases" / "rel-v3"
    assert sh("verify", str(base)).returncode == 0
    assert release.publish(V3, to, "rel-v3") == "rel-v3"  # 같은 내용: 그대로
    with pytest.raises(SystemExit):
        release.publish(V1, to, "rel-v3")
    with pytest.raises(SystemExit):
        release.assign(to, "nope", "pi01")  # 올리지 않은 release
    with pytest.raises(SystemExit):
        release.assign(to, "rel-v3", "../x")
    release.publish(V1, to, "rel-v1")
    a = release.assign(to, "rel-v1", "default")
    assert a["release_id"] == "rel-v1" and a["previous"] is None
    a = release.assign(to, "rel-v3", "default")
    assert (a["release_id"], a["previous"]) == ("rel-v3", "rel-v1")
    a = release.assign(to, "rel-v3", "default")  # 같은 것을 다시: previous 유지
    assert (a["release_id"], a["previous"]) == ("rel-v3", "rel-v1")
    text = (tmp_path / "bucket/releases/assign/default.json").read_text()
    assert '"release_id": "rel-v3"' in text.splitlines()[1], "one key per line for the car's sed"
    assert release.assigned(to, "pi01") is None
