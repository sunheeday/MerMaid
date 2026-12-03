"""MerMaid 로그 서버 (docs/controller/DATA_LOGGING.md §9). 차의 P7이 남긴 주행 파일을 받아 보관하고, 색인·10초 기록·원본 구간을 돌려준다.

실행 (저장소 루트에서):
  MERMAID_API_KEY=… uvicorn server.app:app --host 0.0.0.0 --port 8080
환경 변수 (.env.example을 .env로 복사해 채운다. docker compose는 compose.yaml 참고):
  MERMAID_API_KEY   필수. 모든 /api 요청의 X-API-Key 헤더 (/api/health 제외)
  MERMAID_DATA      로컬 작업 폴더 (기본 server/data): incoming/ (받는 중), 기본 저장소와 DB, S3 캐시
  DATABASE_URL      중앙 색인 (기본 sqlite:///MERMAID_DATA/mermaid.db, server/db.py). parquet:///DIR이면 Parquet + DuckDB (그림 B)
  STORAGE_URL       주행 파일 저장소 (기본 file://MERMAID_DATA, s3://bucket/prefix도 됨, server/storage.py)
  MERMAID_MAX_UPLOAD_MB  업로드 최대 크기 (기본 1024)
  차 → 저장소 직접 업로드: POST /api/uploads → PUT (S3 서명 URL) → POST /api/uploads/{ride_id}/complete (아래 B2)
  MERMAID_ORIGIN_SECRET  있으면 모든 요청(/api/health 빼고)에 X-Origin-Verify 헤더가 이 값이어야 한다. CloudFront만 이 헤더를
                         붙이므로 다른 CloudFront나 직접 접속으로 EC2에 오는 요청을 막는다 (infra/aws). 없으면 검사 안 함
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from fastapi import Body, Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse

from .db import RideExists, default_url, open_db
from .ridefile import RIDE_ID, RideFile, RideFileError
from .storage import Storage, open_storage, ride_key

SHA256 = re.compile(r"^[0-9a-f]{64}$")
CHUNK = 1 << 20


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _nan_to_none(a: np.ndarray) -> list:
    return [[None if not np.isfinite(v) else float(v) for v in row] for row in a.tolist()] if a.size else []


def create_app(data_dir: str | Path | None = None, api_key: str | None = None, max_upload_mb: float | None = None,
               database_url: str | None = None, storage_url: str | None = None,
               origin_secret: str | None = None) -> FastAPI:
    data = Path(data_dir or os.environ.get("MERMAID_DATA") or Path(__file__).resolve().parent / "data")
    key = api_key if api_key is not None else os.environ.get("MERMAID_API_KEY", "")
    if not key:
        raise RuntimeError("MERMAID_API_KEY is not set")
    max_bytes = int((max_upload_mb or float(os.environ.get("MERMAID_MAX_UPLOAD_MB", "1024"))) * 1048576)
    incoming = data / "incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    db = open_db(database_url or os.environ.get("DATABASE_URL") or default_url(data))
    store: Storage = open_storage(storage_url or os.environ.get("STORAGE_URL"), data, os.environ.get("MERMAID_CACHE"))
    store.check()

    @asynccontextmanager
    async def lifespan(_app):
        yield
        db.dispose()

    app = FastAPI(title="MerMaid log server", version="1", lifespan=lifespan)
    origin = origin_secret if origin_secret is not None else os.environ.get("MERMAID_ORIGIN_SECRET", "")

    if origin:
        @app.middleware("http")
        async def from_our_cdn_only(request, call_next):
            # /api/health는 컨테이너 상태 검사(127.0.0.1)용으로 열어 둔다 (주행 수만 알려 줌).
            # 보낸 쪽 IP로 판단하지 않는다: --proxy-headers라 X-Forwarded-For를 누구나 꾸밀 수 있다
            got = request.headers.get("x-origin-verify", "")
            if request.url.path != "/api/health" and not hmac.compare_digest(got.encode(), origin.encode()):
                return JSONResponse({"detail": "not through the MerMaid CDN"}, status_code=403)
            return await call_next(request)
    app.state.db = db
    app.state.data = data
    app.state.storage = store

    def auth(x_api_key: str | None = Header(default=None)):
        if not x_api_key or not hmac.compare_digest(x_api_key.encode(), key.encode()):
            raise HTTPException(401, "missing or wrong X-API-Key")

    def ride_or_404(ride_id: str) -> dict:
        r = db.ride(ride_id) if RIDE_ID.match(ride_id) else None
        if r is None:
            raise HTTPException(404, f"no ride {ride_id}")
        return r

    def ride_path(ride_id: str) -> Path:
        return store.local_path(ride_key(ride_id))

    def exists_or_conflict(ride_id: str, have_sha: str, sha256: str) -> JSONResponse:
        if have_sha == sha256:
            return JSONResponse({"ride_id": ride_id, "status": "exists"}, status_code=200)
        raise HTTPException(409, f"{ride_id} already stored with a different sha256")

    @app.get("/api/health")
    def health():
        return {"ok": True, "rides": db.count()}

    def ingest(ride_id: str, part: Path, sha256: str, size: int) -> JSONResponse:
        """받은 파일(part, sha256 확인 끝) → 검증 → 저장소 rides/ → 색인. 201 created / 200 exists, 아니면 HTTPException"""
        have = db.ride(ride_id)
        if have is not None:
            return exists_or_conflict(ride_id, have["sha256"], sha256)
        try:
            with RideFile(part) as rf:
                rf.validate(ride_id)
        except RideFileError as e:
            raise HTTPException(422, str(e)) from e
        # 저장소에 먼저 쓰고(같은 키가 있으면 쓰지 않음) 색인을 넣는다. 서버가 여러 개여도 먼저 쓴 쪽만 남는다
        created = store.put_new(ride_key(ride_id), part, sha256)
        if not created:
            stored = store.sha256(ride_key(ride_id))
            if stored != sha256:
                raise HTTPException(409, f"{ride_id} already stored with a different sha256")
            # 같은 내용이 저장소에만 있다 (색인 전에 멈췄거나 동시에 올림): 색인만 넣는다
        try:
            with RideFile(part) as rf:
                db.insert_ride(rf, sha256, size, _now())
        except RideExists:
            have = db.ride(ride_id)
            if have is None:
                raise
            return exists_or_conflict(ride_id, have["sha256"], sha256)
        except Exception:
            if created:
                store.delete(ride_key(ride_id))
            raise
        r = db.ride(ride_id)
        return JSONResponse({"status": "created", **r}, status_code=201)

    def receive(src, part: Path, sha256: str) -> int:
        """src(read 가능한 것)를 part에 쓰며 크기 제한과 sha256 확인. 크기를 돌려준다"""
        h, size = hashlib.sha256(), 0
        with open(part, "wb") as out:
            while chunk := src.read(CHUNK):
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(413, f"file larger than {max_bytes // 1048576} MB")
                h.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if h.hexdigest() != sha256:
            raise HTTPException(422, f"sha256 mismatch (got {h.hexdigest()})")
        return size

    def check_id_sha(ride_id: str, sha256: str) -> str:
        if not RIDE_ID.match(ride_id):
            raise HTTPException(422, f"bad ride_id {ride_id!r}")
        sha256 = sha256.strip().lower()
        if not SHA256.match(sha256):
            raise HTTPException(422, "sha256 must be 64 hex digits")
        return sha256

    @app.post("/api/rides", dependencies=[Depends(auth)])
    def upload(file: UploadFile = File(...), sha256: str = Form(...)):
        name = Path(file.filename or "").name
        if not name.endswith(".sqlite") or not RIDE_ID.match(name[: -len(".sqlite")]):
            raise HTTPException(422, f"file name must be <ride_id>.sqlite, got {name!r}")
        ride_id = name[: -len(".sqlite")]
        sha256 = check_id_sha(ride_id, sha256)
        part = incoming / f"{uuid.uuid4().hex}.part"
        try:
            size = receive(file.file, part, sha256)
            return ingest(ride_id, part, sha256, size)
        finally:
            part.unlink(missing_ok=True)

    # ---- 차 → 저장소 직접 업로드 (docs/architecture/CLOUD_PLAN.md B2, 그림의 "Log upload" 차 → S3) ----
    # 1. POST /api/uploads {ride_id, sha256, size} → 이미 있으면 200 exists / 409. 아니면 {"status": "upload", url, headers}
    #    S3면 서명 PUT URL(키·크기·sha256·덮어쓰기 금지가 서명에 들어감). 폴더 저장소면 이 서버의 PUT (X-API-Key 필요, "auth": true)
    # 2. 차가 url에 PUT (headers 그대로)
    # 3. POST /api/uploads/{ride_id}/complete {sha256} → 서버가 저장소에서 읽어 POST /api/rides와 같은 검증·색인.
    #    201 created / 200 exists. 422(검증 실패)·409(다른 내용)는 파일을 quarantine/으로 옮긴다
    def upload_key(ride_id: str, sha256: str) -> str:
        return f"uploads/{ride_id}-{sha256[:16]}.sqlite"

    def as_text(d: dict) -> PlainTextResponse:
        """차의 셸 스크립트(controller/bringup/sync.sh)가 jq 없이 읽게: 한 줄에 "<이름> <값>", 헤더는 "header <이름>: <값>" """
        lines = [f"status {d['status']}", f"auth {int(bool(d['auth']))}", f"url {d['url']}"]
        lines += [f"header {k}: {v}" for k, v in d["headers"].items()]
        return PlainTextResponse("\n".join(lines) + "\n")

    @app.post("/api/uploads", dependencies=[Depends(auth)])
    def upload_start(body: dict = Body(...), format: str = "json"):
        ride_id = str(body.get("ride_id", ""))
        sha256 = check_id_sha(ride_id, str(body.get("sha256", "")))
        try:
            size = int(body.get("size", 0))
        except (TypeError, ValueError):
            raise HTTPException(422, "size must be an integer") from None
        if size <= 0:
            raise HTTPException(422, "size must be > 0")
        if size > max_bytes:
            raise HTTPException(413, f"file larger than {max_bytes // 1048576} MB")
        have = db.ride(ride_id)
        if have is not None:
            return exists_or_conflict(ride_id, have["sha256"], sha256)
        signed = store.presign_put(upload_key(ride_id, sha256), sha256, size)
        if signed is None:
            d = {"status": "upload", "url": f"/api/uploads/{ride_id}/data?sha256={sha256}", "auth": True,
                 "headers": {"Content-Type": "application/vnd.sqlite3"}}
        else:
            d = {"status": "upload", "auth": False, **signed}
        return as_text(d) if format == "sh" else d

    @app.put("/api/uploads/{ride_id}/data", dependencies=[Depends(auth)])
    async def upload_data(ride_id: str, request: Request, sha256: str = Query(...)):
        """저장소가 서명 URL을 못 줄 때(폴더 저장소) 차가 여기로 PUT"""
        sha256 = check_id_sha(ride_id, sha256)
        part = incoming / f"{uuid.uuid4().hex}.part"
        try:
            h, size = hashlib.sha256(), 0
            with open(part, "wb") as out:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > max_bytes:
                        raise HTTPException(413, f"file larger than {max_bytes // 1048576} MB")
                    h.update(chunk)
                    out.write(chunk)
            if h.hexdigest() != sha256:
                raise HTTPException(422, f"sha256 mismatch (got {h.hexdigest()})")
            key = upload_key(ride_id, sha256)
            store.delete(key)  # 같은 내용을 다시 보냄
            store.put_new(key, part, sha256)
            return {"status": "stored", "size": size}
        finally:
            part.unlink(missing_ok=True)

    @app.post("/api/uploads/{ride_id}/complete", dependencies=[Depends(auth)])
    def upload_complete(ride_id: str, body: dict = Body(...)):
        sha256 = check_id_sha(ride_id, str(body.get("sha256", "")))
        key = upload_key(ride_id, sha256)
        try:
            src = store.local_path(key)
        except FileNotFoundError:
            have = db.ride(ride_id)
            if have is not None:  # 앞의 complete가 끝냈다 (응답만 못 받음)
                return exists_or_conflict(ride_id, have["sha256"], sha256)
            raise HTTPException(404, f"no upload for {ride_id} with that sha256 (PUT it first)") from None
        part = incoming / f"{uuid.uuid4().hex}.part"
        try:
            with open(src, "rb") as f:
                size = receive(f, part, sha256)
            try:
                res = ingest(ride_id, part, sha256, size)
            except HTTPException as e:
                if e.status_code in (409, 422):
                    store.put_new(f"quarantine/{ride_id}-{sha256[:16]}.sqlite", part, sha256)
                    store.delete(key)
                raise
            store.delete(key)
            return res
        finally:
            part.unlink(missing_ok=True)

    @app.get("/api/rides", dependencies=[Depends(auth)])
    def list_rides(device: str | None = None, since: str | None = None, has_labels: bool | None = None):
        keep = ("ride_id", "device_id", "wall_start", "received_at", "duration_s", "n_samples", "n_cycles", "n_labels",
                "phones", "closed_reason", "health")
        return [{k: r[k] for k in keep} for r in db.rides(device, since, has_labels)]

    @app.get("/api/rides/{ride_id}", dependencies=[Depends(auth)])
    def get_ride(ride_id: str):
        r = ride_or_404(ride_id)
        with RideFile(ride_path(ride_id)) as rf:
            r["meta"] = rf.meta
        return r

    @app.get("/api/rides/{ride_id}/cycles", dependencies=[Depends(auth)])
    def get_cycles(ride_id: str):
        ride_or_404(ride_id)
        return db.cycles(ride_id)

    @app.get("/api/rides/{ride_id}/samples", dependencies=[Depends(auth)])
    def get_samples(ride_id: str, from_: float = Query(0.0, alias="from", ge=0), to: float | None = None,
                    cols: str | None = None):
        ride_or_404(ride_id)
        with RideFile(ride_path(ride_id)) as rf:
            try:
                s = rf.samples(from_, to, [c for c in cols.split(",") if c] if cols else None)
            except ValueError as e:
                raise HTTPException(422, str(e)) from e
        return {"hz": s["hz"], "columns": s["columns"], "t": s["t"].tolist(), "data": _nan_to_none(s["data"]),
                "hold": s["hold"]}

    @app.get("/api/rides/{ride_id}/file", dependencies=[Depends(auth)])
    def get_file(ride_id: str):
        ride_or_404(ride_id)
        return FileResponse(ride_path(ride_id), media_type="application/vnd.sqlite3",
                            filename=f"{ride_id}.sqlite")

    return app


def __getattr__(name: str):
    # uvicorn server.app:app 이 처음 app을 찾을 때 만든다 (import만으로는 MERMAID_API_KEY가 필요 없게)
    if name == "app":
        a = create_app()
        globals()["app"] = a
        return a
    raise AttributeError(name)
