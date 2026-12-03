"""발표용 '시스템 구조' 그림 생성기 → docs/architecture/system_figure.html

    python3 docs/architecture/make_system_figure.py            # system_figure.html을 다시 씀

스타일: 회색 묶음 판(APP / Vehicle / AWS Cloud Hub, EC2 한 대에 FastAPI와 주 1회 학습 배치) + 점선 External · Offline, 흰 상자, 얇은 선, 화살표 위 짧은 글. 가로가 짧은 배치.
로고: docs/architecture/figure_logos/*.svg 를 data URI로 HTML 안에 넣는다 (파일 하나로 끝나고 Figma 가져오기에서 안 빠진다).
  출처: devicon (Kotlin, Jetpack Compose, SQLite, PyTorch, FastAPI, Python, Raspberry Pi), simple-icons (Claude),
        aws-icons (S3, CloudFront, EC2: AWS Architecture Icons), microsoft/LightGBM docs/logo, Wikimedia Commons (QNX)
Figma: html.to.design 플러그인으로 HTML 파일을 가져온다. 상자와 글자는 <div>, 화살표는 SVG.
"""
import base64
import html
import math
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
OUT = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "system_figure.html"
LOGOS = HERE / "figure_logos"
E = html.escape
W, H = 1384, 700

INK = "#1F2328"
LINE = "#4B5057"
PURPLE = "#5B3FD0"
GREEN = "#2E7D5B"
BLUE = "#3F51C8"
CLAUDE = "#D97757"


def logo_uri(name, fill=None):
    svg = (LOGOS / f"{name}.svg").read_text(encoding="utf-8")
    if fill:  # simple-icons는 색이 없다
        svg = svg.replace("<svg ", f'<svg fill="{fill}" ', 1)
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


B = []      # div들
A = []      # svg 화살표


def div(cls, x, y, w=None, h=None, inner="", style=""):
    st = f"left:{x}px;top:{y}px;"
    if w is not None:
        st += f"width:{w}px;"
    if h is not None:
        st += f"height:{h}px;"
    B.append(f'<div class="{cls}" style="{st}{style}">{inner}</div>')


def img(name, x, y, h, fill=None, w=None):
    ws = f"width:{w}px;" if w else ""
    B.append(f'<img class="logo" src="{logo_uri(name, fill)}" alt="{name}" style="left:{x}px;top:{y}px;height:{h}px;{ws}">')


def label(x, y, s, cls="lbl", align="center", w=200, color=None):
    left = x - w / 2 if align == "center" else (x - w if align == "right" else x)
    c = f";color:{color}" if color else ""
    div(cls, round(left), y, w, None, s, f"text-align:{align}{c}")


def node(x, y, w, h, title, cls="box"):
    div(cls, x, y, w, h, f"<span>{title}</span>")


def head(p, q, L=9, half=5):
    a = math.atan2(q[1] - p[1], q[0] - p[0])
    bx, by = q[0] - L * math.cos(a), q[1] - L * math.sin(a)
    px, py = -math.sin(a) * half, math.cos(a) * half
    return f'<polygon points="{q[0]:.1f},{q[1]:.1f} {bx + px:.1f},{by + py:.1f} {bx - px:.1f},{by - py:.1f}" fill="{LINE}"/>'


def arrow(pts, both=False):
    def trim(p, q, L=8):
        a = math.atan2(q[1] - p[1], q[0] - p[0])
        return (q[0] - L * math.cos(a), q[1] - L * math.sin(a))
    P = list(pts)
    P[-1] = trim(pts[-2], pts[-1])
    if both:
        P[0] = trim(pts[1], pts[0])
    d = "M " + " L ".join(f"{x:.1f} {y:.1f}" for x, y in P)
    A.append(f'<path d="{d}" fill="none" stroke="{LINE}" stroke-width="1.4" stroke-linejoin="round"/>')
    A.append(head(pts[-2], pts[-1]))
    if both:
        A.append(head(pts[1], pts[0]))


# ---------------------------------------------------------------- 회색 묶음 판
GREY = "#F1F2F4"
div("panel", 16, 16, 264, 168)            # APP / HUD
div("panel", 296, 16, 220, H - 32)        # Vehicle (세로) ┐ 두 판을 겹쳐 ㄱ자 모양
div("panel", 16, 200, 500, H - 216)       # Vehicle (아래) ┘
div("panel", 600, 16, 180, H - 32)        # AWS Cloud Hub (세로: S3, API 서버) ┐ 두 판을 겹쳐 ㄱ자 모양
div("panel", 600, 16, 768, 300)           # AWS Cloud Hub (위: 학습 배치)    ┘
div("panel ext", 880, 404, 488, H - 420)  # External · Offline

