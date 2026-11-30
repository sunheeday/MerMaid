"""그림 B의 색인: 주행 파일을 Parquet 표로 바꿔 두고 DuckDB로 읽는다 (docs/architecture/CLOUD_PLAN.md B3).

  DATABASE_URL=parquet:///abs/dir   server/db.py open_db가 이 클래스를 고른다. server/db.py DB와 같은 함수
                                     (insert_ride, ride, rides, cycles, count, ride_ids)라 API 시험을 두 색인에 똑같이 돌린다

폴더 (주행 하나 = 표마다 파일 하나, 한 번 쓰면 바뀌지 않음):
  <dir>/<표>/device=<기기>/date=<YYYY-MM-DD>/<ride_id>.parquet
  표: rides (요약 한 줄), cycles (10초 주기별 확률 + 모델 입력 x), decisions, labels, events (ctx: OVR, SCR, PROF…),
      gps, samples (100 Hz 원본, 가장 큼)
  기기 = ride_id 앞부분, 날짜 = meta.wall_start (NTP 전이라 없으면 받은 날)

규칙
  - device=/date= 폴더 이름은 열로 읽지 않는다 (hive_partitioning 끔: decisions의 device 열과 겹친다). 값은 표 안에 있다
  - DuckDB는 읽기만 한다. 질의마다 메모리 연결을 열고 Parquet 파일 목록 위에서 돈다. DuckDB 파일에 쓰지 않으므로
    API 작업자와 학습 배치가 부딪치지 않는다. 쓰는 쪽은 "새 파일 추가"뿐이다
  - 주행 하나를 넣을 때 rides 파일을 맨 마지막에 이름 바꾸기로 놓는다. rides 파일이 있는 주행만 색인에 있는 것으로 본다
    (중간에 멈추면 다른 표 파일만 남고, 다시 넣을 때 지우고 새로 쓴다)
  - 같은 ride_id의 rides 파일이 있으면 RideExists. 쓰기는 파일 잠금(<dir>/.lock)으로 한 번에 하나 (reindex와 서버가 같이 돌아도)
  - 원본은 저장소의 SQLite 주행 파일이다. 이 폴더는 언제든 python -m server.reindex로 다시 만든다.
    S3 사본은 B1에서 aws s3 sync로 둔다 (parquet/ 접두사)

학습 배치·분석용 질의:
  python -m server.parquet_db query "SELECT phone, count(*) FROM cycles GROUP BY phone"   (DATABASE_URL 또는 --dir)
  ParquetDB(dir).query(sql)  → pyarrow.Table. 표 이름 = 위 표 (파일이 없는 표는 빈 표)
"""
from __future__ import annotations

import argparse
import fcntl
import glob
import json
import os
import re
import sys
import threading
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from urllib.parse import unquote, urlparse

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from .db import RIDE_COLS, RideExists
from .ridefile import PROBS, RideFile

DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
F64, I32, I64, STR = pa.float64(), pa.int32(), pa.int64(), pa.string()

SCHEMAS: dict[str, pa.Schema] = {
    "rides": pa.schema([
        ("ride_id", STR), ("device_id", STR), ("session", I32), ("ride_no", I32), ("source", STR),
        ("schema_version", I32), ("model_version", STR), ("git_commit", STR), ("wall_start", STR),
        ("duration_s", F64), ("n_samples", I64), ("n_hold", I64), ("n_cycles", I32), ("n_labels", I32),
        ("phones", STR), ("closed_reason", STR), ("sha256", STR), ("size_bytes", I64), ("received_at", STR),
        ("health", STR)]),
    "cycles": pa.schema([("ride_id", STR), ("seq", I32), ("t", F64), ("mono_ns", I64), ("phone", STR),
                         *((p, F64) for p in PROBS), ("cal_a", F64), ("cal_b", F64), ("x", pa.list_(F64))]),
    "decisions": pa.schema([("ride_id", STR), ("seq", I32), ("t", F64), ("device", STR), ("on_", I32),
                            ("tier", I32), ("changed", I32)]),
    # i = 주행 파일에 적힌 순서 (같은 t 안의 순서를 지킨다)
    "labels": pa.schema([("ride_id", STR), ("i", I32), ("mono_ns", I64), ("t", F64), ("phone", STR), ("misc", I32)]),
    "events": pa.schema([("ride_id", STR), ("i", I32), ("mono_ns", I64), ("t", F64), ("sender", STR), ("kind", STR),
                         ("value", STR)]),
    "gps": pa.schema([("ride_id", STR), ("i", I32), ("mono_ns", I64), ("t", F64), ("phone", STR), ("spd", F64),
                      ("brg", F64), ("acc", F64), ("alt", F64)]),
    # 뒤에 meta.columns의 센서 열이 float32로 붙는다 (주행마다 다를 수 있어 읽을 때 union_by_name)
    "samples": pa.schema([("ride_id", STR), ("seq", I64), ("t", F64), ("hold", pa.bool_())]),
}
TABLES = tuple(SCHEMAS)  # rides가 맨 앞: 지울 때·읽을 때 기준. 쓸 때는 맨 뒤 (_write_ride)
assert tuple(c.name for c in SCHEMAS["rides"]) == RIDE_COLS, "rides columns must match server/db.py ride"


