#!/usr/bin/env python3
"""차량 디스플레이·HUD 웹을 Pi·ESP32 없이 실제 컨트롤러 프로세스에 붙이는 중계 서버 (Mac, Linux).

  python3 apps/hud-web/backend/server.py [--ride 주행] [--port 8765]
  → http://localhost:8765/display.html  (주소에 아무것도 안 붙이면 화면이 이 서버의 /ws에 자동 연결)

하는 일
- apps/hud-web의 정적 파일과 /ws (WebSocket, 한 줄 JSON)를 같은 포트로 제공
- ESP32 브리지 자리: 가상 터미널(pty)로 p6_comm_sim에 붙는다. WebSocket 연결 하나 = 브리지 연결 번호 하나.
  줄 형식은 브리지와 같다: <id>|CONNECT, <id>|<JSON>, <id>|DISCONNECT / Pi → ALL|<JSON>, <id>|<JSON>, <id>|DROP
- 컨트롤러: Pi와 같은 qnx/*.cpp를 Mac용으로 빌드한 P1·P2·P4·P5·P6 (controller/build의 *_sim)을 띄우고
  P1이 주행 파일을 실제 속도로 재생한다. 끝나면 처음부터 다시.
- 깜빡이 (M11 TURN): turn_sig_sim --stdin을 띄워 둔다. 터치 흉내 = 이 서버의 터미널에 1(센서1 우회전) / 2(센서2 좌회전)
  + Enter, 또는 POST /sim/touch?sensor=1|2 (예: curl -X POST 'localhost:8765/sim/touch?sensor=1')

실제와 다른 것
- P3는 LightGBM 없이 고정 확률을 내는 fake_p3 (--p). 위험 판단은 모델이 한 것이 아니다
- 예측값 pax·pay: 기록된 실제 주행에는 없다 (MOT에 실리지 않음 → 화면은 측정값으로 그림)
- BLE 페어링·MTU·무선 끊김은 여기서 확인할 수 없다. 그건 실제 브리지에서

--ride: trip.bin (protocol/trip_format.json), 또는 주행 기록 폴더 / samples_100hz.npy
        (열: t, ax, ay, az, gx, gy, gz, 표시. 차 축, 100 Hz). 없으면 가짜 사인파 주행을 만든다.
표준 라이브러리만 쓴다 (numpy, websockets 필요 없음).
"""
import argparse
import ast
import base64
import hashlib
import http.server
import json
import math
import os
import pty
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tty

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.dirname(HERE)
REPO = os.path.abspath(os.path.join(WEB, "..", ".."))
MAX_CONN = 3      # 실제 브리지의 동시 연결 수 (nimconfig.h)
MAX_MSG = 512     # 한 줄 최대 바이트 (PROTOCOL.md)
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


# ───────── 주행 파일
def trip_columns():
    cols = [c["name"] for c in json.load(open(os.path.join(REPO, "protocol", "trip_format.json")))["columns"]]
    return cols, {c: i for i, c in enumerate(cols)}


def write_demo_trip(path, seconds=600):
    """가짜 주행: 앞뒤 8초 주기 ±1.5, 좌우 12초 주기 ±2.0 m/s² (controller/tests/make_demo_trip.py와 같은 파형, 예측 열은 비움)"""
    cols, idx = trip_columns()
    nan = float("nan")
    with open(path, "wb") as f:
        f.write(struct.pack("<3d", 1, len(cols), 100))
        for k in range(seconds * 100):
            t = k / 100
            r = [nan] * len(cols)
            r[idx["t"]] = t
            r[idx["ax"]] = 1.5 * math.sin(2 * math.pi * t / 8)
            r[idx["ay"]] = 2.0 * math.sin(2 * math.pi * t / 12)
            r[idx["az"]] = 9.81
            r[idx["gx"]] = r[idx["gy"]] = r[idx["gz"]] = 0.0
            r[idx["speed"]] = 15.0
            f.write(struct.pack(f"<{len(cols)}d", *r))
    return seconds


