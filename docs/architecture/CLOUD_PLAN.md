# 클라우드·서버 구현 계획 (최종 아키텍처 기준, 검토용)

- 작성일: 2026-11-28, 브랜치 `feat/v3-context` (커밋 4dabe4d) 기준
- 이 문서는 **계획만** 다룬다. 코드는 아직 바꾸지 않았다.
- 기준 그림: 사용자가 정한 최종 아키텍처 두 장 (2026-11-28).
  - **그림 A — LightGBM (V1):** 출력은 멀미 확률 P(MISC ≥ k).
  - **그림 B — 문맥 모델 (V3):** MLP+GRU 또는 FT+어텐션, 반응 라벨(승객이 기기를 켜고 끄는 기록)을 쓴다.
- 함께 본 문서: [CLOUD.md](CLOUD.md)(사용자 초안), [SPEC.md](SPEC.md), [ARCHITECTURE.html](ARCHITECTURE.html), `docs/controller/DATA_LOGGING.md` §8~12, 최종 보고서 III-I.
- 크기 표시(1인 기준): **S** 2일 이하, **M** 3~5일, **L** 1~2주, **XL** 2주 넘게.

## 0. 한눈에

두 그림 모두 서버는 **EC2 인스턴스 한 대**다. 차는 인터넷 없이 돌고, 주행 사이에 로그를 올리고 새 모델을 받는다.

| | 그림 A (LightGBM, MISC) | 그림 B (문맥 모델, 반응 라벨) |
|---|---|---|
| 차 → 서버 | P8이 REST API로 **로그 서버(FastAPI)**에 주행 파일 업로드 | 주행 로그를 REST API로 **S3에 바로** 업로드 ("high-volume, scalable ingest") |
| 서버 → 차 | 로그 서버가 model release를 내려줌 | **CloudFront**(CDN)로 모델 배포 |
| 서버 안 | FastAPI + **PostgreSQL** | FastAPI + **DuckDB**, 저장 형식 **Parquet**(주행 로그, 피처), **PyTorch 학습(주 1회 배치)** |
| 원본 보관 | 그림에 S3 없음 → EC2 디스크 | **S3**: ride logs(원본), models(백업) |
| 학습 | 서버 밖 (Model: LightGBM, FT-Transformer). 결과를 서버로 올림 | EC2 안 PyTorch 주 1회 배치 |
| 합성 데이터 | Claude API → Simulator → Model: 시뮬레이터 수치를 실차 분포에 맞춤 (A3) | Claude API(prompts) → world Simulator(persons · scenarios) → **S3**(synthetic rides): V3 때의 world 방식 (B6) |

남은 일은 "두 그림이 같이 쓰는 조각"(인증, P8, release·manifest, 실차 라벨)과 "그림마다 다른 조각"으로 나뉜다.

권하는 순서:

1. **공통 기초 (AWS 없이, 지금 시작 가능, 약 3주):** 기기별 인증, release·manifest, 실행 기록 레지스트리, 실차 라벨 만들기, 차의 고정 `state/`·`deploy/` 폴더. 모두 지금의 `docker compose`로 개발한다.
2. **그림 A를 EC2에 (약 2~3주):** 이미 있는 로그 서버를 거의 그대로 올리고, P8 업로드와 모델 받기를 붙인다. 끝에서 끝까지 도는 첫 시스템이다.
3. **그림 B로 넓히기 (약 5~7주):** S3 직접 업로드, Parquet + DuckDB, CloudFront 배포, EC2 학습 배치, Claude world 생성, V3 토큰 관리.

그림 A를 거치지 않고 바로 B로 갈 수도 있다 (D-1). A를 먼저 권하는 이유: 서버 코드가 거의 다 있어 짧게 끝나고, P8·인증·release 같은 공통 조각을 실차에서 먼저 검증할 수 있다.

## 1. 그림과 저장소 비교

### 1-1. 공통 (차 쪽 포함)

| 조각 | 그림 | 저장소 | 상태 |
|---|---|---|---|
| P1~P7 | P1 IMU, P2~P6 제어, P7 로거, 주행 파일 (B는 Featurize / Inference / Device control / SQLite log로 묶어 그림) | `controller/qnx/p1_acq` ~ `p7_logger` | **있음** |
| 앱 · HUD | Kotlin + Jetpack Compose, BLE-UART 브리지 | `apps/android`, `apps/hud-web`, `firmware/bridge` | **있음** |
| P8 sync agent | 닫힌 주행 → 업로드, 받은 모델 → `deployed model`, 시작할 때 읽음 | 없음. `server/tools/collect_logs.py`(Mac이 SSH로 가져옴), `--push-calib` | **수동만** |
| deployed model | 차의 배포 폴더, 시작할 때 읽음 | `~/mermaid/deploy/` + `controller/bringup/deploy.sh`, Mac에서 `ml/release.py push` (C3a, 2026-12-01) | **있음 (수동 push, Pi 미확인)** |
| 인증 | (그림에 없음) | API 키 하나 (`MERMAID_API_KEY`) | **없음** |
| 모델 release | A: "model releases", B: CloudFront "download model" | `ml/release.py build`: release.json + FILES + models/ + config/ (서버 쪽 없음) | **폴더 모양만** |
| 실행 기록 | (그림에 없음) | `ml/runs.py`: 노트북마다 `ml/out/runs/vNNN`, Mac과 Nebius에서 번호가 겹칠 수 있음 | **로컬만** |

### 1-2. 그림 A

| 조각 | 그림 | 저장소 | 상태 |
|---|---|---|---|
| 로그 서버 | EC2 안 FastAPI + PostgreSQL | `server/app.py`, `server/db.py`, `compose.yaml` (PostgreSQL + SeaweedFS + api) | **있음 (로컬)** |
| 원본 저장 | 그림에 따로 없음 | `STORAGE_URL` 기본값 = 폴더. EC2 디스크(EBS)에 둘 수 있음 | 코드는 있음, 백업 없음 |
| EC2 배포 | AWS Cloud EC2 instance | 없음 (계정, 도메인, HTTPS 미정) | **없음** |
| 모델 학습 | 서버 밖 Model 블록 (LightGBM, FT-Transformer) + Synthetic data | `ml/train/train.py`(LightGBM), 시뮬레이터 | **있음** (서버로 올리는 길만 없음) |
| 실차 MISC 라벨 | (학습 입력) | `build_real.py`에 `--source mermaid` 없음 (DATA_LOGGING §10, 6단계) | **없음** |
| Claude API | 시뮬레이터 설정 제안 | 브랜치 `feat/ml-synthetic-data-loop`(`ml/synth/`, 요약 통계 → `sim_config` 패치 → KS), 머지 안 됨 | **브랜치에만** |

### 1-3. 그림 B

