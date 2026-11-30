#!/bin/sh
# api 이미지를 Mac에서 만들어(ARM) ECR에 올리고 EC2 컨테이너를 새 이미지로 다시 띄운다. 저장소 어디서든:
#   sh infra/aws/deploy_api.sh
# 먼저 terraform apply (infra/aws). 로그인: aws login --profile mermaid
set -eu
cd "$(dirname "$0")"
export AWS_PROFILE=${AWS_PROFILE:-mermaid}
REGION=$(terraform output -raw region)
ECR=$(terraform output -raw ecr)
ID=$(terraform output -raw instance_id)
URL=$(terraform output -raw url)
TAG=$(git rev-parse --short HEAD)$(git diff --quiet HEAD -- ../../server ../../protocol || echo -dirty)
cd ../..
aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "${ECR%%/*}"
docker build --platform linux/arm64 -f server/Dockerfile -t "$ECR:$TAG" -t "$ECR:latest" .
docker push "$ECR:$TAG"
docker push "$ECR:latest"
echo "restarting the api on $ID"
CMD=$(aws ssm send-command --region "$REGION" --instance-ids "$ID" --document-name AWS-RunShellScript \
      --parameters 'commands=["systemctl restart mermaid-api"]' --query Command.CommandId --output text)
aws ssm wait command-executed --region "$REGION" --command-id "$CMD" --instance-id "$ID" || true
i=0
until curl -fsS "$URL/api/health"; do
    i=$((i + 1)); [ $i -lt 30 ] || { echo "api not healthy after 150 s (aws ssm start-session --target $ID, journalctl -u mermaid-api)"; exit 1; }
    sleep 5
done
echo
echo "deployed $TAG -> $URL"
