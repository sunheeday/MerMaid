# 그림 B PoC (docs/architecture/CLOUD_PLAN.md B1, A1/B5 일부). 한 번에 만들고 terraform destroy로 한 번에 지운다.
#
#   차·Mac ──HTTPS──▶ CloudFront ─┬─ /releases/*  ──▶ S3 releases/ (OAC, 캐시)
#                                 └─ 나머지 (/api) ──▶ EC2 :8080 FastAPI (캐시 안 함)
#   EC2: Docker로 api 컨테이너 하나 (ECR 이미지), 색인 = Parquet (EBS /srv/mermaid/data), 원본 = S3 rides/
#        S3·ECR·SSM 접근은 IAM 역할 (액세스 키 없음). 관리 접속은 SSM Session Manager (SSH 포트 없음)
#   EC2 보안 그룹은 CloudFront에서 오는 8080만 받는다.

data "aws_caller_identity" "me" {}

locals {
  account = data.aws_caller_identity.me.account_id
  bucket  = "${var.name}-${local.account}-${var.region}"
}

# ---------------- S3 (원본, release, Parquet 사본, 합성 world) ----------------
resource "aws_s3_bucket" "main" {
  bucket = local.bucket
}

resource "aws_s3_bucket_versioning" "main" {
  bucket = aws_s3_bucket.main.id
  versioning_configuration { status = "Enabled" } # 실수로 지우거나 덮어써도 이전 버전이 남는다
}

resource "aws_s3_bucket_public_access_block" "main" {
  bucket                  = aws_s3_bucket.main.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "main" {
  bucket = aws_s3_bucket.main.id
  rule { object_ownership = "BucketOwnerEnforced" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "main" {
  bucket = aws_s3_bucket.main.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "main" {
  bucket = aws_s3_bucket.main.id
  rule {
    id     = "rides-to-ia"
    status = "Enabled"
    filter { prefix = "rides/" }
    transition {
      days          = 30
      storage_class = "STANDARD_IA" # 학습이 계속 읽으므로 Glacier는 쓰지 않는다
    }
  }
  rule {
    id     = "unfinished-uploads" # 차가 PUT만 하고 complete를 못 보낸 것 (sync.sh가 다음 바퀴에 다시 올림)
    status = "Enabled"
    filter { prefix = "uploads/" }
    expiration { days = 2 }
  }
  rule {
    id     = "old-versions"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration { noncurrent_days = 90 }
    abort_incomplete_multipart_upload { days_after_initiation = 7 }
  }
}

# CloudFront만 releases/를 읽는다
resource "aws_s3_bucket_policy" "main" {
  bucket     = aws_s3_bucket.main.id
  depends_on = [aws_s3_bucket_public_access_block.main]
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "CloudFrontReadsReleases"
      Effect    = "Allow"
      Principal = { Service = "cloudfront.amazonaws.com" }
      Action    = "s3:GetObject"
      Resource  = "${aws_s3_bucket.main.arn}/releases/*"
      Condition = { StringEquals = { "AWS:SourceArn" = aws_cloudfront_distribution.main.arn } }
    }]
  })
}

# ---------------- ECR (Mac에서 만든 api 이미지) ----------------
resource "aws_ecr_repository" "api" {
  name                 = "${var.name}-api"
  image_tag_mutability = "MUTABLE" # latest를 옮긴다. git 해시 태그도 같이 올린다
  force_delete         = true      # destroy 때 이미지째 지운다 (PoC)
  image_scanning_configuration { scan_on_push = true }
}

resource "aws_ecr_lifecycle_policy" "api" {
  repository = aws_ecr_repository.api.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "keep the last 10 images"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 10 }
      action       = { type = "expire" }
    }]
  })
}

# ---------------- API 키 (SSM, 암호화) ----------------
resource "random_password" "api_key" {
  length  = 40
  special = false
}

resource "aws_ssm_parameter" "api_key" {
  name  = "/${var.name}/api-key"
  type  = "SecureString"
  value = random_password.api_key.result
}

# CloudFront만 원본 요청에 붙이는 비밀 헤더 X-Origin-Verify (API가 확인: server/app.py MERMAID_ORIGIN_SECRET).
# EC2 보안 그룹은 "모든 CloudFront"를 받으므로, 남의 CloudFront로 돌아 들어오는 요청을 이것으로 막는다
resource "random_password" "origin_secret" {
  length  = 40
  special = false
}

resource "aws_ssm_parameter" "origin_secret" {
  name  = "/${var.name}/origin-secret"
  type  = "SecureString"
  value = random_password.origin_secret.result
}

# ---------------- EC2 역할 ----------------
resource "aws_iam_role" "api" {
  name = "${var.name}-api"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "ec2.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.api.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore" # Session Manager, send-command
}

resource "aws_iam_role_policy_attachment" "ecr" {
  role       = aws_iam_role.api.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonEC2ContainerRegistryReadOnly"
}

resource "aws_iam_role_policy" "api" {
  name = "bucket-and-key"
  role = aws_iam_role.api.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["s3:ListBucket", "s3:GetBucketLocation", "s3:GetBucketVersioning"], Resource = aws_s3_bucket.main.arn },
      { Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], Resource = "${aws_s3_bucket.main.arn}/*" },
      { Effect = "Allow", Action = "ssm:GetParameter", Resource = [aws_ssm_parameter.api_key.arn, aws_ssm_parameter.origin_secret.arn] },
    ]
  })
}