# ================================================================ CLIENT
# 앱 · HUD
label(32, 28, "APP / HUD (WEB)", "ptitle", "left", 220, BLUE)
div("card", 32, 60, 232, 108)
img("kotlin", 46, 92, 28)
label(82, 91, "Kotlin", "logoword", "left", 90)
img("compose", 180, 70, 44)
label(202, 120, "Jetpack Compose", "logocap", "center", 120)

# IMU
label(312, 28, "Vehicle", "ptitle", "left", 180)
div("card", 312, 60, 188, 96, "<span>IMU sensor</span>", "display:flex;align-items:center;justify-content:center;font-size:15px;font-weight:600")
arrow([(420, 156), (420, 270)])
label(412, 172, "I²C protocol", "lbl b", "right", 120)

# 라즈베리 파이 (QNX)
div("card", 36, 216, 460, H - 248)
label(80, 230, "QNX OS on Raspberry Pi 4", "ptitle", "left", 220)
img("qnx", 296, 228, 22)
img("rpi", 356, 224, 26)
node(80, 270, 360, 52, "Feature engineering")
arrow([(260, 322), (260, 360)])
label(270, 326, "features", "lbl", "left", 120)
label(270, 342, "QNX IPC", "lbl p", "left", 120)
node(80, 360, 360, 52, "Inference")
arrow([(260, 412), (260, 450)])
label(270, 416, "risk", "lbl", "left", 120)
label(270, 432, "QNX IPC", "lbl p", "left", 120)
node(80, 450, 360, 52, "Device control")
arrow([(260, 502), (260, 540)])
label(270, 506, "ride events", "lbl", "left", 120)
label(270, 522, "QNX IPC", "lbl p", "left", 120)
div("cyl", 106, 540, 308, 110, f'<img src="{logo_uri("sqlite")}" alt="sqlite" style="height:52px"><span>SQLite</span>', "flex-direction:row;gap:8px")

# 앱 ↔ 장치 제어
arrow([(58, 168), (58, 476), (80, 476)], both=True)
label(66, 176, "Bluetooth LE", "lbl b", "left", 110)

# ================================================================ AWS
label(616, 28, "AWS Cloud Hub", "ptitle", "left", 160)
div("card", 612, 60, 156, H - 92)
img("s3", 662, 372, 56)
label(724, 392, "S3", "ntitle", "left", 40)

# 차 ↔ S3
arrow([(662, 386), (440, 386)])                      # S3 → Inference
label(548, 348, "Model polling", "lbl b", "center", 110)
label(548, 364, "REST · HTTPS", "lbl p", "center", 120)
arrow([(414, 595), (580, 595), (580, 416), (662, 416)])   # SQLite → S3
label(572, 478, "Log upload", "lbl b", "right", 100)
label(572, 496, "REST · HTTPS", "lbl p", "right", 120)

# EC2 한 대: FastAPI + 주 1회 학습 배치
div("inner", 800, 40, 552, 266)
img("ec2", 812, 50, 22)
label(840, 52, "EC2 instance", "group", "left", 120)
div("card", 814, 124, 108, 104)
img("fastapi", 844, 136, 48)
label(868, 196, "FastAPI", "ntitle", "center", 100)
arrow([(922, 176), (940, 176)])                      # FastAPI(색인) → 학습

# S3 ↔ EC2
arrow([(680, 372), (680, 176), (814, 176)], both=True)
label(747, 156, "ride logs", "lbl", "center", 100)
label(747, 182, "AWS SDK", "lbl p", "center", 80)
arrow([(940, 270), (700, 270), (700, 372)])
label(870, 248, "model releases", "lbl", "center", 120)
label(870, 276, "AWS SDK", "lbl p", "center", 80)

# ================================================================ 학습 (같은 EC2)
div("card purple", 940, 52, 404, 246)
label(954, 62, "Training · weekly batch", "ptitle", "left", 220, PURPLE)
label(954, 88, "In-context model", "group", "left", 130)
img("pytorch_wm", 1072, 84, 18)
div("box2", 954, 108, 170, 56, "<div style='text-align:center'><b>Feature encoder</b><i>FT-Transformer/MLP</i></div>")
arrow([(1124, 136), (1150, 136)])
div("box2", 1150, 108, 180, 56, "<div style='text-align:center'><b>Context model</b><i>Attention / GRU</i></div>")
label(954, 174, "Few-shot model", "group", "left", 200)
div("box2", 954, 194, 170, 76, f'<img src="{logo_uri("lgbm")}" alt="lightgbm" style="width:130px">')
arrow([(1124, 232), (1150, 232)])
node(1150, 208, 180, 48, "Gate", "box sm")