| 조각 | 그림 | 저장소 | 상태 |
|---|---|---|---|
| S3 직접 업로드 | 차 → S3 "upload log" | 없음. 지금은 서버가 파일을 받아 검증한 뒤 S3에 씀 (`storage.put_new`) | **없음** |
| S3 | ride logs, models (원본, 모델 백업) | `server/storage.py`(rides/만, 조건부 쓰기, 버전 관리) | **일부** |
| Parquet | 주행 로그, 피처 저장 형식 | `server/parquet_db.py`: 주행 파일 → 표 7개 Parquet (B3, 2026-11-30) | **있음 (로컬)** |
| DuckDB | FastAPI 옆 질의 엔진 | `DATABASE_URL=parquet:///DIR`로 SQL 색인과 바꿔 씀, `query` 명령 (B3) | **있음 (로컬)** |
| PyTorch 학습 | EC2 안, 주 1회 배치 | `ml/experiments/v6`(world6), `v7`(GPU, Nebius), `export_ctx.py`(C++ 내보내기). 예약 실행·서버 연결 없음 | **실험만** |
| 반응 라벨 | 이벤트 기록에서 만듦 | 차: `controller/common/ctx_label.*`, P4가 입력을 ctx `LAB_CYC`·`LAB_EV`로 남김. 서버: `server/reaction_labels.py`(주행 파일·Parquet → 촘촘한 라벨 + 토큰, C++와 같은지 시험) (C4 B, 2026-12-01) | **있음 (로컬)** |
| CloudFront | CDN · model distribution | 없음 | **없음** |
| Synthetic world → S3 | Claude API(prompts) → Simulator(persons · scenarios) → S3 | `ml/experiments/v6/world6.py`, `v7/world7.py`(사람·상황·반응 라벨). 사람·상황 명세(`WORLD`·`HABIT` 범위, 습관, 일정)와 그것을 뽑는 코드는 설계 때 Claude에 프롬프트로 만들어 코드에 고정함. 생성할 때마다 Claude API를 부르지는 않음. S3 연결 없음 | **있음 (오프라인 · 고정 명세)** |
| V3 문맥 토큰 | (그림에 없음. Inference 안) | 차의 `state/ctx/<승객>.ctx`. 모델이 바뀌면 요약 차원이 달라 읽지 않음 | **차만** |

### 1-4. 이전 설계와 달라진 점

- CLOUD.md 초안과 최종 보고서 그림은 **Fargate + RDS + ALB + NAT + EventBridge**였다. 최종 그림은 둘 다 **EC2 한 대**다. 보고서 III-I의 그림과 글, CLOUD.md는 나중에 맞춰야 한다 (이 계획에서는 고치지 않음).
- 그림 B는 PostgreSQL 대신 **DuckDB + Parquet**이다. 지금 서버의 색인 코드(`server/db.py`)를 그대로 쓸 수 없다 (B3).
- 그림 B는 업로드가 **서버를 거치지 않고 S3로** 간다. 지금은 서버가 받으면서 검증하는데, 그 검증이 업로드 뒤로 옮겨진다 (B2).
- Claude API가 최종 그림의 일부다. 이전에는 "나중"이었다. 쓰임이 그림마다 다르다: A는 시뮬레이터 수치 보정(요약 통계 → 설정 패치), B는 world의 사람·상황 생성.
- **V2(차별 LightGBM + 월간 게이트)는 두 그림 어디에도 없다.** 계속 할지 정해야 한다 (D-2). 하게 되면 자리는 그림 B의 EC2 배치다.

### 1-5. 저장소에서 찾은 확인 필요 사항

- `start.sh`는 실행마다 `out/drive_<시각>/`을 만들고 `run_live.sh`는 그 안의 `state/`를 쓴다. 그러면 프로필, 허용도, 개인 보정, V3 토큰이 **다음 시작에 이어지지 않는 것으로 보인다.** P8이 쓸 고정 위치가 먼저 필요하다 (C3). → **2026-12-01 고침 (C3a):** 고정 `state/`·`logs/`·`deploy/`. 실제 주행 파일 3개의 ride_id가 모두 `pi01-00001-001`로 겹쳐 있던 것도 이것 때문이었다 (P7 `session_count`가 주행 폴더마다 새로 생김).
- P4 문턱은 `--config` 폴더에서 읽는다. release에는 모델과 함께 `config/`(문턱, 정책)를 넣어야 모델과 문턱이 어긋나지 않는다.
- 주행 파일의 `model_version`은 모델 경로에서 뽑는다 (`log_messages.hpp` `model_version_from_path`). 경로가 `deploy/releases/<id>/models`가 되면 release id가 나오도록 맞춘다.
- Pi 4에는 RTC가 없다. NTP로 시각을 맞추기 전에는 HTTPS 인증서 검사가 실패한다. P8은 시각 확인부터 해야 한다.

## 2. 공통 조각 (두 그림 모두)

### C1. 기기별 인증 — M

**목적.** EC2를 인터넷에 열기 전에 API 키 하나를 기기별 키와 관리자 키로 나눈다.

**접점.** `server/app.py`의 `auth`, `collect_logs.py --key`, P8.

**설계안.**
- 기기마다 무작위 32바이트 토큰, 서버에는 해시만. 차에는 `state/device.key`(0600). 헤더 `Authorization: Bearer <토큰>`.
- 역할 **device**: 자기 `device_id`로 시작하는 `ride_id`만 올리기(`pi01-…`), 자기 manifest·status만. 역할 **admin**: 나머지 (개발자 CLI, 학습 배치).
- 도구: `python -m server.devices add pi01 | revoke | rotate`. 지금 `MERMAID_API_KEY`는 admin 키로 남겨 로컬 시험이 그대로 돈다.
- 그림 B의 S3 직접 업로드와 CloudFront 다운로드도 이 토큰으로 FastAPI에서 **서명 URL을 받아** 쓴다. 차에 AWS 자격 증명을 두지 않는다.

### C2. release · manifest와 실행 기록 레지스트리 — L

**목적.** "이 차는 어떤 모델·문턱·보정을 써야 하나"를 manifest 하나로 알려 주고, 개발자가 보고서를 보고 promote하거나 되돌린다. Mac·Nebius·EC2에서 만든 모델을 한곳에 모은다.

**접점.** `ml/runs.py`, `run.json`, P3의 `models.json` `kind`(`misc5` = A, `ctx_gru`/`ctx_attn` = B), P4 `--config`, P8.

**설계안.**

- **실행 기록:** 로컬은 지금처럼 `vNNN`. 공유할 때 `python3 ml/runs.py push v023` → 전역 ID `<YYYYMMDD>-<호스트>-<vNNN>` (예: `20261128-nebius-v023`). 같은 ID가 이미 있으면 거부 (덮어쓰지 않는 규칙). 기본으로 모델·문턱·보고서만 올리고, 큰 데이터셋은 `--with-data`. 저장 위치는 A면 EC2 디스크, B면 S3 `runs/`.
- **release 폴더** (한 번 쓰면 바뀌지 않음):

  ```
  release.json   { release_id, model_run, model_kind, feature_order_version, files: [{path, sha256, size}], note }
  models/        models.json + 모델 파일 (A: LightGBM txt 5개, B: 문맥 모델 가중치)
  config/        thresholds.json, policy.json (P4 --config)
  ```

- **API**

  | 메서드 | 경로 | 역할 | 하는 일 |
  |---|---|---|---|
  | POST | `/api/runs` | admin | run 등록 |
  | POST | `/api/releases` | admin | run으로 release 만들기, draft |
  | POST | `/api/releases/{id}/promote` | admin | `{device: "pi01" \| null(전체)}`, previous 기록 |
  | POST | `/api/devices/{id}/rollback` | admin | 그 차를 previous로 |
  | GET | `/api/devices/{id}/manifest` | device | release, 파일 URL, 보정 a·b. `ETag`로 안 바뀌면 304 |
  | POST | `/api/devices/{id}/status` | device | 적용한 release, 되돌림 여부, 남은 공간, 못 올린 주행 수 |