def _device(ride_id: str) -> str:
    return ride_id.rsplit("-", 2)[0]


def _date(wall_start: str | None, received_at: str) -> str:
    return (wall_start if wall_start and DATE.match(wall_start) else received_at)[:10]


def _rows(rid: str, rows: list[dict], schema: pa.Schema, order: bool = False) -> pa.Table:
    cols = {f.name: [] for f in schema}
    for i, r in enumerate(rows):
        for f in schema:
            cols[f.name].append(rid if f.name == "ride_id" else i if f.name == "i" and order else r.get(f.name))
    return pa.table(cols, schema=schema)


def ride_tables(rf: RideFile, sha256: str, size_bytes: int, received_at: str) -> dict[str, pa.Table]:
    """주행 파일 하나 → 표마다 pyarrow.Table (server/db.py insert_ride와 같은 값)"""
    s = rf.summary()
    rid = s.ride_id
    row = asdict(s)
    row.update(phones=json.dumps(s.phones), health=json.dumps(s.health), sha256=sha256, size_bytes=size_bytes,
               received_at=received_at)
    cyc = rf.infer_rows(with_x=True)
    for r in cyc:
        r["x"] = r["x"].tolist()
    dec = [{**r, "on_": r["on"]} for r in rf.decision_rows()]
    out = {
        "rides": _rows(rid, [row], SCHEMAS["rides"]),
        "cycles": _rows(rid, cyc, SCHEMAS["cycles"]),
        "decisions": _rows(rid, dec, SCHEMAS["decisions"]),
        "labels": _rows(rid, rf.label_rows(), SCHEMAS["labels"], order=True),
        "events": _rows(rid, rf.ctx_rows(), SCHEMAS["events"], order=True),
        "gps": _rows(rid, rf.gps_rows(), SCHEMAS["gps"], order=True),
    }
    seq, data, hold = rf.all_samples()
    cols = rf.columns
    clash = set(cols) & {f.name for f in SCHEMAS["samples"]}
    if clash:
        raise ValueError(f"sample columns {sorted(clash)} clash with samples table columns")
    out["samples"] = pa.table({"ride_id": pa.array([rid] * len(seq), STR), "seq": seq, "t": seq / rf.hz,
                               "hold": hold, **{c: data[:, j] for j, c in enumerate(cols)}})
    return out


