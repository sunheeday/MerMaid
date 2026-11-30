#!/bin/bash
# EC2 첫 부팅 (Amazon Linux 2023 ARM). Terraform templatefile이 채운다: region, registry, image, bucket, key_param,
# origin_param, max_mb
# - 보안 업데이트를 매일 자동으로 받는다 (dnf-automatic, security만, 재부팅은 하지 않음: 커널은 다음 재부팅부터)
# - api 컨테이너를 systemd로 띄운다. 이미지가 아직 ECR에 없으면 10초마다 다시 시도 (infra/aws/deploy_api.sh가 올림)
# - Parquet 색인(/srv/mermaid/data/parquet)을 1시간마다 S3 parquet/에 사본으로 (원본은 S3 rides/, 색인은 다시 만들 수 있다)
set -euxo pipefail

dnf install -y docker dnf-automatic
systemctl enable --now docker
sed -i -e 's/^upgrade_type *=.*/upgrade_type = security/' -e 's/^apply_updates *=.*/apply_updates = yes/' /etc/dnf/automatic.conf
systemctl enable --now dnf-automatic.timer

mkdir -p /srv/mermaid/data
chown 10001:10001 /srv/mermaid/data   # 이미지 안의 mermaid 사용자 (server/Dockerfile)

cat > /usr/local/bin/mermaid-api-run <<'EOF'
#!/bin/bash
set -euo pipefail
REGION=${region}
aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin ${registry}
umask 077
{
  echo "MERMAID_API_KEY=$(aws ssm get-parameter --region "$REGION" --name ${key_param} --with-decryption --query Parameter.Value --output text)"
  echo "MERMAID_ORIGIN_SECRET=$(aws ssm get-parameter --region "$REGION" --name ${origin_param} --with-decryption --query Parameter.Value --output text)"
  echo "MERMAID_MAX_UPLOAD_MB=${max_mb}"
  echo "STORAGE_URL=s3://${bucket}"
  echo "DATABASE_URL=parquet:///data/parquet"
  echo "AWS_REGION=$REGION"
  echo "AWS_DEFAULT_REGION=$REGION"
} > /srv/mermaid/api.env
docker pull ${image}:latest
docker rm -f mermaid-api 2>/dev/null || true
exec docker run --rm --name mermaid-api -p 8080:8080 -v /srv/mermaid/data:/data --env-file /srv/mermaid/api.env \
  --memory 1200m ${image}:latest
EOF
chmod 755 /usr/local/bin/mermaid-api-run

cat > /etc/systemd/system/mermaid-api.service <<'EOF'
[Unit]
Description=MerMaid log server (figure B: S3 + Parquet)
After=docker.service network-online.target
Requires=docker.service

[Service]
ExecStart=/usr/local/bin/mermaid-api-run
ExecStop=/usr/bin/docker stop mermaid-api
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/mermaid-parquet-sync.service <<'EOF'
[Unit]
Description=Copy the Parquet index to S3 parquet/

[Service]
Type=oneshot
ExecStart=/bin/bash -c 'test -d /srv/mermaid/data/parquet && aws s3 sync --region ${region} --exclude ".*" /srv/mermaid/data/parquet s3://${bucket}/parquet/ || true'
EOF

cat > /etc/systemd/system/mermaid-parquet-sync.timer <<'EOF'
[Unit]
Description=Hourly Parquet copy to S3

[Timer]
OnBootSec=15min
OnUnitActiveSec=1h

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now mermaid-api.service mermaid-parquet-sync.timer