- 파일 URL: **A**는 FastAPI가 직접 내려준다(`/api/releases/{id}/files/...`, LightGBM 모델은 몇 MB). **B**는 CloudFront 서명 URL (B5).
- 개발자 CLI `python -m server.admin`: `release create --run …`, `promote`, `rollback`, `devices`. 웹 화면 없이 이것으로 시작한다.
- **feature_order 규칙 (CLOUD.md 규칙 3):** 차가 status로 알린 컨트롤러의 `feature_order_version`과 다른 release는 그 차에 배정하지 않는다. P8과 P3도 한 번 더 확인한다.
- 사람이 promote한다 (CLOUD.md 규칙 4). 개인 보정(A의 a·b)은 안전 범위 안이면 자동.

### C3. P8 sync agent (차) — L

**목적.** `collect_logs.py`, `--push-calib`, `start.sh` 모델 경로 수정을 차가 스스로 한다. 인터넷 없이도 차는 돈다.

**접점.** P7 주행 폴더(`.open.sqlite`, `.sqlite`, `.uploaded`), `state/calib/`(P4가 읽음), `state/ctx/`(P3, B), `start.sh`·`run_live.sh`의 `MODELS`·`CONFIG`, C2 manifest.

**차의 폴더.**

```
~/mermaid/
  state/                 고정 위치 (지금은 주행 폴더마다 새로 생김. 먼저 고친다)
    device.key
    calib/<phone>.json   P8이 씀 (임시 → rename), P4가 읽음 (A)
    ctx/<승객>.ctx        P3가 씀, 새 모델이면 P8이 바꿈 (B, B7)
  deploy/                그림의 "deployed model"
    releases/<id>/       models/, config/, release.json
    CURRENT, PREVIOUS    release id 한 줄 (임시 → rename)
```

**한 바퀴** (네트워크가 될 때, 15분마다):
1. 시각 확인 (NTP). 맞지 않으면 아무것도 하지 않는다.
2. 업로드: `.uploaded` 없는 닫힌 파일만. A는 `POST /api/rides`(지금 API 그대로). B는 서명 URL을 받아 S3로 (B2). 성공해야 `.uploaded`를 만든다. P7은 공간이 모자라면 `.uploaded`인 것만 지운다.
3. manifest (`If-None-Match`). 보정이 바뀌면 `state/calib/`에 쓴다.
4. release가 바뀌면 `releases/<id>.part/`에 받고 sha256과 `feature_order_version`을 확인한 뒤 rename. **`.open.sqlite`가 없을 때만** `PREVIOUS ← CURRENT`, `CURRENT ← id`. 새 모델은 다음 시작부터.
5. status 보고.

`start.sh`: `MODELS=deploy/releases/$(cat CURRENT)/models`, `CONFIG=…/config`. P3가 20초 안에 모델을 못 읽으면 PREVIOUS로 다시 띄우고 다음 status에 알린다 (그림의 "loaded at start").

- 구현 (D-8): QNX SDP에 OpenSSL이 있으면 C++ + libcurl로 `controller/qnx/p8_sync.cpp`. 보드에 `curl`이 있으면 셸 스크립트로 먼저. 제어 경로(P1~P6)와 IPC로 엮지 않고, 주행 중인지는 `.open.sqlite`로만 판단한다. 가장 낮은 우선순위.
- 데이터 양: 한 시간 주행 약 10 MB (DATA_LOGGING §6-6).
- `collect_logs.py`는 수동 대체 길로 남긴다.

**순서.** (a) 고정 `state/`·`deploy/` + `start.sh` (S, AWS 없이) → (b) 업로드 → (c) manifest·보정 → (d) release 받기와 되돌리기.

### C4. 실차 주행을 학습 데이터로 — M (A) / M (B)

**목적.** 서버에 쌓인 주행 파일을 학습·평가 입력으로 바꾼다. 라벨은 그림마다 다르다.

| | 그림 A: MISC 라벨 | 그림 B: 반응 라벨 |
|---|---|---|
| 정답 | 앱의 MISC 입력(M08 SYM): 주기 t의 y_k = (t, t+300] 안 MISC ≥ k, 없으면 NaN (DATA_LOGGING §10) | 이벤트 기록(OVR, 자동 켜짐): 켜기 전 5분 = 1, 켤 수 있었는데 안 켬 = 0, 답이 분명하지 않으면 라벨 없음 (보고서 III) |
| 만드는 곳 | `build_real.py --source mermaid` (npz) + `train.py` NaN 라벨 처리 | Python 라벨 빌더. 차의 `ctx_label.cpp`와 같은 규칙으로 옮기고 같은 결과인지 시험 (`controller/tests/ctx_sim_test.py`가 출발점) |
| 피처 | `recompute`(C++ `featurize`) 또는 `board`(`infer.x`) | 같음. 결과는 Parquet (B3) |
| 주의 | 기기가 켜진 구간은 멀미가 줄어 라벨이 바뀐다. 표시 칸을 두고 학습에서 어떻게 할지는 ML에서 정함 (D-10) | 라벨 자체가 개입 기록이라 위 문제가 규칙에 들어 있음 |

공통: `run.json` inputs에 ride_id·sha256 목록을 남긴다. `person_id` = 폰 ID.

## 3. 그림 A 전용 조각

### A1. EC2에 로그 서버 올리기 — M

**목적.** 지금 `compose.yaml`(api + PostgreSQL)을 EC2 한 대에서 돌린다.

**설계안.**
- EC2: t4g.small(ARM, 2 GB) 또는 t3.small(x86). Docker + compose. 서울 리전. 탄력적 IP 1개.
- 그림 A에는 S3가 없으므로 `STORAGE_URL`은 비워 **EC2 디스크(EBS)의 폴더**에 주행 파일을 둔다 (지금 코드의 기본 동작). compose의 `s3`, `s3-init`(SeaweedFS)은 빼거나 그대로 둘 수 있다. 빼면 서비스가 하나 줄어 단순하다.
- PostgreSQL은 같은 인스턴스의 컨테이너 (RDS 아님).
- HTTPS: 컨테이너 앞에 Caddy(또는 nginx + certbot). Let's Encrypt 인증서에는 **도메인**이 필요하다 (D-4). 보안 그룹은 443만 열고, 관리는 SSH 대신 SSM Session Manager.
- **백업이 가장 큰 구멍이다.** S3가 없으면 주행 파일 원본이 EBS 한 곳에만 있고, 차는 `.uploaded`인 파일을 공간이 모자랄 때 지운다. 최소한 EBS 스냅샷을 매일(Data Lifecycle Manager, 7~30일 보관) + `pg_dump`를 매일 둔다. PostgreSQL은 주행 파일에서 `python -m server.reindex`로 다시 만들 수 있으므로 원본 파일 보존이 우선이다.
- 배포: 처음에는 EC2에서 `git pull && docker compose up -d --build`. 나중에 GitHub Actions.
- 수동 경로가 먼저 돈다: P8 전에도 `collect_logs.py --server https://…`로 EC2에 올릴 수 있다.