resource "aws_iam_instance_profile" "api" {
  name = "${var.name}-api"
  role = aws_iam_role.api.name
}

# ---------------- EC2 ----------------
data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
  filter {
    name   = "default-for-az"
    values = ["true"]
  }
}

data "aws_ec2_instance_type_offerings" "here" {
  location_type = "availability-zone-id"
  filter {
    name   = "instance-type"
    values = [var.instance_type]
  }
}

data "aws_subnet" "each" {
  for_each = toset(data.aws_subnets.default.ids)
  id       = each.value
}

locals {
  # 그 인스턴스 종류가 있는 가용 영역의 기본 서브넷 하나
  subnet_id = sort([for s in data.aws_subnet.each : s.id if contains(data.aws_ec2_instance_type_offerings.here.locations, s.availability_zone_id)])[0]
}

data "aws_ssm_parameter" "al2023_arm" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

data "aws_ec2_managed_prefix_list" "cloudfront" {
  name = "com.amazonaws.global.cloudfront.origin-facing"
}

resource "aws_security_group" "api" {
  name        = "${var.name}-api"
  description = "FastAPI 8080 from CloudFront only"
  vpc_id      = data.aws_vpc.default.id
  ingress {
    description     = "CloudFront origin-facing"
    from_port       = 8080
    to_port         = 8080
    protocol        = "tcp"
    prefix_list_ids = [data.aws_ec2_managed_prefix_list.cloudfront.id]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_instance" "api" {
  ami                    = data.aws_ssm_parameter.al2023_arm.value
  instance_type          = var.instance_type
  subnet_id              = local.subnet_id
  vpc_security_group_ids = [aws_security_group.api.id]
  iam_instance_profile   = aws_iam_instance_profile.api.name
  user_data = templatefile("${path.module}/user_data.sh", {
    region       = var.region
    registry     = split("/", aws_ecr_repository.api.repository_url)[0]
    image        = aws_ecr_repository.api.repository_url
    bucket       = aws_s3_bucket.main.bucket
    key_param    = aws_ssm_parameter.api_key.name
    origin_param = aws_ssm_parameter.origin_secret.name
    max_mb       = var.max_upload_mb
  })
  user_data_replace_on_change = true

  metadata_options {
    http_tokens                 = "required" # IMDSv2만
    http_put_response_hop_limit = 2          # 도커 컨테이너도 인스턴스 역할 자격 증명을 받게
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = var.root_gb
    encrypted   = true
  }

  tags = { Name = "${var.name}-api" }

  lifecycle {
    ignore_changes = [ami] # 새 AMI가 나와도 서버를 갈아엎지 않는다
  }
}

# CloudFront 원본 주소가 바뀌지 않게 (중지·시작해도 같은 공인 주소)
resource "aws_eip" "api" {
  instance = aws_instance.api.id
  domain   = "vpc"
  tags     = { Name = "${var.name}-api" }
}

# ---------------- CloudFront ----------------
data "aws_cloudfront_cache_policy" "disabled" {
  name = "Managed-CachingDisabled"
}

data "aws_cloudfront_cache_policy" "optimized" {
  name = "Managed-CachingOptimized"
}

data "aws_cloudfront_origin_request_policy" "all_but_host" {
  name = "Managed-AllViewerExceptHostHeader" # X-API-Key, 쿼리, 본문을 그대로 원본에
}

resource "aws_cloudfront_origin_access_control" "s3" {
  name                              = "${var.name}-releases"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_cloudfront_distribution" "main" {
  enabled         = true
  comment         = "${var.name} figure B: /api -> EC2, /releases -> S3"
  price_class     = "PriceClass_200" # 한국·일본 등 아시아 포함 (남미·호주 제외)
  is_ipv6_enabled = true

  origin {
    origin_id   = "api"
    domain_name = aws_eip.api.public_dns
    custom_header {
      name  = "X-Origin-Verify"
      value = random_password.origin_secret.result
    }
    custom_origin_config {
      http_port                = 8080
      https_port               = 443
      origin_protocol_policy   = "http-only" # CloudFront ↔ EC2 구간 (차 ↔ CloudFront는 HTTPS)
      origin_ssl_protocols     = ["TLSv1.2"]
      origin_read_timeout      = 60 # 큰 주행 파일 검증·변환
      origin_keepalive_timeout = 5
    }
  }

  origin {
    origin_id                = "releases"
    domain_name              = aws_s3_bucket.main.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.s3.id
  }

  default_cache_behavior {
    target_origin_id         = "api"
    viewer_protocol_policy   = "https-only"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.all_but_host.id
    compress                 = true
  }

  ordered_cache_behavior {
    path_pattern           = "/releases/*"
    target_origin_id       = "releases"
    viewer_protocol_policy = "https-only"
    allowed_methods        = ["GET", "HEAD"]
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = data.aws_cloudfront_cache_policy.optimized.id # release 파일은 바뀌지 않는다
    compress               = true
  }

  restrictions {
    geo_restriction { restriction_type = "none" }
  }

  viewer_certificate {
    cloudfront_default_certificate = true # *.cloudfront.net 인증서 (도메인 없이 HTTPS)
  }
}
