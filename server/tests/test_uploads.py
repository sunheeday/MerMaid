"""차 → 저장소 직접 업로드 (docs/architecture/CLOUD_PLAN.md B2): POST /api/uploads → PUT → POST .../complete.

폴더 저장소는 서버 자신의 PUT, S3는 서명 URL (서명에 키·크기·sha256·덮어쓰기 금지). 실제 S3에서는 §11-7에서 한 번 확인."""
import base64
import hashlib
from urllib.parse import parse_qs, urlparse

import boto3
from botocore.config import Config
from fastapi.testclient import TestClient

from conftest import KEY, make_ride
from server.app import create_app
from server.storage import S3Storage
from test_storage import FakeS3

H = {"X-API-Key": KEY}


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def start(c, f, **over):
    body = {"ride_id": f.name[: -len(".sqlite")], "sha256": sha(f), "size": f.stat().st_size, **over}
    return c.post("/api/uploads", headers=H, json=body)


def send(c, f):
    """sync.sh가 하는 세 걸음 (폴더 저장소)"""
    r = start(c, f)
    if r.json().get("status") != "upload":
        return r
    u = r.json()
    assert u["auth"] is True and u["url"].startswith("/api/uploads/")
    assert c.put(u["url"], headers={**H, **u["headers"]}, content=f.read_bytes()).status_code == 200
    return c.post(f"/api/uploads/{f.name[:-7]}/complete", headers=H, json={"sha256": sha(f)})


def test_three_steps_then_exists_then_conflict(client, tmp_path):
    f = make_ride(tmp_path / "pi01-00001-001.sqlite")
    r = send(client, f)
    assert r.status_code == 201 and r.json()["status"] == "created" and r.json()["n_cycles"] == 2
    st = client.app.state.storage
    assert st.keys("rides/") == ["rides/pi01-00001-001.sqlite"] and st.keys("uploads/") == []
    assert st.local_path("rides/pi01-00001-001.sqlite").read_bytes() == f.read_bytes()
    r = start(client, f)
    assert r.status_code == 200 and r.json()["status"] == "exists"
    # complete를 두 번 (응답을 못 받고 다시 보냄): exists
    assert client.post("/api/uploads/pi01-00001-001/complete", headers=H, json={"sha256": sha(f)}).json()["status"] == "exists"
    make_ride(f, labels=((6.0, "phone-a", 5),))
    assert start(client, f).status_code == 409
    assert list((client.app.state.data / "incoming").iterdir()) == []


def test_bad_file_goes_to_quarantine(client, tmp_path):
    f = make_ride(tmp_path / "pi01-00001-002.sqlite", closed=None)  # 닫히지 않은 주행
    r = send(client, f)
    assert r.status_code == 422
    st = client.app.state.storage
    assert st.keys("uploads/") == [] and st.keys("rides/") == []
    assert st.keys("quarantine/") == [f"quarantine/pi01-00001-002-{sha(f)[:16]}.sqlite"]
    assert client.get("/api/rides", headers=H).json() == []


def test_refusals(client, tmp_path):
    f = make_ride(tmp_path / "pi01-00001-003.sqlite")
    assert start(client, f, ride_id="../x").status_code == 422
    assert start(client, f, sha256="zz").status_code == 422
    assert start(client, f, size=0).status_code == 422
    assert start(client, f, size=10 ** 12).status_code == 413
    assert client.post("/api/uploads", json={"ride_id": "pi01-00001-003"}).status_code == 401
    # PUT 없이 complete
    assert client.post("/api/uploads/pi01-00001-003/complete", headers=H, json={"sha256": sha(f)}).status_code == 404
    # PUT 내용이 sha256과 다름
    u = start(client, f).json()
    assert client.put(u["url"], headers=H, content=b"other").status_code == 422


def test_s3_presigned_put_signs_key_size_and_hash(tmp_path):
    """진짜 botocore로 서명만 (네트워크 없음): 차가 보낼 헤더가 서명에 들어 있는지"""
    cli = boto3.client("s3", region_name="ap-southeast-2", aws_access_key_id="AKIDTEST", aws_secret_access_key="x",
                       config=Config(signature_version="s3v4", request_checksum_calculation="when_required"))
    st = S3Storage("bkt", "mermaid", tmp_path / "c", client=cli)
    h = "ab" * 32
    s = st.presign_put("uploads/pi01-00001-001-abababababababab.sqlite", h, 1234)
    u = urlparse(s["url"])
    q = parse_qs(u.query)
    assert u.path == "/mermaid/uploads/pi01-00001-001-abababababababab.sqlite" or u.path.endswith(
        "/uploads/pi01-00001-001-abababababababab.sqlite")
    signed = q["X-Amz-SignedHeaders"][0].split(";")
    assert {"content-length", "x-amz-checksum-sha256", "if-none-match", "host"} <= set(signed), signed
    assert s["headers"]["x-amz-checksum-sha256"] == base64.b64encode(bytes.fromhex(h)).decode()
    assert "x-amz-sdk-checksum-algorithm" not in u.query.lower(), "no CRC32 the car cannot send"


def test_api_on_s3_returns_signed_url(tmp_path, monkeypatch):
    fake = FakeS3()
    fake.generate_presigned_url = lambda op, ExpiresIn, HttpMethod, Params: f"https://s3.example/{Params['Key']}?sig"
    real = S3Storage.__init__
    monkeypatch.setattr(S3Storage, "__init__", lambda self, b, p, c, client=None: real(self, b, p, c, client=fake))
    with TestClient(create_app(tmp_path / "data", KEY, storage_url="s3://bkt/mermaid")) as c:
        f = make_ride(tmp_path / "pi01-00001-001.sqlite")
        u = start(c, f).json()
        key = f"mermaid/uploads/pi01-00001-001-{sha(f)[:16]}.sqlite"
        assert u["auth"] is False and u["url"] == f"https://s3.example/{key}?sig"
        import io

        fake.put_object("bkt", key, io.BytesIO(f.read_bytes()))  # 차가 S3에 PUT한 것처럼
        r = c.post("/api/uploads/pi01-00001-001/complete", headers=H, json={"sha256": sha(f)})
        assert r.status_code == 201
        assert sorted(fake.objects) == ["mermaid/rides/pi01-00001-001.sqlite"]


def test_presigned_url_uses_the_regional_endpoint(tmp_path, monkeypatch):
    """전역 주소는 새 버킷에 307 (2026-12-03 AWS에서 확인): AWS_REGION이 있으면 지역 주소로 서명"""
    for k in ("AWS_ENDPOINT_URL", "AWS_ENDPOINT_URL_S3", "AWS_PROFILE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AWS_REGION", "ap-southeast-2")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDTEST")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    st = S3Storage("bkt", "", tmp_path / "c")
    u = urlparse(st.presign_put("uploads/x.sqlite", "ab" * 32, 10)["url"])
    assert u.netloc == "bkt.s3.ap-southeast-2.amazonaws.com" and u.path == "/uploads/x.sqlite"
    assert parse_qs(u.query)["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"], "conditional writes need SigV4"