### A2. 학습 결과를 서버로 — S

**목적.** 그림 A의 Model 블록(LightGBM, FT-Transformer)은 서버 밖이다. Mac이나 Nebius에서 학습한 모델을 `runs.py push` → `release create` → `promote`로 차까지 보낸다 (C2).

- 실차 재학습: EC2에서 `server.storage pull`로 주행 파일을 받아 학습 PC에서 C4(A) → `train.py` → push.
- 개인 보정(`fit_calib.py`)은 가벼워서 EC2에서 돌려도 된다: `docker compose run --rm worker python3 ml/personal/fit_calib.py …`를 cron으로 매일. 결과는 manifest의 `calib`로.

### A3. Claude 시뮬레이터 보정 루프 (그림 A) — M

**목적.** 그림 A의 Claude API → Simulator → Model. V1 시뮬레이터(`ml/simulator`, MISC 라벨)의 운전·노면 수치를 실차 분포에 맞춘다. 그림 B의 합성 데이터(world, B6)와는 다른 것이다.

**이미 있는 것.** 머지되지 않은 브랜치 `feat/ml-synthetic-data-loop` (커밋 6e75532, "step 1"): `ml/synth/loop.py`, `propose.py`, `patch.py`, `bounds.json`, `summarize.py`, 시험 `ml/tests/test_synth.py`.
지금 설정으로 작은 데이터셋 → `calibrate.py`(피처 KS) → 요약 통계와 바꿀 수 있는 값을 Claude에 보냄 → Claude가 `sim_config.json` 변경 후보를 JSON으로 → `bounds.json` 검사 → 후보마다 데이터셋·KS → BATON KS가 줄고 comma2k19가 나빠지지 않은 것만 다음 기준. `adopt`로만 `ml/simulator/`가 바뀌고 자동 배포는 없다. 기준 데이터는 지금 공개 데이터(BATON, comma2k19)다.

**남은 일.**
- 브랜치 머지 (main과 충돌 확인, 시험 통과).
- 2단계: 실차 주행(C4 A의 npz)을 세 번째 기준 데이터로 더한다 (DATA_LOGGING §11). Claude에게는 피처 분포 요약만 보내고 원본 샘플, 주행별 행, MSSQ·MISC 개인 값, 기기 ID는 보내지 않는다.
- 학습 PC에서 돈다 (그림 A에서 Model과 Synthetic data는 서버 밖). API 키는 환경 변수, 저장소에 두지 않음.

## 4. 그림 B 전용 조각

### B1. S3 버킷 — S

```
s3://<버킷>/
  rides/raw/<device>/<ride_id>.sqlite     원본 (차가 직접 올림, 바뀌지 않음)
  rides/quarantine/<ride_id>.sqlite       검증 실패
  parquet/<표>/device=<id>/date=<YYYY-MM-DD>/<ride_id>.parquet
  synthetic/<run_id>/...                  시뮬레이터 결과
  runs/<전역 ID>/...                      실행 기록 (C2)
  releases/<release_id>/...               배포 파일 (CloudFront 원본)
  backup/                                 상태 DB 사본 (B3)
```

- 버전 관리 켬, 공개 차단, SSE-S3. 원본은 30일 뒤 Standard-IA (학습이 계속 읽으므로 Glacier는 쓰지 않음).
- EC2는 IAM 인스턴스 역할로 접근 (액세스 키 없음). S3 게이트웨이 엔드포인트(무료).

### B2. S3 직접 업로드와 받은 뒤 처리 — M

**목적.** 그림 B의 "upload log": 차가 서버를 거치지 않고 S3에 올린다. EC2가 큰 파일을 중계하지 않는다.

**설계안.**
1. P8 → `POST /api/uploads {ride_id, sha256, size}` (기기 토큰). FastAPI가 `ride_id`가 그 기기 것인지, 이미 있는지 확인하고 **미리 서명한 S3 업로드**를 돌려준다. 미리 서명한 POST 정책으로 키(`rides/raw/<device>/<ride_id>.sqlite`)와 크기 범위를 고정하고, `x-amz-checksum-sha256`으로 S3가 내용 해시를 확인하게 한다. 같은 키에 덮어쓰지 않게 조건부 쓰기를 쓴다 (지금 `storage.put_new`와 같은 원칙).
2. P8 → S3 업로드.
3. P8 → `POST /api/uploads/{ride_id}/complete`. FastAPI가 S3에서 파일을 읽어 지금과 같은 검증(`RideFile.validate`: 이름, schema_version, integrity_check, 필수 표, 닫힌 파일)을 하고, 통과하면 Parquet로 바꿔(B3) 색인에 넣는다. 실패하면 `quarantine/`으로 옮기고 422.
4. 200/201이면 P8이 `.uploaded`를 만든다.

- 다시 보내도 같은 결과(멱등): 같은 sha256이면 `exists`, 다른 내용이면 409. 지금 API 규칙 그대로.
- `complete` 대신 S3 이벤트 → SQS → EC2가 처리하는 방식도 있지만, 차가 결과를 알아야 `.uploaded`를 만들 수 있으므로 `complete`가 단순하다.
- 서명 URL은 서버가 서명하므로 차의 시계는 서명에 영향이 없다. 다만 TLS 인증서 검사 때문에 시각은 맞아야 한다 (C3 1단계).
- 지금 `POST /api/rides`(서버가 직접 받음)는 수동 도구와 시험용으로 남긴다.

### B3. Parquet + DuckDB 색인 — L

**목적.** 그림 B의 저장 형식(Parquet)과 질의 엔진(DuckDB). 학습 배치가 피처·라벨을 한 번에 읽고, FastAPI가 주행 목록과 10초 기록을 돌려준다.

**설계안.**
- 주행 하나를 받으면 SQLite 표를 Parquet 파일로 바꾼다: `rides`(요약 한 줄), `cycles`(주기별 확률·입력 `infer.x`), `decisions`, `events`(OVR, SCR, PROF, SYM…), `labels`, `samples`(100 Hz 원본, 가장 큼). 주행 하나 = 표마다 파일 하나, `device=`/`date=`로 나눔. 이 규모에서는 작은 파일이 많아도 문제없고, 커지면 월 1회 합친다.
- **DuckDB는 읽기 전용으로만 쓴다.** Parquet 경로(glob) 위에 view를 만들어 질의한다. DuckDB 파일은 한 프로세스만 쓸 수 있어서, 주행 데이터를 DuckDB 파일에 쓰면 FastAPI 작업자와 학습 배치가 부딪친다. Parquet만 쓰면 쓰는 쪽은 "새 파일 추가"뿐이다.
- 읽는 곳: EC2 디스크의 Parquet 사본(빠름, `aws s3 sync`로 맞춤) 또는 DuckDB `httpfs`로 S3 직접. 사본을 권한다.
- **바뀌는 상태**(기기, 토큰 해시, release, 배정, 차 상태, 보정 배정)는 Parquet에 맞지 않는다. FastAPI 프로세스 하나가 쓰는 작은 DB 파일(SQLite 또는 DuckDB 파일)에 두고, 바뀔 때마다 S3 `backup/`에 사본을 남긴다 (D-6). 그림에 PostgreSQL이 없으므로 이 둘을 한 파일로 끝낸다.
- 코드: `server/db.py`와 같은 함수 이름(`rides`, `ride`, `cycles`, `insert_ride`)을 가진 DuckDB·Parquet 구현을 따로 두고 설정으로 고른다. 그러면 `server/tests`의 API 시험을 두 구현에 똑같이 돌릴 수 있다. 그림 A(PostgreSQL)를 계속 쓸지에 따라 옛 구현을 남길지 정한다 (D-1).
- 의존성 추가: `duckdb`, `pyarrow`.
- 원본은 S3의 SQLite 주행 파일이다. Parquet와 색인은 언제든 다시 만들 수 있다 (`python -m server.reindex`를 Parquet용으로).