class ParquetDB:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.url = f"parquet://{self.root}"
        self._lock = threading.Lock()

    @classmethod
    def from_url(cls, url: str) -> "ParquetDB":
        u = urlparse(url)
        path = unquote(u.netloc + u.path)
        if not path:
            raise ValueError(f"DATABASE_URL parquet:// needs a folder: {url!r}")
        return cls(path)

    def dispose(self) -> None:
        pass

    # ---------- 파일 ----------
    def _files(self, table: str, ride_id: str | None = None, device: str | None = None) -> list[str]:
        dev = glob.escape(device) if device else "*"
        name = f"{glob.escape(ride_id)}.parquet" if ride_id else "*.parquet"
        return sorted(glob.glob(str(self.root / table / f"device={dev}" / "date=*" / name)))

    @contextmanager
    def _write_lock(self):
        with self._lock, open(self.root / ".lock", "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    @staticmethod
    def _put(table: pa.Table, dest: Path) -> Path:
        """임시 파일에 쓰고 이름 바꾸기 (읽는 쪽은 반쯤 쓴 파일을 보지 않는다). 돌려주는 값은 임시 파일 (아직 놓지 않음)"""
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.parent / f".{uuid.uuid4().hex}.tmp"
        pq.write_table(table, tmp, compression="zstd")
        with open(tmp, "rb") as f:
            os.fsync(f.fileno())
        return tmp

    # ---------- 쓰기 ----------
    def insert_ride(self, rf: RideFile, sha256: str, size_bytes: int, received_at: str) -> None:
        tables = ride_tables(rf, sha256, size_bytes, received_at)
        rid = rf.ride_id
        part = Path(f"device={_device(rid)}") / f"date={_date(rf.meta.get('wall_start'), received_at)}" / f"{rid}.parquet"
        with self._write_lock():
            if self._files("rides", rid, _device(rid)):
                raise RideExists(rid)
            for t in TABLES[1:]:  # 전에 멈춘 넣기가 남긴 파일
                for f in self._files(t, rid, _device(rid)):
                    os.unlink(f)
            placed, tmps = [], []
            try:
                for t in TABLES[1:]:
                    tmp = self._put(tables[t], self.root / t / part)
                    tmps.append(tmp)
                    os.replace(tmp, self.root / t / part)
                    placed.append(self.root / t / part)
                tmp = self._put(tables["rides"], self.root / "rides" / part)
                tmps.append(tmp)
                os.replace(tmp, self.root / "rides" / part)  # 이 순간부터 색인에 있다
            except BaseException:
                for p in placed + tmps:
                    p.unlink(missing_ok=True)
                raise

    # ---------- 읽기 ----------
    def _con(self, tables=TABLES, ride_id: str | None = None) -> duckdb.DuckDBPyConnection:
        """표마다 view (파일이 없으면 빈 표). ride_id를 주면 그 주행의 파일만"""
        con = duckdb.connect()
        dev = _device(ride_id) if ride_id else None
        for t in tables:
            files = self._files(t, ride_id, dev)
            if files:
                lst = ", ".join("'" + f.replace("'", "''") + "'" for f in files)
                con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_parquet([{lst}], union_by_name = true, hive_partitioning = false)")
            else:
                con.register(f"_{t}_empty", SCHEMAS[t].empty_table())
                con.execute(f"CREATE VIEW {t} AS SELECT * FROM _{t}_empty")
        return con

    @staticmethod
    def _dicts(rel) -> list[dict]:
        cols = [d[0] for d in rel.description]
        return [dict(zip(cols, r)) for r in rel.fetchall()]

    @staticmethod
    def _ride(d: dict) -> dict:
        d = {c: d[c] for c in RIDE_COLS}
        d["phones"] = json.loads(d["phones"] or "[]")
        d["health"] = json.loads(d["health"] or "{}")
        return d

    def count(self) -> int:
        return len(self._files("rides"))

    def ride_ids(self) -> set[str]:
        return {Path(f).name[: -len(".parquet")] for f in self._files("rides")}

    def ride(self, ride_id: str) -> dict | None:
        if not self._files("rides", ride_id, _device(ride_id)):
            return None
        with self._con(("rides",), ride_id) as con:
            r = self._dicts(con.execute("SELECT * FROM rides"))
        return self._ride(r[0]) if r else None

    def rides(self, device: str | None = None, since: str | None = None, has_labels: bool | None = None) -> list[dict]:
        where, args = [], []
        if device:
            where.append("device_id = ?")
            args.append(device)
        if since:
            where.append("received_at >= ?")
            args.append(since)
        if has_labels is True:
            where.append("n_labels > 0")
        elif has_labels is False:
            where.append("n_labels = 0")
        sql = "SELECT * FROM rides" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY ride_id"
        with self._con(("rides",)) as con:
            return [self._ride(r) for r in self._dicts(con.execute(sql, args))]

    def cycles(self, ride_id: str) -> dict:
        """server/db.py DB.cycles와 같은 모양"""
        by_seq: dict[int, dict] = {}

        def at(r) -> dict:
            return by_seq.setdefault(r["seq"], {"seq": r["seq"], "t": r["t"], "risk": {}, "devices": {}})

        with self._con(("cycles", "decisions", "labels", "events"), ride_id) as con:
            for r in self._dicts(con.execute(f"SELECT seq, t, phone, {', '.join(PROBS)} FROM cycles ORDER BY seq, phone")):
                at(r)["risk"][r["phone"]] = [r[p] for p in PROBS]
            for r in self._dicts(con.execute("SELECT seq, t, device, on_, tier, changed FROM decisions ORDER BY seq, device")):
                at(r)["devices"][r["device"]] = {"on": r["on_"], "tier": r["tier"], "changed": r["changed"]}
            labels = self._dicts(con.execute("SELECT t, phone, misc FROM labels ORDER BY t NULLS LAST, i"))
            events = self._dicts(con.execute("SELECT t, sender, kind, value FROM events ORDER BY t NULLS FIRST, i"))
        return {"cycles": [by_seq[k] for k in sorted(by_seq)], "labels": labels, "events": events}

    def query(self, sql: str, params: list | None = None) -> pa.Table:
        """학습 배치·분석: 모든 표 위의 SQL (읽기만). 결과는 pyarrow.Table"""
        with self._con() as con:
            res = con.execute(sql, params or [])
            return res.to_arrow_table() if hasattr(res, "to_arrow_table") else res.fetch_arrow_table()  # 1.4 이전 이름


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m server.parquet_db", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("query", help="run a read-only SQL query over the Parquet tables")
    q.add_argument("sql")
    q.add_argument("--dir", help="Parquet folder (default: DATABASE_URL parquet:///DIR)")
    q.add_argument("--csv", action="store_true", help="print CSV instead of a table")
    q.add_argument("--max-rows", type=int, default=40)
    a = ap.parse_args(argv)
    if a.dir:
        db = ParquetDB(a.dir)
    else:
        url = os.environ.get("DATABASE_URL", "")
        if not url.startswith("parquet:"):
            ap.error("set --dir or DATABASE_URL=parquet:///DIR")
        db = ParquetDB.from_url(url)
    t = db.query(a.sql)
    if a.csv:
        import pyarrow.csv as pacsv

        pacsv.write_csv(t, sys.stdout.buffer)
    else:
        duckdb.from_arrow(t).show(max_rows=a.max_rows)
    print(f"{t.num_rows} rows ({db.root})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
