"""그림 B 색인 (server/parquet_db.py): 폴더 모양, 원본과 같은 값, 중간에 멈춘 쓰기, 같은 ride_id, reindex, 질의.
API 시험(test_server.py, test_storage.py)은 conftest의 parquet 백엔드로 SQL 색인과 똑같이 돈다."""
import hashlib
import json
import sqlite3

import numpy as np
import pytest

from conftest import REPO, make_ride
from server.db import DB, RideExists, default_url, open_db
from server.parquet_db import TABLES, ParquetDB, main
from server.reindex import reindex
from server.ridefile import RideFile
from server.storage import FileStorage, ride_key

NOW = "2026-11-30T01:02:03Z"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def put(db, f, received_at=NOW):
    with RideFile(f) as rf:
        db.insert_ride(rf, sha(f), f.stat().st_size, received_at)


def add_gps_and_wall(f, wall="2026-11-21T09:00:00Z"):
    con = sqlite3.connect(f)
    con.execute("INSERT INTO meta VALUES ('wall_start', ?)", (wall,))
    con.executemany("INSERT INTO gps VALUES (?, ?, 'phone-a', ?, ?, 5.0, NULL)",
                    [(1, 3.0, 12.5, 90.0), (2, 4.0, 13.0, None)])
    con.commit()
    con.close()
    return f


def test_open_db_picks_by_url(tmp_path):
    assert isinstance(open_db(f"parquet://{tmp_path}/pq"), ParquetDB)
    assert isinstance(open_db(default_url(tmp_path)), DB)
    with pytest.raises(ValueError):
        ParquetDB.from_url("parquet://")


def test_layout_and_exact_values(tmp_path):
    f = add_gps_and_wall(make_ride(tmp_path / "pi01-00001-001.sqlite", gap_at=300))
    db = ParquetDB(tmp_path / "pq")
    put(db, f)
    for t in TABLES:
        p = tmp_path / "pq" / t / "device=pi01" / "date=2026-11-21" / "pi01-00001-001.parquet"
        assert p.is_file(), f"{t}: device from ride_id, date from wall_start"
    assert not list((tmp_path / "pq").rglob("*.tmp")), "no temp files left"

    with RideFile(f) as rf:
        seq, data, hold = rf.all_samples()
        x0 = rf.infer_rows(with_x=True)[0]["x"]
        cols = rf.columns
    s = db.query("SELECT * FROM samples ORDER BY seq")
    assert s.column("seq").to_numpy().tolist() == seq.tolist() and len(seq) == 2100 - 50, "gap not filled"
    for j, c in enumerate(cols):
        np.testing.assert_array_equal(s.column(c).to_numpy(zero_copy_only=False), data[:, j])  # NaN 같이 비교
        assert s.schema.field(c).type == "float"
    assert np.flatnonzero(s.column("hold").to_numpy(zero_copy_only=False)).tolist() == [120, 121]
    assert s.column("t").to_pylist()[100] == pytest.approx(1.0)

    x = db.query("SELECT x FROM cycles WHERE seq = 0").column("x").to_pylist()[0]
    nf = json.loads((REPO / "protocol" / "feature_order.json").read_text())["n_features"]
    assert x == x0.tolist() and len(x) == nf, "model input x kept as float64"
    g = db.query("SELECT t, spd, brg, alt FROM gps ORDER BY i").to_pylist()
    assert g == [{"t": 3.0, "spd": 12.5, "brg": 90.0, "alt": None}, {"t": 4.0, "spd": 13.0, "brg": None, "alt": None}]
    ev = db.query("SELECT kind, value FROM events ORDER BY i").to_pylist()
    assert [e["kind"] for e in ev] == ["SCR", "OVR"] and json.loads(ev[1]["value"])["device"] == "airflow-01"


def test_date_falls_back_to_received_day(tmp_path):
    db = ParquetDB(tmp_path / "pq")
    put(db, make_ride(tmp_path / "pi01-00001-001.sqlite"), received_at="2026-12-01T00:00:00Z")
    assert (tmp_path / "pq/rides/device=pi01/date=2026-12-01/pi01-00001-001.parquet").is_file()