### B4. EC2 학습 배치 (PyTorch, 주 1회) — L

**목적.** 그림 B의 "Model training · weekly batch". 실차 반응 라벨과 합성 주행으로 문맥 모델을 다시 학습하고 후보 release를 만든다.

**설계안.**
- cron(또는 systemd timer)으로 주 1회 `docker compose run --rm worker …`. worker 이미지에 PyTorch를 더한다(CPU용 wheel).
- 순서: 새 Parquet 읽기(DuckDB) → 반응 라벨(C4 B) → 합성 주행(S3 `synthetic/`) 합치기 → `ml/experiments/v6`·`v7` 학습 코드를 정식 스크립트로 옮겨 학습 → C++ 내보내기(`export_ctx.py`) → 평가(지금 배포 모델과 비교, 정책 재생, 최근 실차 재생) → 문턱(`pick_thresholds_ctx.py`) → 새 run을 S3 `runs/`에 → **draft release** + 보고서 → 개발자에게 알림. promote는 사람이 한다.
- **GPU 문제 (D-7).** 지금 V3 v7은 Nebius GPU에서 학습한다. API와 같은 인스턴스를 GPU로 상시 켜 두면 월 수백 달러다. 선택지:
  1. CPU로 충분한지 먼저 잰다. 가중치 384 KB의 작은 모델이고 주 1회라 CPU 몇 시간이면 될 수도 있다 (측정 전).
  2. 배치 때만 GPU 스팟 인스턴스를 띄우고 끝나면 끈다 (그림의 "EC2 instance"와 별도 인스턴스가 됨).
  3. 지금처럼 Nebius에서 학습하고 `runs.py push`로 올린다 (그림과 다름).
- 학습 배치가 돌 때 API가 느려지지 않게 컨테이너 CPU·메모리 상한을 둔다.
- 덮어쓰지 않는다: 배치 안에서 `runs.new`로 새 버전을 만들고 바로 push.

### B5. CloudFront 모델 배포 — M

**목적.** 그림 B의 "Amazon CloudFront · CDN · model distribution". 차가 모델 파일을 CDN에서 받는다.

**설계안.**
- **원본은 S3 `releases/`** (Origin Access Control). 그림은 EC2 → CloudFront로 그렸지만, S3를 원본으로 두면 EC2가 멈춰도 배포가 된다. EC2는 release를 S3에 쓰기만 한다 (그림의 "model backup"과 같은 곳).
- 파일 경로에 release id가 들어가고 내용이 바뀌지 않으므로 캐시를 길게(예: 1년) 둔다. 무효화가 필요 없다.
- **manifest는 CloudFront로 캐시하지 않는다.** FastAPI가 기기 토큰을 확인하고 돌려준다 (C2). manifest 안의 파일 URL이 CloudFront **서명 URL**(유효 15분)이다. FastAPI가 SSM에 둔 CloudFront 키로 서명한다. 모델이 비밀은 아니지만 아무나 받지 못하게 한다.
- 승객별 V3 토큰처럼 사람마다 다른 작은 파일은 CloudFront가 아니라 FastAPI로 직접 준다 (B7).
- 도메인이 없어도 `*.cloudfront.net` 인증서로 HTTPS가 된다. API도 CloudFront 뒤에 둘지는 D-4와 함께 정한다.
- 같은 배포에 `apps/hud-web`을 올리면 HTTPS 주소가 생긴다. 지금은 폰에서 `http://192.168…`로 열면 보안 컨텍스트가 아니어서 Web Bluetooth가 막힌다 (`apps/hud-web/README.md`). 그림에는 없는 쓰임이라 선택 사항.

### B6. 합성 world: Claude API → Simulator(persons · scenarios) → S3 — L

**목적.** 그림 B의 Synthetic data. 문맥 모델은 "이 사람의 지난 탑승을 보고 이번 반응을 맞히는" 과제를 배우므로, 실차 반응 라벨이 적은 동안 **사람과 상황을 가진 world**에서 탑승 기록을 만들어 학습한다. V3 때 world6·world7로 한 방식 그대로다. 요약 통계로 수치를 맞추는 A3와 다르다.

**이미 있는 것** (`ml/experiments/v6`, `v7`):
- `world6.py`: 기존 시뮬레이터(경로, 운전, trip.bin, C++ featurize) 위에 사람과 상황을 얹는다. 시각 과제 5상태(K(t) 배율), 개입 효과(장치별 누적 속도 배율, MISC를 장치 순서대로 다시 계산), 상황 의존 습관(더위·고속·화면·게임, 익숙해짐, 기분), 일정(출퇴근형/불규칙형, 재탑승 시 S 잔류), 펌프질 운전자. 라벨은 MISC y_k와 반응 라벨 Y/W(장치 3개, 켜기 전 5분 = 1)를 world가 직접 만든다.
- `world7.py`: 사람마다 문턱 집합 m개(모드), 어느 모드인지는 관측 가능한 상황(route, rough, hot, rear)이 정함. 배열(blocked / run / iid), 이력 길이, 모드 간 차, drift를 바꿀 수 있다.
- `make_world6.py`: `base`(사람 단위), `fleet`(차 단위) world 생성 → npz.
- **Claude의 몫 (지금):** 사람·상황 명세(`WORLD`, `HABIT` 딕셔너리의 범위, 습관, 일정 유형)와 거기서 뽑아 쓰는 world 코드는 설계 때 Claude에 프롬프트를 넣어 만들었다 (2026-12-03 사용자 확인). 그래서 그림의 "Claude scenario → Python simulator"는 지금도 맞다. 다만 Claude는 오프라인에서 한 번 명세를 만든 것이고, world를 만들 때마다 API를 부르지는 않는다. 사람과 상황은 그 고정 명세의 범위에서 무작위로 뽑는다.
- 아래 1~5는 이것을 **배치마다 Claude API로 새 명세를 받는 자동 경로**로 넓히는 일이다 (선택, D-14).