# ================================================================ 외부 · 오프라인 (합성 데이터)
label(896, 416, "External · Offline", "ptitle", "left", 200, GREEN)
div("card row", 896, 452, 456, 48, "<span>Synthetic rides</span>")
arrow([(1124, 452), (1124, 298)])                    # 합성 주행 → 학습 (AWS 안으로)
label(1134, 356, "NPZ files", "lbl", "left", 100)
label(1134, 372, "upload to AWS", "lbl p", "left", 120)
div("card row", 896, 530, 456, 48, "<span>Python simulator</span>")
img("python", 1310, 538, 32)
arrow([(1124, 530), (1124, 500)])
div("card row", 896, 608, 456, 48, "<span>Claude API</span>")
img("claude", 1311, 617, 30, fill=CLAUDE)
arrow([(1124, 608), (1124, 578)])                    # Claude → simulator
label(1134, 586, "scenario · Claude API (JSON)", "lbl", "left", 200)

page = f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<title>MerMaid 시스템 구조</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap">
<style>
  html, body {{ margin: 0; padding: 0; background: #fff; }}
  .canvas {{ position: relative; width: {W}px; height: {H}px; background: #fff; overflow: hidden;
            font-family: Inter, "Helvetica Neue", Arial, sans-serif; color: {INK}; }}
  .canvas > div, .canvas > img {{ position: absolute; box-sizing: border-box; }}
  .panel {{ background: #F1F2F4; border-radius: 14px; }}
  .card {{ background: #fff; border: 1.2px solid #D3D6DB; border-radius: 8px; }}
  .card.purple {{ border: 1.6px solid {PURPLE}; }}
  .card.row {{ display: flex; align-items: center; padding-left: 18px; font-size: 15px; font-weight: 600; }}
  .panel.ext {{ background: #fff; border: 1.4px dashed #9CA1A8; }}
  .inner {{ border: 1.2px solid #9DBFB0; background: #EEF5F2; border-radius: 6px; }}
  .ptitle {{ font-size: 15px; font-weight: 600; }}
  .group {{ font-size: 13px; font-weight: 600; color: #5F656D; }}
  .box {{ border: 1.2px solid #8E949B; background: #fff; display: flex; align-items: center; justify-content: center;
          font-size: 15px; font-weight: 600; }}
  .box.sm {{ font-size: 13.5px; }}
  .box, .box2 {{ border-radius: 6px; }}
  .box2 {{ border: 1.2px solid #8E949B; background: #fff; display: flex; align-items: center; justify-content: center; }}
  .box2 b {{ display: block; font-size: 13px; font-weight: 600; }}
  .box2 i {{ display: block; font-style: normal; font-size: 12px; color: #3D4249; margin-top: 1px; }}
  .cyl {{ border: 1.2px solid #8E949B; background: #F3F4F6; border-radius: 154px / 18px; display: flex;
          flex-direction: column; align-items: center; justify-content: center; gap: 6px; }}
  .cyl span {{ font-size: 22px; font-weight: 500; font-family: Georgia, "Times New Roman", serif; color: #0F4C81; }}
  .cyl em {{ font-style: normal; font-size: 13px; color: #5F656D; margin-top: -4px; }}
  .ntitle {{ font-size: 14px; font-weight: 600; }}
  .logoword {{ font-size: 22px; font-weight: 600; letter-spacing: -0.3px; }}
  .logocap {{ font-size: 11px; font-weight: 500; color: #3D4249; }}
  .lbl {{ font-size: 12.5px; color: #3D4249; line-height: 1.3; }}
  .lbl.p {{ color: #6A7078; font-size: 11.5px; }}
  .lbl.b {{ font-weight: 600; color: {INK}; }}
  .arrows {{ position: absolute; left: 0; top: 0; }}
</style>
</head>
<body>
<div class="canvas">
{chr(10).join(B)}
<svg class="arrows" width="{W}" height="{H}" viewBox="0 0 {W} {H}">
{chr(10).join(A)}
</svg>
</div>
</body>
</html>
"""
OUT.write_text(page, encoding="utf-8")
print(f"wrote {OUT}")
