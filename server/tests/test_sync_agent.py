"""차의 sync.sh (controller/bringup/sync.sh)를 진짜 HTTP로 끝까지: 업로드(B2 세 걸음) + 모델 폴링(§11-2).

로그 서버(uvicorn, 폴더 저장소)와 "CloudFront" 대신 release 폴더를 내주는 HTTP 서버를 이 컴퓨터에 띄우고,
가짜 차 폴더(<MM>/state, logs, deploy)에서 Mac sh로 돌린다. 실제 S3·CloudFront는 CLOUD_PLAN §11-7에서 한 번."""
import functools
import http.server
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest
import uvicorn

from conftest import KEY, REPO, make_ride
from server.app import create_app

sys.path.insert(0, str(REPO / "ml"))
import release  # noqa: E402
import runs  # noqa: E402

SYNC = str(REPO / "controller" / "bringup" / "sync.sh")
V3, V1 = "v029", "v018"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def servers(tmp_path):
    if shutil.which("curl") is None:
        pytest.skip("curl not installed")
    api_port, cdn_port = free_port(), free_port()
    app = create_app(tmp_path / "server", KEY)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=api_port, log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    bucket = tmp_path / "bucket"
    bucket.mkdir()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(bucket))
    http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
    cdn = http.server.ThreadingHTTPServer(("127.0.0.1", cdn_port), handler)
    threading.Thread(target=cdn.serve_forever, daemon=True).start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield app, f"http://127.0.0.1:{api_port}", f"http://127.0.0.1:{cdn_port}", bucket
    srv.should_exit = True
    cdn.shutdown()


def car(tmp_path, api, cdn, device="pi01"):
    mm = tmp_path / "mermaid"
    (mm / "state").mkdir(parents=True)
    (mm / "logs" / "rides").mkdir(parents=True)
    (mm / "state" / "sync.conf").write_text(f"API={api}\nCDN={cdn}\nDEVICE_ID={device}\n")
    (mm / "state" / "api.key").write_text(KEY + "\n")
    return mm


def sync(mm, cmd="once"):
    return subprocess.run(["sh", SYNC, cmd, str(mm)], capture_output=True, text=True, timeout=120)


def ptr(mm, name):
    p = mm / "deploy" / name
    return p.read_text().strip() if p.exists() else None


def test_upload_rides(servers, tmp_path):
    app, api, cdn, _ = servers
    mm = car(tmp_path, api, cdn)
    rides = mm / "logs" / "rides"
    make_ride(rides / "pi01-00001-001.sqlite")
    make_ride(rides / "pi01-00001-002.sqlite", closed=None)  # 서버가 거부 (닫히지 않음) → .rejected
    (rides / "pi01-00002-001.open.sqlite").write_bytes(b"riding")  # 주행 중: 건드리지 않음
    r = sync(mm, "upload")
    assert r.returncode == 1, r.stderr  # 하나 거부
    assert (rides / "pi01-00001-001.uploaded").exists()
    assert (rides / "pi01-00001-002.rejected").exists() and not (rides / "pi01-00001-002.uploaded").exists()
    assert not (rides / "pi01-00002-001.open.uploaded").exists()
    assert [x["ride_id"] for x in app.state.db.rides()] == ["pi01-00001-001"]
    assert app.state.storage.keys("quarantine/")[0].startswith("quarantine/pi01-00001-002-")
    log = (mm / "deploy" / "sync.log").read_text()
    assert "upload pi01-00001-001: ok 201" in log and "refused 422" in log
    # 다시 돌려도 아무것도 다시 보내지 않음
    r = sync(mm, "upload")
    assert r.returncode == 0 and "nothing to upload" in r.stderr
    # 서버에는 있는데 차가 .uploaded를 못 만든 경우: exists로 끝
    (rides / "pi01-00001-001.uploaded").unlink()
    assert sync(mm, "upload").returncode == 0 and (rides / "pi01-00001-001.uploaded").exists()
    assert "already on the server" in (mm / "deploy" / "sync.log").read_text()


def test_poll_install_defer_and_rollback(servers, tmp_path):
    if not all((runs.ROOT / v / "models" / "models.json").exists() for v in (V3, V1)):
        pytest.skip("runs not in this checkout")
    _, api, cdn, bucket = servers
    mm = car(tmp_path, api, cdn)
    to = release.DirTarget(bucket)
    assert sync(mm, "poll").returncode == 0 and ptr(mm, "CURRENT") is None  # 배정 없음
    release.publish(V1, to, "rel-v1")
    release.publish(V3, to, "rel-v3")
    release.assign(to, "rel-v1", "default")
    r = sync(mm, "poll")
    assert r.returncode == 0, r.stderr
    assert ptr(mm, "CURRENT") == "rel-v1"
    # 이 차만 rel-v3, 주행 중이면 받아 두기만
    release.assign(to, "rel-v3", "pi01")
    (mm / "logs" / "rides" / "pi01-00003-001.open.sqlite").write_bytes(b"")
    assert sync(mm, "poll").returncode == 0
    assert ptr(mm, "CURRENT") == "rel-v1" and (mm / "deploy/releases/rel-v3/FILES").exists()
    assert "ride in progress" in (mm / "deploy" / "sync.log").read_text()
    (mm / "logs" / "rides" / "pi01-00003-001.open.sqlite").unlink()
    assert sync(mm, "poll").returncode == 0
    assert (ptr(mm, "CURRENT"), ptr(mm, "PREVIOUS")) == ("rel-v3", "rel-v1")
    assert sync(mm, "poll").returncode == 0 and "is current" in sync(mm, "poll").stderr
    # 되돌리기 = 이전 release를 다시 배정: 다시 받지 않고 바꾸기만
    release.assign(to, "rel-v1", "pi01")
    assert sync(mm, "poll").returncode == 0
    assert (ptr(mm, "CURRENT"), ptr(mm, "PREVIOUS")) == ("rel-v1", "rel-v3")
    # 망가진 파일을 내주면 설치하지 않음
    release.publish(V3, to, "rel-bad")
    (bucket / "releases/rel-bad/config/policy.json").write_text("{}")
    release.assign(to, "rel-bad", "pi01")
    assert sync(mm, "poll").returncode == 1
    assert ptr(mm, "CURRENT") == "rel-v1" and not (mm / "deploy/releases/rel-bad").exists()


def test_once_needs_config_and_one_at_a_time(servers, tmp_path):
    _, api, cdn, _ = servers
    mm = car(tmp_path, api, cdn)
    (mm / "state" / "sync.conf").unlink()
    assert sync(mm).returncode == 2
    (mm / "state" / "sync.conf").write_text(f"API={api}\nCDN={cdn}\n")
    (mm / "deploy").mkdir(exist_ok=True)
    holder = subprocess.Popen(["sleep", "30"])
    try:
        (mm / "deploy" / "sync.pid").write_text(str(holder.pid))
        r = sync(mm)
        assert r.returncode == 0 and "another sync is running" in r.stderr
    finally:
        holder.kill()
        holder.wait()  # 좀비도 kill -0에 살아 있는 것으로 보인다
    r = sync(mm)
    assert r.returncode == 0, r.stderr
    assert not (mm / "deploy" / "sync.pid").exists() and not list((mm / "deploy").glob(".sync.*"))