**넓힐 것: 배치마다 Claude가 prompts로 persons · scenarios를 만든다.**
1. **스키마:** 사람 명세(MSSQ, 시각 과제 성향, 장치별 문턱과 모드별 δ, 습관 계수, 일정 유형, 개입 효과 크기)와 상황 명세(경로 구성, 운전자 성향, 실내 온도, 좌석, 탑승 시각)를 JSON 스키마로 정한다. 값의 허용 범위는 지금 `WORLD`·`HABIT`·world7 인자 범위를 그대로 옮긴다 (A3의 `bounds.json`과 같은 역할).
2. **생성:** Claude에게 "어떤 사람들이 어떤 상황에서 타는가"를 자연어 설정과 스키마로 주고, 사람 N명·상황 M개를 구조화 출력(JSON)으로 받는다. 검사기가 범위 밖 값과 스키마 위반을 거른다. Claude는 탑승 샘플(100 Hz 값)을 만들지 않는다. 물리·라벨 계산은 world 코드가 한다.
3. **시뮬레이션:** `world6/7`이 명세를 받아 사람별 탑승 기록(trip → featurize → 피처 + MISC + 반응 라벨)을 만든다. 지금은 명세를 무작위로 뽑으므로, "명세 파일을 읽어 쓰는" 입력 경로를 더한다.
4. **보관:** S3 `synthetic/<run_id>/`에 npz(또는 Parquet), 사람·상황 명세, 프롬프트와 응답, 시드. 실행 기록(`run.json`)으로 다시 만들 수 있게 한다.
5. **쓰임:** 학습 배치(B4)가 run id로 골라 실차 반응 라벨과 섞는다.

**정할 것 (D-14).**
- Claude가 만드는 단위: 사람·상황 하나하나를 쓸지, 범위(분포)만 제안하고 뽑기는 코드가 할지. 앞쪽은 다양하고 해석하기 쉬운 사람을 얻지만 수백 명이면 호출이 많다. 뒤쪽은 A3 루프와 같은 모양이다.
- 좋은 world를 무엇으로 판단할지: 실차 반응 라벨이 쌓이기 전에는 기준이 없다. 후보는 (1) 그 world로 학습한 모델이 떼어 둔 실차 승객에서 더 잘 맞히는가, (2) 상황별 켜는 비율·사건 간격 같은 실차 반응 통계와 닮았는가. 실차를 쓰는 순간 Claude에게 무엇을 보낼지(개인 값 제외)도 함께 정한다.
- world6과 world7 중 무엇을 정식 world로 올릴지 (`ml/experiments`에서 `ml/` 정식 위치로).

### B7. V3 문맥 토큰 관리 — M

**목적.** V3는 승객마다 지난 순간들(토큰, 약 2 KB)을 차에 쌓아 문맥으로 쓴다. 지금은 차에만 있다.

**문제.**
1. **모델을 바꾸면 문맥이 사라진다.** 새 모델의 요약 차원이나 가중치가 다르면 옛 토큰을 쓸 수 없다 (`ctx_history`가 빈 것으로 봄). 주 1회 재학습(B4)이면 매주 처음부터 다시 쌓는다.
2. **차를 바꾸거나 차가 고장 나면 문맥이 없다.**

**설계안.** 서버가 주행 기록으로 토큰을 다시 만든다. 토큰 = 그 주기의 요약 e + 기기 + 라벨이고, e는 Parquet의 `infer.x`(52칸)에 새 모델의 요약 부분만 돌리면 나온다. 라벨과 고를 주기는 C4(B)의 라벨 빌더와 같은 규칙. 새 release를 만들 때 승객별 `ctx` 파일도 만들고, manifest에 그 차의 최근 30일 승객 것을 넣는다. P8이 release를 바꿀 때 `state/ctx/`도 함께 바꾼다. C++와 Python이 같은 토큰을 내는지 시험한다 (보정의 `test_calib.py`와 같은 방식).

- 주 1회 재학습과 함께 가야 하므로 **B4보다 먼저 또는 함께** 끝나야 한다. 그렇지 않으면 업데이트마다 승객 문맥이 지워진다.
- 토큰은 승객 행동 기록이다 (D-11).

## 5. 운영과 개인정보 (공통) — M, 조금씩 계속

- **알림:** CloudWatch 에이전트로 EC2 디스크·메모리, API 5xx, 업로드 실패 급증, 7일 넘게 연락 없는 차, 학습 배치 실패. AWS Budgets 알림은 계정을 만든 날 건다.
- **백업:** A는 EBS 스냅샷 + `pg_dump` (A1). B는 원본이 S3(버전 관리)라 EBS 스냅샷은 상태 DB만 지키면 된다.
- **개인정보:** GPS는 속도만(위치 없음), Claude에는 실차 원본·개인 값·기기 ID를 보내지 않음 (이미 정함). B6에서 실차 반응 통계를 쓰게 되면 무엇을 보낼지 다시 정함. 정할 것: 앱 첫 실행 로그 수집 동의 문구(DATA_LOGGING §15 미정), 보관 기간, 삭제 요청 처리 (주행 파일에 여러 승객이 함께 있음), 폰 ID를 해시로만 둘지 (D-11).
- **앱과 서버:** 두 그림 모두 앱은 BLE로 차와만 이야기한다. 지금 구조(폰 → 차 → 서버)를 유지한다.

## 6. 순서와 의존 관계

```mermaid
flowchart LR
    subgraph P0["0단계: 공통 기초 (compose, AWS 없이)"]
        C1["C1 기기별 인증"]
        C2["C2 release · manifest<br/>+ runs push"]
        C3a["C3a 고정 state · deploy<br/>+ start.sh"]
        C4a["C4 A 라벨<br/>build_real mermaid"]
    end
    subgraph PA["1단계: 그림 A"]
        A1["A1 EC2 + compose<br/>+ HTTPS + 백업"]
        C3b["C3b P8 업로드"]
        C3c["C3c P8 manifest · 보정<br/>· release · 되돌리기"]
        A2["A2 학습 결과 → release<br/>매일 보정"]
    end
    subgraph PB["2단계: 그림 B"]
        B1["B1 S3"]
        B2["B2 S3 직접 업로드"]
        B3["B3 Parquet + DuckDB"]
        C4b["C4 B 반응 라벨"]
        B7["B7 V3 토큰"]
        B4["B4 주 1회 학습 배치"]
        B5["B5 CloudFront 배포"]
        A3["B6 Claude world 생성 → S3"]
    end
    C1 --> C2
    C1 --> A1
    C2 --> C3c
    C3a --> C3b
    A1 --> C3b
    C3b --> C3c
    C2 --> A2
    C4a --> A2
    A1 --> B1
    B1 --> B2
    C3b --> B2
    B2 --> B3
    B3 --> C4b
    C4b --> B7
    C4b --> B4
    B7 --> B4
    B1 --> B5
    C3c --> B5
    B4 --> B5
    B1 --> A3
    A3 --> B4
```

- 0단계는 V3 학습이 도는 동안 바로 시작할 수 있다.
- 그림 A 단계가 끝나면 "차 → EC2 → 학습 PC → release → 차"가 처음으로 끝까지 돈다.
- 그림 B에서는 B3(Parquet)와 C4 B(반응 라벨)가 학습 배치와 토큰 관리의 공통 입력이다. B7(토큰)은 B4(주 1회 재학습)를 켜기 전에 끝낸다.
- 바로 그림 B로 가면(D-1) A1 대신 EC2를 B 구성으로 세우고, C3b 업로드를 처음부터 S3 직접 업로드로 만든다.

## 7. 크기 요약

