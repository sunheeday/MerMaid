"""모델 run → release 폴더 → 차의 배포 폴더 (docs/architecture/CLOUD_PLAN.md C2·C3의 PoC판).

    python3 ml/release.py build v029 [--id ID] [--out DIR]          release 폴더만 만든다 (기본 출력: 임시 폴더, 경로 출력)
    python3 ml/release.py push v029 [--host qnxuser@192.168.2.2] [--home /data/home/qnxuser/mermaid] [--force]
    python3 ml/release.py push v029 --local DIR                      SSH 대신 이 컴퓨터의 <DIR> (시험용)
    python3 ml/release.py status|rollback [--host … | --local DIR]
    python3 ml/release.py publish v029 --to s3://BUCKET [--id ID]     release를 S3 releases/<id>/에 (CloudFront /releases/*로 차가 받음)
    python3 ml/release.py assign ID --device pi01|default --to s3://BUCKET   차(또는 모든 차)에 그 release를 배정
    python3 ml/release.py assigned --device pi01 --to s3://BUCKET     지금 배정 보기
    (--to DIR이면 S3 대신 이 컴퓨터의 폴더: 시험과 로컬 HTTP 서버용. S3는 AWS_PROFILE 등 boto3 기본 자격 증명)

release 폴더 (한 번 놓으면 바뀌지 않는다. 같은 id로 다른 내용을 놓으려 하면 차가 거부):
    release.json   {release_id, model_run, model_kind, feature_order_version, created, git, files: [{path, sha256, size}]}
    FILES          "<sha256> <size> <path>" 줄 (차의 셸 스크립트 controller/bringup/deploy.sh가 읽는다)
    models/        run의 models/ 전부 (P3 --models)
    config/        thresholds.json (run의 문턱 + "run"), policy.json (controller/config) — P4·P7 --config
release id 기본값: <YYYYMMDD>-<호스트>-<vNNN> (CLOUD_PLAN D-12). 주행 파일의 model_version이 이 id가 된다
(P3가 .../releases/<id>/models 경로에서 뽑는다).

push: release를 tar로 <home>/deploy/releases/<id>.part에 풀고, deploy.sh install을 차에서 돌린다 (스크립트는 SSH로 흘려 보내므로
차의 저장소가 옛 것이어도 된다). 차가 주행 중이면 release는 놓지만 CURRENT는 바꾸지 않는다 (종료 코드 3, --force면 바꿈).
장치의 IMU 장착값(imu_mount.json)은 차마다 다른 하드웨어 값이라 release에 넣지 않는다.

publish·assign (docs/architecture/CLOUD_PLAN.md §11-1, 그림의 S3 → Inference "Model polling"):
    releases/<id>/...                 release 폴더 그대로. FILES를 마지막에 올린다 (FILES가 있으면 다 올라간 것).
                                      같은 id에 FILES가 다르면 거부. Cache-Control 1년 (바뀌지 않으므로)
    releases/assign/<device>.json     {"release_id", "previous", "assigned"}. 차의 sync.sh가 CloudFront로 읽는다
                                      (<device>.json이 없으면 default.json). Cache-Control max-age=60
되돌리기 = 이전 id를 다시 assign (assigned가 previous를 보여 줌).
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import io
import json
import pathlib
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import runs  # noqa: E402

REPO = runs.REPO
DEPLOY_SH = REPO / "controller" / "bringup" / "deploy.sh"
POLICY = REPO / "controller" / "config" / "policy.json"
DEFAULT_HOST = "qnxuser@192.168.2.2"
DEFAULT_HOME = "/data/home/qnxuser/mermaid"
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
DEVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
IMMUTABLE = "public, max-age=31536000, immutable"
POINTER = "max-age=60"


def _sha(p: pathlib.Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def default_id(run: pathlib.Path, today: datetime.date | None = None) -> str:
    host = re.sub(r"[^a-z0-9]+", "-", socket.gethostname().split(".")[0].lower()).strip("-")[:20] or "host"
    return f"{(today or datetime.date.today()):%Y%m%d}-{host}-{run.name}"


def build(v, out_root: pathlib.Path, release_id: str | None = None, note: str = "") -> pathlib.Path:
    """run → <out_root>/<id>/ (release.json, FILES, models/, config/)"""
    run = runs.resolve(v)
    models, th = run / "models", run / "thresholds.json"
    if not (models / "models.json").exists() or not th.exists():
        sys.exit(f"{run.name}: models/models.json or thresholds.json missing")
    rid = release_id or default_id(run)
    if not ID_RE.match(rid):
        sys.exit(f"bad release id {rid!r}")
    fo_now = json.loads((REPO / "protocol" / "feature_order.json").read_text())["version"]
    fo_run = runs.meta(run).get("feature_order_version", fo_now)
    if fo_run != fo_now:
        sys.exit(f"{run.name} was trained on feature_order v{fo_run}, the controller uses v{fo_now}")
    out = out_root / rid
    if out.exists():
        sys.exit(f"{out} exists (releases are never overwritten)")
    (out / "config").mkdir(parents=True)
    shutil.copytree(models, out / "models")
    t = json.loads(th.read_text())
    t["run"] = run.name
    t["release"] = rid
    (out / "config" / "thresholds.json").write_text(json.dumps(t, indent=2) + "\n")
    shutil.copy(POLICY, out / "config" / "policy.json")
    files = sorted(p for p in out.rglob("*") if p.is_file())
    entries = [{"path": p.relative_to(out).as_posix(), "sha256": _sha(p), "size": p.stat().st_size} for p in files]
    for e in entries:
        if " " in e["path"]:
            sys.exit(f"file name with a space: {e['path']}")
    (out / "FILES").write_text("".join(f"{e['sha256']} {e['size']} {e['path']}\n" for e in entries))
    (out / "release.json").write_text(json.dumps({
        "release_id": rid, "model_run": run.name, "model_kind": runs.model_kind(run),
        "feature_order_version": fo_now, "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "git": runs._git(), "note": note, "files": entries}, indent=1) + "\n")
    return out


def _tar(src: pathlib.Path) -> bytes:
    """macOS 확장 속성 없이 (QNX tar가 경고하지 않게)"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for p in sorted(src.rglob("*")):
            ti = tf.gettarinfo(str(p), p.relative_to(src).as_posix())
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = ""
            if p.is_file():
                with open(p, "rb") as f:
                    tf.addfile(ti, f)
            else:
                tf.addfile(ti)
    return buf.getvalue()


