output "url" {
  description = "차·Mac이 쓰는 주소 (collect_logs.py --server, 모델 받기 /releases/...)"
  value       = "https://${aws_cloudfront_distribution.main.domain_name}"
}

output "bucket" {
  value = aws_s3_bucket.main.bucket
}

output "ecr" {
  value = aws_ecr_repository.api.repository_url
}

output "instance_id" {
  description = "관리 접속: aws ssm start-session --target <id> --profile mermaid"
  value       = aws_instance.api.id
}

output "api_key_parameter" {
  description = "API 키: aws ssm get-parameter --name <이름> --with-decryption --query Parameter.Value --output text"
  value       = aws_ssm_parameter.api_key.name
}

output "region" {
  value = var.region
}