| 조각 | 크기 | 먼저 끝나야 하는 것 |
|---|---|---|
| C1 기기별 인증 | M | – |
| C2 release · manifest + runs push | L | C1 |
| C3a 고정 state · deploy + start.sh | S | – |
| C3b~d P8 | L | C2, A1(또는 B2) |
| C4 A: MISC 라벨 (build_real mermaid) | M | – |
| A1 EC2 + compose + HTTPS + 백업 | M | C1, 도메인(D-4) |
| A2 학습 결과 → release, 매일 보정 | S | C2, C4 A |
| A3 Claude 시뮬레이터 보정 (브랜치 머지 + 실차 기준) | M | C4 A |
| B6 Claude world 생성 (persons · scenarios) | L | B1, world 명세 입력 경로, D-14 |
| B1 S3 | S | AWS 계정 |
| B2 S3 직접 업로드 | M | B1, C1 |
| B3 Parquet + DuckDB | L | B2 |
| C4 B: 반응 라벨 빌더 (Python) | M | B3 |
| B4 주 1회 학습 배치 | L | B3, C4 B, D-7 |
| B5 CloudFront 배포 | M | B1, C2 |
| B7 V3 토큰 관리 | M | C4 B, B5 |
| 운영 · 개인정보 | M | A1과 함께 |

합치면 1인 기준 대략 **10~13주**: 0단계 약 3주, 그림 A 약 2~3주, 그림 B 약 5~7주.

## 8. 비용 대략 (서울, 월)

AWS 가격을 이 문서에서 다시 확인하지 않았다. **자릿수 감만 보는 값**이고, 정하기 전에 AWS 요금 계산기로 확인한다.

| 항목 | 그림 A | 그림 B |
|---|---|---|
| EC2 (t4g.small ~ t3.medium, 상시) | 15~35달러 | 15~35달러 (학습 배치 때문에 메모리 큰 쪽) |
| EBS 30~50 GB + 스냅샷 | 3~6달러 | 3~6달러 |
| 공인 IPv4 1개 | 약 4달러 | 약 4달러 |
| S3 (수 GB) | – | 1달러 안팎 |
| CloudFront (소량) | – | 무료 한도 안팎 |
| GPU 스팟 (D-7에서 고르면, 주 1회 몇 시간) | – | 몇 달러 |
| Claude API | 사용량에 따라 | 사용량에 따라 |
| 도메인 | 연 십몇 달러 | 연 십몇 달러 |
| **합계 (Claude API 제외)** | **약 25~45달러** | **약 25~50달러** |

## 9. 정할 것

| ID | 정할 것 | 선택지 | 권하는 안 |
|---|---|---|---|
| D-1 | 두 그림의 관계 | A를 먼저 올리고 B로 넓힘 / 바로 B / A·B를 모델 종류에 따라 계속 따로 운영 | A 먼저, B로 넓힌 뒤에는 한 서버(B)로 합침. V1 모델도 B 서버로 배포 가능 |
| D-2 | V2(차별 GBM + 월간 게이트) | 계속 (B의 EC2 배치에) / 접음 | 사용자 결정. 계속하면 지금 결정 사항(후보 A~E, 채택 규칙)을 B4 옆 월간 배치로 |
| D-3 | AWS 계정 · 예산 | 개인 / 학교 / 팀, 월 상한 | 계정 만든 날 예산 알림 |
| D-4 | 도메인과 HTTPS | 도메인 구매 + Let's Encrypt / CloudFront 기본 주소 (B) | 도메인 하나 구매 |
| D-5 | EC2 종류 | ARM(t4g) / x86(t3) | ARM이 싸다. 이미지가 ARM에서 빌드되는지(LightGBM, PyTorch, C++ featurize) 먼저 확인, 막히면 x86 |
| D-6 | B의 바뀌는 상태 저장 | SQLite 파일 / DuckDB 파일 / PostgreSQL 유지 | SQLite 파일 + S3 사본 (쓰는 프로세스 하나) |
| D-7 | B 학습 GPU | CPU로 EC2에서 / 배치 때만 GPU 스팟 / Nebius 유지 | 먼저 CPU 학습 시간을 재고 결정 |
| D-8 | P8 구현 | C++ + libcurl/OpenSSL / 셸 + `curl` | 보드에 무엇이 있는지 먼저 확인 |
| D-9 | 차의 인터넷 | LTE 동글 / 폰 핫스팟 / 주차 Wi-Fi | 하드웨어 담당과 결정. 핫스팟이면 시간당 약 10 MB가 승객 요금 |
| D-10 | A: 기기가 켜진 구간 라벨 | 빼기 / 표시만 / 가중치 낮춤 | 표시만 하고 ML 실험으로 결정 |
| D-11 | 개인정보 | 동의 문구, 보관 기간, 삭제 요청, 폰 ID 해시, V3 토큰 서버 보관 | 팀 결정 |
| D-12 | 실행 기록 전역 ID | `<날짜>-<호스트>-vNNN` / 서버 발급 / ULID | `<날짜>-<호스트>-vNNN` |
| D-13 | 개발자 화면 | CLI만 / 웹 (B5 CloudFront에 정적 페이지 + 로그인) | CLI로 시작 |
| D-14 | B6 world에서 Claude의 역할 | 사람·상황을 하나씩 생성 / 범위만 제안하고 코드가 뽑음. 판단 기준(실차 승객 예측, 실차 반응 통계) | 사람·상황 생성으로 시작, 판단은 떼어 둔 실차 승객 예측 |

## 10. 이 계획이 다루지 않는 것

- 모델 자체: V1 LightGBM 재학습 설정, V3 문맥 모델 구조와 학습 코드, V2 모델. 이 계획은 서버가 결과를 받고 내려보내는 쪽만 다룬다.
- 차 안쪽의 남은 일: 실제 ESP32·폰·HUD 연결 시험 (SPEC.md §1 S10·S11), IMU 장착 보정 (T-04).
- CLOUD.md, 최종 보고서 III-I, SPEC.md, ARCHITECTURE.html을 최종 그림에 맞게 고치는 일. 구현이 끝난 조각부터 따로 고친다.

## 11. 다음 구현 (2026-12-03): 모델 배포·폴링, 로그 업로드 자동화, 게이트

시스템 그림(`system_figure.html`)의 남은 화살표를 끝에서 끝까지 잇는다. 차 ↔ S3는 "Log upload"와 "Model polling", EC2 안은 Few-shot model → Gate다. Claude API(B6)는 하지 않는다.