def _deploy(args: list[str], host: str | None, local: pathlib.Path | None, force: bool) -> subprocess.CompletedProcess:
    """deploy.sh를 차(또는 local)에서 돌린다"""
    env_force = "FORCE=1 " if force else ""
    if local is not None:
        return subprocess.run(["sh", str(DEPLOY_SH), *args], env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                                                                    **({"FORCE": "1"} if force else {})},
                              capture_output=True, text=True)
    cmd = f"{env_force}sh -s -- " + " ".join(shlex.quote(a) for a in args)
    return subprocess.run(["ssh", "-o", "ConnectTimeout=10", host, cmd], input=DEPLOY_SH.read_bytes(),
                          capture_output=True)


def _text(r) -> str:
    out = r.stdout.decode() if isinstance(r.stdout, bytes) else r.stdout
    err = r.stderr.decode() if isinstance(r.stderr, bytes) else r.stderr
    return (out + err).strip()


def push(v, host: str | None, home: str, local: pathlib.Path | None = None, release_id: str | None = None,
         force: bool = False, note: str = "") -> int:
    with tempfile.TemporaryDirectory() as tmp:
        rel = build(v, pathlib.Path(tmp), release_id, note)
        rid = rel.name
        mm = str(local.resolve()) if local is not None else home
        part = f"{mm}/deploy/releases/{rid}.part"
        if local is not None:
            dest = pathlib.Path(part)
            shutil.rmtree(dest, ignore_errors=True)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(rel, dest)
        else:
            q = shlex.quote(part)
            r = subprocess.run(["ssh", "-o", "ConnectTimeout=10", host,
                                f"rm -rf {q} && mkdir -p {q} && tar xf - -C {q}"], input=_tar(rel), capture_output=True)
            if r.returncode:
                print(_text(r), file=sys.stderr)
                return r.returncode
        r = _deploy(["install", mm, rid], host, local, force)
        print(_text(r))
        print(f"release {rid} ({runs.resolve(v).name}) -> {host or ''}{':' if host else ''}{mm}/deploy")
        return r.returncode


class DirTarget:
    """--to DIR: S3 대신 폴더 (키 = 상대 경로)"""

    def __init__(self, root: pathlib.Path):
        self.root = root

    def get(self, key: str) -> bytes | None:
        p = self.root / key
        return p.read_bytes() if p.is_file() else None

    def put(self, key: str, data: bytes, cache: str, ctype: str) -> None:
        p = self.root / key
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.parent / f".{p.name}.tmp"
        tmp.write_bytes(data)
        tmp.replace(p)


class S3Target:
    def __init__(self, bucket: str, prefix: str = "", client=None):
        if client is None:
            import boto3

            client = boto3.client("s3")
        self.s3, self.bucket, self.prefix = client, bucket, prefix.strip("/")

    def _k(self, key: str) -> str:
        return f"{self.prefix}/{key}" if self.prefix else key

    def get(self, key: str) -> bytes | None:
        from botocore.exceptions import ClientError

        try:
            return self.s3.get_object(Bucket=self.bucket, Key=self._k(key))["Body"].read()
        except ClientError as e:
            if str(e.response.get("Error", {}).get("Code")) in ("NoSuchKey", "404", "NotFound"):
                return None
            raise

    def put(self, key: str, data: bytes, cache: str, ctype: str) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=self._k(key), Body=data, CacheControl=cache, ContentType=ctype)