def test_same_ride_twice_is_refused(tmp_path):
    db = ParquetDB(tmp_path / "pq")
    f = make_ride(tmp_path / "pi01-00001-001.sqlite")
    put(db, f)
    with pytest.raises(RideExists):
        put(db, f, received_at="2026-12-05T00:00:00Z")
    assert db.count() == 1 and db.ride("pi01-00001-001")["received_at"] == NOW


def test_crash_mid_write_leaves_no_ride_and_retry_cleans_up(tmp_path, monkeypatch):
    import server.parquet_db as m

    db = ParquetDB(tmp_path / "pq")
    f = make_ride(tmp_path / "pi01-00001-001.sqlite")
    real = m.ParquetDB._put
    calls = []

    def boom(table, dest):
        calls.append(dest)
        if len(calls) == 3:
            raise OSError("disk full")
        return real(table, dest)

    monkeypatch.setattr(m.ParquetDB, "_put", staticmethod(boom))
    with pytest.raises(OSError):
        put(db, f)
    assert db.count() == 0 and db.ride("pi01-00001-001") is None
    assert not [p for p in (tmp_path / "pq").rglob("*") if p.is_file() and p.name != ".lock"], "rolled back"

    # 롤백도 못 하고 멈춘 경우 (프로세스가 죽음): rides 없이 다른 표 파일만 남았다
    monkeypatch.setattr(m.ParquetDB, "_put", staticmethod(real))
    put(db, f)
    stale = tmp_path / "pq/rides/device=pi01"
    for p in stale.rglob("*.parquet"):
        p.unlink()
    assert db.count() == 0
    put(db, f)
    assert db.count() == 1 and len(db.cycles("pi01-00001-001")["cycles"]) == 2, "no duplicated rows"


def test_ids_with_glob_characters_do_not_match_others(tmp_path):
    db = ParquetDB(tmp_path / "pq")
    put(db, make_ride(tmp_path / "pi01-00001-001.sqlite"))
    assert db.ride("pi0[1]-00001-001") is None


def test_reindex_sql_to_parquet_same_answers(tmp_path):
    st = FileStorage(tmp_path / "store")
    sql = DB(default_url(tmp_path / "sql"))
    for name, kw in (("pi01-00001-001", {}), ("pi01-00001-002", {"labels": ()}), ("pi02-00003-001", {"phones": ("a", "b")})):
        f = make_ride(tmp_path / f"{name}.sqlite", **kw)
        st.put_new(ride_key(name), f, sha(f))
        put(sql, f)
    pq = ParquetDB(tmp_path / "pq")
    r = reindex(pq, st, log=lambda m: None)
    assert len(r["added"]) == 3 and not r["bad"]
    drop = lambda d: {k: v for k, v in d.items() if k != "received_at"}  # noqa: E731
    assert [drop(x) for x in pq.rides()] == [drop(x) for x in sql.rides()]
    assert [x["ride_id"] for x in pq.rides(device="pi01", has_labels=True)] == ["pi01-00001-001"]
    for rid in pq.ride_ids():
        assert pq.cycles(rid) == sql.cycles(rid)
    assert reindex(pq, st, log=lambda m: None)["skipped"] == 3


def test_query_cli(tmp_path, capsys, monkeypatch):
    db = ParquetDB(tmp_path / "pq")
    put(db, make_ride(tmp_path / "pi01-00001-001.sqlite", phones=("phone-a", "phone-b")))
    assert main(["query", "SELECT phone, count(*) AS n FROM cycles GROUP BY phone ORDER BY phone",
                 "--dir", str(tmp_path / "pq"), "--csv"]) == 0
    assert capsys.readouterr().out.splitlines() == ['"phone","n"', '"phone-a",2', '"phone-b",2']
    monkeypatch.setenv("DATABASE_URL", f"parquet://{tmp_path / 'pq'}")
    assert main(["query", "SELECT count(*) AS n FROM samples", "--csv"]) == 0
    assert capsys.readouterr().out.splitlines()[1] == "2100"
    # 아직 아무 주행도 없는 표도 질의할 수 있다 (빈 표)
    assert ParquetDB(tmp_path / "empty").query("SELECT count(*) AS n FROM gps").column("n").to_pylist() == [0]