| # | 조각 | 하는 일 | 파일 | 확인 |
|---|---|---|---|---|
| 1 | 모델 release 올리기 (B5) | `ml/release.py publish vNNN`: release 폴더를 S3 `releases/<id>/`에 올린다. 같은 id에 다른 내용이면 거부한다. `assign <id> --device pi01\|default`는 `releases/assign/<device>.json`에 쓰고(`Cache-Control: max-age=60`), 이전 배정은 `previous`로 남긴다 | `ml/release.py` | 폴더 대상(`--to DIR`)으로 시험, AWS에서 한 번 |
| 2 | Model polling (차) | CloudFront `/releases/assign/<device>.json`을 읽고, 없으면 `default.json`. id가 차에 없으면 `FILES`와 파일을 `releases/<id>.part/`로 받아 `deploy.sh install`을 돈다. 해시 확인과 "주행 중이면 CURRENT를 안 바꿈"은 그대로다 | `controller/bringup/sync.sh` | 로컬 HTTP 폴더, CloudFront |
| 3 | Log upload: 차 → S3 (B2) | `POST /api/uploads {ride_id, sha256, size}`를 보내면 서명 PUT URL이 온다(S3는 `x-amz-checksum-sha256`과 `If-None-Match: *`). 차가 PUT한 뒤 `POST /api/uploads/{ride_id}/complete`를 보내면 서버가 S3에서 읽어 검증하고 색인한다. 실패한 파일은 `quarantine/`으로 간다. 폴더 저장소에서는 서버가 자기 URL을 준다 | `server/app.py`, `server/storage.py` | `server/tests`, AWS에서 한 번 |
| 4 | P8 자동화 | `sync.sh once\|loop`. 한 바퀴는 시각 확인 → 닫힌 주행 업로드(성공해야 `.uploaded`) → model polling → `deploy/sync.log`다. `start.sh`가 주행이 끝나면 `once`를 뒤에서 돌리고, `loop`는 15분마다 돈다. 셸 + `curl`이다(D-8, 보드에 `curl`이 있는지 확인 필요) | `sync.sh`, `start.sh` | Mac sh로 시험, 보드에서는 아직 |
| 5 | Gate (few-shot) | 차마다 LightGBM 후보 A 현재, B 이어 학습, C 잎 다시 맞춤, D 합성 베이스 + 라벨 전부, E 이전을 만든다. 차의 최근 주행 20%(최소 5개)로 검증해 고른다(채택 규칙은 아래). 입력은 Parquet 색인의 `infer.x`(52칸) + 장치 열 = 53칸이고, 라벨은 `server/reaction_labels.py`다. 결과는 run(kind `gate`)이고, models에 `kind: gbm3`, 헤드별 문턱, 보고서가 들어간다 | `ml/personal/gate.py` | 합성 차 로그로 시험 |
| 6 | 차가 gbm3를 돌림 | P3의 새 kind `gbm3`: LightGBM 하나에 장치 열을 바꿔 3번 넣고 `RISK_RESPONSE3` [P(fan), P(ambient), P(dots)]를 낸다. P4는 V3와 같은 길이다 | `controller/qnx/p3_infer.cpp`, `controller/common/` | Python과 확률이 같은지(parity) |
| 7 | AWS 끝에서 끝 | `terraform apply` → `deploy_api.sh` → publish·assign → 가짜 차 폴더에서 `sync.sh once`(합성 주행 1개 업로드, 모델 받기) → 지우고 `destroy` | `infra/aws` | 한 번, 몇 시간 안에 지움 |

**게이트 채택 규칙** (2차 보고서 + 2026-11-28에 정한 빈칸):
- 후보의 헤드 평균 ROC가 A보다 0.01 이상 높고, 어느 헤드도 A보다 0.01 넘게 낮지 않아야 한다.
- 헤드는 검증에 양성 사건이 5개 이상일 때만 센다. 세는 헤드가 없으면 A다.
- 주행 단위 bootstrap 200번 중 80% 이상에서 A를 이겨야 한다.
- 누적 사건이 10개 미만인 차는 A다.
- 이득 차이가 0.002 안이면 덜 바꾸는 쪽(A > C > E > B > D)을 고른다.
- 설정 변형은 종류마다 2개까지다(B lr 0.05/0.1, C decay 0/0.5).
- 문턱은 같은 검증 주행에서 헤드별로 다시 맞춘다.
- 서버는 공용 베이스 하나와 차마다 current/previous를 둔다.

**정한 것.**
- 모델 파일과 배정 파일은 CloudFront에서 키 없이 받는다. 모델은 비밀이 아니고 기기 ID만 보인다. 서명 URL은 C1(기기별 인증)과 함께 한다.
- 배정을 FastAPI가 아니라 S3 파일로 두어, EC2가 멈춰도 차가 모델을 받는다. 그림의 S3 → Inference 화살표와 같다.

**순서.** 1 → 2 → 3 → 4(차 쪽이 끝까지 돎) → 5 → 6 → 7. 1~4는 AWS 없이 로컬에서 만들고 시험한다. 7은 마지막에 한 번만 켠다(비용).

**진행 (2026-12-03).**

| # | 상태 | 확인한 것 |
|---|---|---|
| 1 | **있음** | `ml/release.py publish·assign·assigned` (`--to s3://…` 또는 폴더). `ml/tests/test_release.py`: 같은 id에 다른 내용이면 거부, previous가 남음 |
| 2·4 | **있음 (Mac sh)** | `controller/bringup/sync.sh once·loop·upload·poll`. 설정은 `state/sync.conf`(API, CDN, DEVICE_ID), 키는 `state/api.key`이고 `start.sh`가 `loop`를 띄운다. `server/tests/test_sync_agent.py`가 진짜 HTTP(uvicorn + 정적 폴더)로 확인한다: 업로드, 거부 파일 `.rejected`, 다시 돌려도 같음, 폴링·설치, 주행 중에는 받아만 둠, 되돌리기, 망가진 release 거부, 한 번에 하나. 보드에 `curl`과 sha256 도구가 있는지는 아직 모름(D-8) |
| 3 | **있음** | `POST /api/uploads`(`?format=sh`면 줄 형식) → PUT → `POST /api/uploads/{id}/complete`. 폴더 저장소는 서버 자신의 PUT, S3는 서명 URL(키·크기·sha256·`If-None-Match` 서명). 실패한 파일은 `quarantine/`, 끝나지 않은 `uploads/`는 2일 뒤 지움(Terraform). `server/tests/test_uploads.py` |
| 5 | **있음** | `ml/personal/gate.py base·run`. 공용 베이스는 v034(world v028, 20초)다. 합성 차(fleet 차 2) 두 번 갱신: v035는 B lr0.05(fan +0.11), v036은 B lr0.1(+0.038, bootstrap 0.87). C·D는 bootstrap 0.8을 넘지 못함. `ml/tests/test_gate.py` |
| 6 | **있음 (Mac sim)** | P3 kind `gbm3`(`controller/common/gbm3.cpp`, 헤더 없이 lib만 있어도 빌드). `gbm3_predict`와 Python의 확률이 float64 입력에서 1e-12 안으로 같다. `ctx_sim_test.py build-lgbm v036/models`: P3가 gbm3를 읽고 P4가 72주기를 모두 썼으며, 주행 파일의 반응 라벨이 P4의 토큰과 같다. Pi 빌드는 아직 안 함 |
| 7 | **확인 (2026-12-03, 시드니)** | apply → `deploy_api.sh` → v036 publish·assign → 가짜 차 폴더에서 `sync.sh once`를 돌렸다. 합성 주행 1개가 서명 URL로 S3에 올라가 201을 받았고, 차에 `.uploaded`가 생겼다. 서버 색인에 들어갔고 `uploads/`는 비었다. CloudFront로 release를 받아 해시를 확인하고 CURRENT를 바꿨다. 같은 서명 URL에 크기가 같은 다른 내용은 400, 같은 키를 다시 올리면 412, meta가 다른 파일의 complete는 422 → `quarantine/`. 끝난 뒤 버킷 버전까지 지우고 destroy했다(23개). 고친 것 두 가지: 서명 URL을 지역 주소(`s3.<region>.amazonaws.com`)로 만들었다(전역 주소는 새 버킷에 307). SigV4로 고정했다(조건부 쓰기는 V4만 받음) |