def npy_to_trip(src, dst, start_s=0.0):
    """samples_100hz.npy (float32 또는 float64, 열 7개 이상: t ax ay az gx gy gz) → trip.bin. 나머지 신호는 NaN"""
    cols, idx = trip_columns()
    with open(src, "rb") as f:
        if f.read(6) != b"\x93NUMPY":
            raise SystemExit(f"{src}: npy 파일이 아닙니다")
        major = f.read(2)[0]
        hlen = struct.unpack("<H" if major == 1 else "<I", f.read(2 if major == 1 else 4))[0]
        head = ast.literal_eval(f.read(hlen).decode("latin1"))
        code = {"<f4": "f", "<f8": "d"}.get(head["descr"])
        if code is None or head["fortran_order"] or len(head["shape"]) != 2 or head["shape"][1] < 7:
            raise SystemExit(f"{src}: 지원하지 않는 모양 {head}")
        n, w = head["shape"]
        data = f.read()
    names = ("t", "ax", "ay", "az", "gx", "gy", "gz")
    nan = float("nan")
    skip = max(0, min(n - 1, int(round(start_s * 100))))
    with open(dst, "wb") as out:
        out.write(struct.pack("<3d", 1, len(cols), 100))
        row = [nan] * len(cols)
        k = 0
        for r in struct.iter_unpack(f"<{w}{code}", data[skip * w * struct.calcsize(code):]):
            for j, name in enumerate(names):
                row[idx[name]] = r[j]
            row[idx["t"]] = k / 100  # 재생 시각은 0부터 100 Hz
            out.write(struct.pack(f"<{len(cols)}d", *row))
            k += 1
    return k / 100


def prepare_trip(ride, work, start_s):
    dst = os.path.join(work, "trip.bin")
    if not ride:
        return dst, write_demo_trip(dst), "가짜 사인파 주행 (실제 기록 아님)"
    ride = os.path.expanduser(ride)
    if os.path.isdir(ride):
        ride = os.path.join(ride, "raw_caraxis", "samples_100hz.npy")
    if not os.path.exists(ride):
        raise SystemExit(f"주행 파일이 없습니다: {ride}")
    if ride.endswith(".npy"):
        return dst, npy_to_trip(ride, dst, start_s), f"기록된 주행 {ride}"
    cols, _ = trip_columns()
    seconds = (os.path.getsize(ride) - 24) / (8 * len(cols)) / 100
    return ride, seconds, f"trip 파일 {ride}"


# ───────── 브리지 자리 (pty) + WebSocket 연결들
class Bridge:
    def __init__(self, verbose):
        self.master, self.slave = pty.openpty()
        tty.setraw(self.slave)
        self.path = os.ttyname(self.slave)
        self.verbose = verbose
        self.wlock = threading.Lock()   # pty 쓰기
        self.lock = threading.Lock()    # slots
        self.slots = [None] * MAX_CONN  # 연결 번호 → WsConn
        self.stats = {"to_pi": 0, "from_pi": 0, "mot": 0}
        threading.Thread(target=self._reader, daemon=True).start()

    def to_pi(self, line):
        with self.wlock:
            os.write(self.master, (line + "\n").encode())
        self.stats["to_pi"] += 1
        if self.verbose or '"t":"HB"' not in line:
            log(f"웹 → Pi  {line}")

    def attach(self, ws):
        with self.lock:
            for i in range(MAX_CONN):
                if self.slots[i] is None:
                    self.slots[i] = ws
                    ws.cid = i
                    break
            else:
                return False
        self.to_pi(f"{ws.cid}|CONNECT")
        return True

    def detach(self, ws):
        with self.lock:
            if ws.cid is None or self.slots[ws.cid] is not ws:
                return
            self.slots[ws.cid] = None
        self.to_pi(f"{ws.cid}|DISCONNECT")

    def _reader(self):
        buf = b""
        while True:
            try:
                data = os.read(self.master, 4096)
            except OSError:
                return
            if not data:
                time.sleep(0.01)
                continue
            buf += data
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                line = raw.decode(errors="replace").rstrip("\r")
                if line:
                    self._from_pi(line)

    def _from_pi(self, line):
        target, bar, payload = line.partition("|")
        if not bar:
            return
        self.stats["from_pi"] += 1
        quiet = '"t":"HB"' in payload or '"t":"MOT"' in payload
        if '"t":"MOT"' in payload:
            self.stats["mot"] += 1
        if self.verbose or not quiet:
            log(f"Pi → 웹  {line}")
        with self.lock:
            slots = list(self.slots)
        if target == "ALL":
            for ws in slots:
                if ws:
                    ws.send_text(payload)
            return
        if not target.isdigit() or int(target) >= MAX_CONN:
            return  # P6은 시작할 때 0~8에 DROP을 보낸다. 없는 번호는 브리지처럼 무시
        ws = slots[int(target)]
        if ws is None:
            return
        if payload == "DROP":
            ws.close()  # 닫히면 받기 쪽이 DISCONNECT를 보낸다 (브리지와 같음)
        else:
            ws.send_text(payload)


