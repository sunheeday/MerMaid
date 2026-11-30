variable "region" {
  description = "AWS 리전. Fresh Deploy 프로젝트는 ap-southeast-2(시드니)에서만 쓸 수 있다"
  type        = string
  default     = "ap-southeast-2"
}

variable "profile" {
  description = "aws login --profile 이름"
  type        = string
  default     = "mermaid"
}

variable "name" {
  description = "리소스 이름 앞부분"
  type        = string
  default     = "mermaid"
}

variable "instance_type" {
  description = "API 서버. ARM(t4g)이라 Mac(Apple Silicon)에서 만든 이미지를 그대로 쓴다"
  type        = string
  default     = "t4g.small"
}

variable "root_gb" {
  description = "EC2 디스크 (Parquet 색인, S3 캐시, 도커 이미지)"
  type        = number
  default     = 30
}

variable "max_upload_mb" {
  description = "주행 파일 업로드 최대 크기. 한 시간 주행이 약 10 MB라 100이면 충분하고, 디스크를 채우는 업로드를 막는다"
  type        = number
  default     = 100
}
