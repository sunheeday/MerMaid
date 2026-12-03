# infra/aws — 그림 B PoC (Terraform)

`docs/architecture/CLOUD_PLAN.md` 그림 B의 서버 쪽. 한 번에 만들고 한 번에 지운다.

```
차·Mac ──HTTPS──▶ CloudFront ─┬─ /releases/*  ──▶ S3 releases/ (OAC, 캐시)
                              └─ 나머지 (/api) ──▶ EC2 :8080 FastAPI (캐시 안 함, 비밀 헤더 X-Origin-Verify)
EC2 t4g.small: api 컨테이너 (ECR), 색인 Parquet (EBS), 원본 S3 rides/, Parquet 사본 1시간마다 S3 parquet/
차 ──HTTPS(서명 URL)──▶ S3 uploads/ (로그 업로드, complete 때 서버가 검증해 rides/로)
```

## 쓰는 법

```
aws login --profile mermaid --region ap-southeast-2    # Fresh Deploy 프로젝트는 시드니에서만
cd infra/aws
terraform init
AWS_PROFILE=mermaid terraform plan -out=tfplan          # 만들 것 확인
AWS_PROFILE=mermaid terraform apply tfplan              # 5~10분 (CloudFront)
sh deploy_api.sh                                        # 이미지 빌드(ARM) → ECR → EC2 재시작 → /api/health
AWS_PROFILE=mermaid terraform destroy                   # 전부 지움 (S3 버킷이 비어 있어야 함)
```

- 주소: `terraform output url`. API 키: `aws ssm get-parameter --name /mermaid/api-key --with-decryption --query Parameter.Value --output text --profile mermaid`
- 관리 접속 (SSH 포트 없음): `aws ssm start-session --target $(terraform output -raw instance_id) --profile mermaid`, 로그 `journalctl -u mermaid-api`
- 상태 파일(`terraform.tfstate`)에는 API 키와 비밀 헤더 값이 들어 있다. 이 컴퓨터에만 두고 커밋하지 않는다 (.gitignore).

## 보안 (2026-12-01)

- EC2는 CloudFront 원본 IP에서 오는 8080만 받는다. 남의 CloudFront로 돌아 들어오는 요청은 비밀 헤더가 없어 API가 403 (`server/app.py` `MERMAID_ORIGIN_SECRET`).
- API는 공용 키 하나 (`X-API-Key`). 기기별 인증(C1)은 PoC에서 뺐다. 업로드 최대 100 MB.
- 보안 업데이트 자동 (dnf-automatic, security만, 재부팅 없음). IMDSv2만. S3 공개 차단, 버전 관리, 암호화.
- 남은 구멍: CloudFront → EC2 구간은 HTTP (도메인 + 인증서가 있어야 막음, D-4). 요청 수 제한 없음 (WAF는 월 약 6달러).
- 확인한 것: 키 없이·틀린 키 401, http 403, EC2 직접 8080·22 막힘, EC2 안에서 헤더 없이 403, IMDSv1 401.

## 비용

시드니 기준 월 약 22달러 (t4g.small 0.0212달러/시간, gp3 30 GB, 공인 IPv4, S3·ECR·CloudFront 소량). 켜져 있는 동안 데이터가 없어도 나간다.
쓰지 않을 때는 destroy. 다시 만들면 CloudFront 주소가 바뀐다.

## 모델 배포와 차의 sync (CLOUD_PLAN §11)

```
B=$(AWS_PROFILE=mermaid terraform output -raw bucket)
AWS_PROFILE=mermaid python3 ml/release.py publish v036 --to s3://$B            # releases/<id>/ (CloudFront /releases/*)
AWS_PROFILE=mermaid python3 ml/release.py assign <id> --device pi01 --to s3://$B   # 또는 --device default
```

차: `<MM>/state/sync.conf`에 `API=`·`CDN=` (둘 다 `terraform output url`), `DEVICE_ID=pi01`. `<MM>/state/api.key`에 API 키 (chmod 600).
`start.sh`가 `sync.sh loop`를 띄운다. 업로드는 서명 URL로 S3에 바로 올라가고(`uploads/`), 서버가 complete에서 검증해 `rides/`로 옮긴다.
배정 파일(`releases/assign/*.json`)은 1분 캐시, release 파일은 1년 캐시(바뀌지 않음). 둘 다 키 없이 받는다(모델은 비밀이 아님, 서명 URL은 C1과 함께).

## 아직 없는 것

기기별 인증(C1), 학습 배치 예약 실행(B4: `ml/personal/gate.py`를 EC2에서 주 1회), 보드에서 sync.sh 확인(curl이 있는지).