class WsConn:
    def __init__(self, sock):
        self.sock = sock
        self.cid = None
        self.slock = threading.Lock()
        self.open = True

    def _frame(self, op, data):
        n = len(data)
        head = bytes([0x80 | op]) + (bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n) if n < 65536
                                     else b"\x7f" + struct.pack(">Q", n))
        with self.slock:
            try:
                self.sock.sendall(head + data)
            except OSError:
                self.open = False

    def send_text(self, s):
        if self.open:
            self._frame(1, s.encode())

    def close(self):
        if self.open:
            self._frame(8, b"")
            self.open = False
        try:
            self.sock.shutdown(2)
        except OSError:
            pass

    def _read(self, n):
        out = b""
        while len(out) < n:
            part = self.sock.recv(n - len(out))
            if not part:
                raise ConnectionError
            out += part
        return out

    def messages(self):
        """받은 텍스트 메시지를 하나씩 (조각 프레임은 합침). 닫히면 끝"""
        parts = []
        while True:
            try:
                b0, b1 = self._read(2)
                n = b1 & 0x7F
                if n == 126:
                    n = struct.unpack(">H", self._read(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", self._read(8))[0]
                if n > 1 << 16:
                    return
                mask = self._read(4) if b1 & 0x80 else b"\0\0\0\0"
                data = bytes(c ^ mask[i & 3] for i, c in enumerate(self._read(n)))
            except (ConnectionError, OSError):
                return
            op = b0 & 0x0F
            if op == 8:
                return
            if op == 9:
                self._frame(10, data)
            elif op in (0, 1, 2):
                parts.append(data)
                if b0 & 0x80:
                    yield b"".join(parts).decode(errors="replace")
                    parts = []


def make_handler(bridge, touch):
    class Handler(http.server.SimpleHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def __init__(self, *a, **k):
            super().__init__(*a, directory=WEB, **k)

        def log_message(self, fmt, *args):
            pass

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")  # 고친 js가 바로 보이게
            super().end_headers()

        def do_POST(self):
            path, _, query = self.path.partition("?")
            if path != "/sim/touch":
                self.send_error(404)
                return
            sensor = dict(p.split("=", 1) for p in query.split("&") if "=" in p).get("sensor", "")
            ok = sensor in ("1", "2") and touch(sensor)
            body = (b"ok\n" if ok else b"sensor=1 or 2, turn_sig_sim running\n")
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            super().end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.split("?")[0] != "/ws":
                return super().do_GET()
            key = self.headers.get("Sec-WebSocket-Key")
            if self.headers.get("Upgrade", "").lower() != "websocket" or not key:
                self.send_error(400, "WebSocket only")
                return
            accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept)
            super().end_headers()
            self.close_connection = True
            ws = WsConn(self.connection)
            if not bridge.attach(ws):
                log(f"연결 거절: 이미 {MAX_CONN}대가 붙어 있음 (실제 브리지와 같은 한도)")
                ws.close()
                return
            log(f"연결 {ws.cid}: 웹 화면이 붙음 ({self.client_address[0]})")
            try:
                for text in ws.messages():
                    for line in text.split("\n"):
                        line = line.strip()
                        if not line:
                            continue
                        if len(line.encode()) > MAX_MSG:
                            log(f"연결 {ws.cid}: {MAX_MSG} B 넘는 줄을 버림")
                            continue
                        bridge.to_pi(f"{ws.cid}|{line}")
            finally:
                ws.open = False
                bridge.detach(ws)
                log(f"연결 {ws.cid}: 끊김")

    return Handler


# ───────── 컨트롤러 프로세스
class Procs:
    def __init__(self, build, work, env):
        self.build, self.work, self.env = build, work, env
        self.all = {}

    def start(self, name, *args, stdin=None):
        f = open(os.path.join(self.work, name + ".log"), "a")
        p = subprocess.Popen([os.path.join(self.build, name + "_sim"), *args], stdout=f, stderr=subprocess.STDOUT, env=self.env,
                             stdin=stdin)
        self.all[name] = p
        return p

    def wait_log(self, name, text, timeout):
        path = os.path.join(self.work, name + ".log")
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if text in open(path, errors="replace").read():
                return True
            if self.all[name].poll() is not None:
                return False
            time.sleep(0.05)
        return False

    def stop(self):
        for p in self.all.values():
            if p.poll() is None:
                p.terminate()
        for p in self.all.values():
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                p.kill()


def main():
    ap = argparse.ArgumentParser(description="차량 디스플레이·HUD 웹 ↔ 컨트롤러(Mac 빌드) 중계 서버")
    ap.add_argument("--ride", help="trip.bin, samples_100hz.npy, 또는 주행 기록 폴더. 없으면 가짜 사인파 주행")
    ap.add_argument("--start-s", type=float, default=0, help="npy 주행을 이 초부터 재생")
    ap.add_argument("--speed", type=float, default=1, help="재생 배속 (1 = 실제 속도)")
    ap.add_argument("--p", default="0.95,0.95,0.95,0.95,0.95", help="fake_p3의 위험 확률 P(MISC≥2..6). 실제 모델 아님")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1", help="다른 기기에서 열려면 0.0.0.0")
    ap.add_argument("--build", default=os.path.join(REPO, "controller", "build"))
    ap.add_argument("--verbose", action="store_true", help="HB·MOT 줄까지 출력")
    a = ap.parse_args()

    names = ("p1_acq", "p2_feat", "fake_p3", "p4_policy", "p5_devmgr", "p6_comm")
    missing = [n for n in names if not os.path.exists(os.path.join(a.build, n + "_sim"))]
    if missing:
        print(f"{a.build}에 {', '.join(n + '_sim' for n in missing)}이 없습니다. 먼저 빌드하세요:\n"
              f"  cmake -S controller -B controller/build && cmake --build controller/build -j8", file=sys.stderr)
        return 2

    work = tempfile.mkdtemp(prefix="hudweb", dir="/tmp")  # qnxsim 소켓 경로가 짧아야 한다
    state = os.path.join(work, "state")
    os.makedirs(state)
    trip, seconds, what = prepare_trip(a.ride, work, a.start_s)
    log(f"주행: {what}, {seconds:.0f}초, {a.speed:g}배속")
    log(f"P3: fake_p3 고정 확률 {a.p} (실제 모델 아님)")

    bridge = Bridge(a.verbose)
    procs = Procs(a.build, work, dict(os.environ, QNXSIM_DIR=os.path.join(work, "ipc")))
    stopping = threading.Event()

    def shutdown(*_):
        if stopping.is_set():
            return
        stopping.set()
        procs.stop()
        shutil.rmtree(work, ignore_errors=True)
        log(f"끝. Pi로 {bridge.stats['to_pi']}줄, Pi에서 {bridge.stats['from_pi']}줄 (MOT {bridge.stats['mot']})")
        os._exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    try:
        # 시작 순서는 Pi와 같다: P6 → P5 → P4 → P3 → P2 → P1
        procs.start("p6_comm", "--dev", bridge.path)
        if not procs.wait_log("p6_comm", "p6_comm up", 5):
            raise RuntimeError(f"p6_comm이 뜨지 않음. 로그: {work}/p6_comm.log")
        procs.start("p5_devmgr", "--state", state)
        procs.start("p4_policy", "--config", os.path.join(REPO, "controller", "config"), "--state", state,
                    "--log", os.path.join(work, "cycles.csv"), "--rf")
        procs.start("fake_p3", "--p", a.p)
        if not procs.wait_log("fake_p3", "fake_p3 up", 10):
            raise RuntimeError(f"fake_p3이 뜨지 않음 (P4를 못 찾음). 로그: {work}/fake_p3.log")
        procs.start("p2_feat", "--motion")
        if os.path.exists(os.path.join(a.build, "turn_sig_sim")):
            procs.start("turn_sig", "--stdin", stdin=subprocess.PIPE)
        else:
            log("turn_sig_sim이 없어 깜빡이 흉내는 끔 (controller/build를 다시 빌드)")
        time.sleep(0.5)
    except Exception as e:  # noqa: BLE001
        log(f"시작 실패: {e}")
        procs.stop()
        return 1

    def replay():
        n = 0
        while not stopping.is_set():
            n += 1
            log(f"P1 재생 {n}번째 시작")
            p = procs.start("p1_acq", trip, "--speed", str(a.speed), "--timeout-ms", "200")  # Mac은 실시간 OS가 아님
            rc = p.wait()
            if stopping.is_set():
                return
            log(f"P1 재생 끝 (종료 코드 {rc}). 3초 뒤 처음부터")
            time.sleep(3)

    def watch():
        while not stopping.is_set():
            time.sleep(1)
            for name, p in procs.all.items():
                if name != "p1_acq" and p.poll() is not None:
                    log(f"{name}이 죽음 (종료 코드 {p.returncode}). 로그: {work}/{name}.log → 서버를 다시 시작하세요")
                    return

    tlock = threading.Lock()

    def touch(sensor):
        p = procs.all.get("turn_sig")
        if not p or p.poll() is not None:
            return False
        with tlock:
            try:
                p.stdin.write(f"{sensor}\n".encode())
                p.stdin.flush()
            except OSError:
                return False
        log(f"터치 흉내: 센서{sensor} ({'우회전' if sensor == '1' else '좌회전'})")
        return True

    def keys():  # 이 서버를 띄운 터미널에서 1 / 2 + Enter
        for line in sys.stdin:
            if line.strip() in ("1", "2"):
                touch(line.strip())

    if sys.stdin and sys.stdin.isatty():
        threading.Thread(target=keys, daemon=True).start()
    threading.Thread(target=replay, daemon=True).start()
    threading.Thread(target=watch, daemon=True).start()

    http.server.ThreadingHTTPServer.daemon_threads = True
    http.server.ThreadingHTTPServer.allow_reuse_address = True
    srv = http.server.ThreadingHTTPServer((a.host, a.port), make_handler(bridge, touch))
    log(f"열기: http://localhost:{a.port}/display.html   (프로세스 로그: {work})")
    if "turn_sig" in procs.all:
        log("깜빡이 터치 흉내: 이 터미널에 1(우회전) 또는 2(좌회전) + Enter")
    try:
        srv.serve_forever()
    finally:
        shutdown()


if __name__ == "__main__":
    sys.exit(main())