def target(to: str):
    if to.startswith("s3://"):
        bucket, _, prefix = to[5:].partition("/")
        if not bucket:
            sys.exit(f"--to needs a bucket: {to!r}")
        return S3Target(bucket, prefix)
    return DirTarget(pathlib.Path(to))


def _ctype(path: str) -> str:
    return "application/json" if path.endswith(".json") else "text/plain" if path.endswith((".txt", "FILES")) \
        else "application/octet-stream"


def publish(v, dest, release_id: str | None = None, note: str = "") -> str:
    """run → release → <dest>/releases/<id>/. 같은 id, 같은 FILES면 아무것도 안 함. 다르면 거부"""
    with tempfile.TemporaryDirectory() as tmp:
        rel = build(v, pathlib.Path(tmp), release_id, note)
        rid = rel.name
        base = f"releases/{rid}/"
        files = (rel / "FILES").read_bytes()
        have = dest.get(base + "FILES")
        if have is not None:
            if have != files:
                sys.exit(f"release {rid} is already published with different files (releases are never overwritten)")
            print(f"release {rid} already published, same files")
            return rid
        for p in sorted(x for x in rel.rglob("*") if x.is_file() and x.name != "FILES"):
            k = p.relative_to(rel).as_posix()
            dest.put(base + k, p.read_bytes(), IMMUTABLE, _ctype(k))
        dest.put(base + "FILES", files, IMMUTABLE, "text/plain")  # 마지막: FILES가 있으면 다 올라간 것
        print(f"published {rid} ({runs.resolve(v).name}), {len(files.splitlines())} files")
        return rid


def assigned(dest, device: str) -> dict | None:
    b = dest.get(f"releases/assign/{device}.json")
    return json.loads(b) if b else None


def assign(dest, rid: str, device: str) -> dict:
    """<device>(또는 default)에 release 배정. 올라가 있지 않은 release는 거부"""
    if not DEVICE_RE.match(device):
        sys.exit(f"bad device id {device!r}")
    if not ID_RE.match(rid) or dest.get(f"releases/{rid}/FILES") is None:
        sys.exit(f"release {rid} is not published")
    old = assigned(dest, device) or {}
    prev = old.get("release_id") if old.get("release_id") != rid else old.get("previous")
    doc = {"release_id": rid, "previous": prev,
           "assigned": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    # 차의 셸 스크립트가 sed로 읽으므로 한 줄에 키 하나
    dest.put(f"releases/assign/{device}.json", (json.dumps(doc, indent=1) + "\n").encode(), POINTER, "application/json")
    return doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 ml/release.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("run")
    b.add_argument("--id")
    b.add_argument("--out", type=pathlib.Path)
    b.add_argument("--note", default="")
    for name in ("push", "status", "rollback"):
        p = sub.add_parser(name)
        if name == "push":
            p.add_argument("run")
            p.add_argument("--id")
            p.add_argument("--note", default="")
            p.add_argument("--force", action="store_true", help="switch CURRENT even during a ride")
        p.add_argument("--host", default=DEFAULT_HOST)
        p.add_argument("--home", default=DEFAULT_HOME, help="the car's mermaid folder")
        p.add_argument("--local", type=pathlib.Path, help="a folder on this computer instead of SSH")
    p = sub.add_parser("publish")
    p.add_argument("run")
    p.add_argument("--to", required=True, help="s3://bucket[/prefix] or a folder")
    p.add_argument("--id")
    p.add_argument("--note", default="")
    p = sub.add_parser("assign")
    p.add_argument("release_id")
    p.add_argument("--device", required=True, help="pi01, or default for every car without its own")
    p.add_argument("--to", required=True)
    p = sub.add_parser("assigned")
    p.add_argument("--device", required=True)
    p.add_argument("--to", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "publish":
        publish(a.run, target(a.to), a.id, a.note)
        return 0
    if a.cmd == "assign":
        print(json.dumps(assign(target(a.to), a.release_id, a.device)))
        return 0
    if a.cmd == "assigned":
        print(json.dumps(assigned(target(a.to), a.device)))
        return 0
    if a.cmd == "build":
        out = build(a.run, a.out or pathlib.Path(tempfile.mkdtemp(prefix="release-")), a.id, a.note)
        print(out)
        return 0
    host = None if a.local else a.host
    if a.cmd == "push":
        return push(a.run, host, a.home, a.local, a.id, a.force, a.note)
    mm = str(a.local.resolve()) if a.local else a.home
    r = _deploy([a.cmd, mm], host, a.local, False)
    print(_text(r))
    return r.returncode


if __name__ == "__main__":
    raise SystemExit(main())
