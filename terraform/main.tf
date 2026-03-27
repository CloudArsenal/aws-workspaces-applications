terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    time = {
      source  = "hashicorp/time"
      version = "~> 0.9"
    }
  }
}

provider "aws" {
  region  = var.region
  profile = var.aws_profile != "" ? var.aws_profile : null
}

# ── Locals ────────────────────────────────────────────────────────────────────
locals {
  deploy_app     = contains(["APP", "BOTH"], var.mode)
  deploy_desktop = contains(["DESKTOP", "BOTH"], var.mode)

  fleet_sg     = "${var.project}-appstream-fleet-sg"
  endpoint_sg  = "${var.project}-appstream-endpoint-sg"
  builder_name = "${var.project}-image-builder"
  tags         = merge(var.tags, { Project = var.project })
}

# ── Latest Amazon Linux 2 AMI ─────────────────────────────────────────────────
data "aws_ami" "amazon_linux_2" {
  most_recent = true
  owners      = ["amazon"]
  filter {
    name   = "name"
    values = ["amzn2-ami-hvm-*-x86_64-gp2"]
  }
  filter {
    name   = "state"
    values = ["available"]
  }
}

# ═════════════════════════════════════════════════════════════════════════════
# PHASE 1 — Shared infrastructure (always deployed, shared by APP and DESKTOP)
# ═════════════════════════════════════════════════════════════════════════════

# ── Security Group — AppStream Fleet ──────────────────────────────────────────
# Shared by both APP and DESKTOP fleets — same outbound rules, same VPC
resource "aws_security_group" "appstream_sg" {
  name        = local.fleet_sg
  description = "AppStream fleet — outbound to app servers and VPC endpoints"
  vpc_id      = var.vpc_id

  egress {
    description = "HTTPS to VPC endpoints"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }
  egress {
    description = "SSH to app servers"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }
  egress {
    description = "HTTP to app servers"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }
  egress {
    description = "App server custom port"
    from_port   = 8080
    to_port     = 8080
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }

  tags = merge(local.tags, { Name = local.fleet_sg })
}

# ── Security Group — VPC Interface Endpoints ──────────────────────────────────
resource "aws_security_group" "endpoint_sg" {
  name        = local.endpoint_sg
  description = "AppStream VPC endpoints — HTTPS from AppStream fleet only"
  vpc_id      = var.vpc_id

  ingress {
    description     = "HTTPS from AppStream fleet"
    from_port       = 443
    to_port         = 443
    protocol        = "tcp"
    security_groups = [aws_security_group.appstream_sg.id]
  }

  tags = merge(local.tags, { Name = local.endpoint_sg })
}

# ── Security Group — Test EC2 (PoC only) ──────────────────────────────────────
resource "aws_security_group" "test_ec2_sg" {
  name        = "${var.project}-test-ec2-sg"
  description = "Allow SSH and HTTP from AppStream instances only"
  vpc_id      = var.vpc_id

  ingress {
    description     = "SSH from AppStream"
    from_port       = 22
    to_port         = 22
    protocol        = "tcp"
    security_groups = [aws_security_group.appstream_sg.id]
  }
  ingress {
    description     = "HTTP from AppStream"
    from_port       = 80
    to_port         = 80
    protocol        = "tcp"
    security_groups = [aws_security_group.appstream_sg.id]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = merge(local.tags, { Name = "${var.project}-test-ec2-sg" })
}

# ── Test EC2 — nginx + SSH (PoC connectivity validation) ──────────────────────
resource "aws_instance" "test_ec2" {
  ami                    = data.aws_ami.amazon_linux_2.id
  instance_type          = "t3.micro"
  subnet_id              = var.private_subnet_id
  vpc_security_group_ids = [aws_security_group.test_ec2_sg.id]

  user_data = <<-EOF
    #!/bin/bash
    yum update -y
    yum install -y nginx
    systemctl start nginx
    systemctl enable nginx
    echo "<h1>${var.project} AppStream PoC</h1><p>Browser: OK | SSH: OK</p><p>Server: $(hostname -I)</p>" \
      > /usr/share/nginx/html/index.html
    echo "ec2-user:${var.ec2_password}" | chpasswd
    sed -i 's/PasswordAuthentication no/PasswordAuthentication yes/' /etc/ssh/sshd_config
    systemctl restart sshd
  EOF

  tags = merge(local.tags, { Name = "${var.project}-test-ec2" })
}

# ── VPC Interface Endpoints ────────────────────────────────────────────────────
resource "aws_vpc_endpoint" "appstream_streaming" {
  vpc_id              = var.vpc_id
  service_name        = "com.amazonaws.${var.region}.appstream.streaming"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = [var.private_subnet_id]
  security_group_ids  = [aws_security_group.endpoint_sg.id]
  private_dns_enabled = true

  tags = merge(local.tags, { Name = "${var.project}-appstream-streaming-ep" })
}

resource "aws_vpc_endpoint" "appstream_api" {
  vpc_id              = var.vpc_id
  service_name        = "com.amazonaws.${var.region}.appstream.api"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = [var.private_subnet_id]
  security_group_ids  = [aws_security_group.endpoint_sg.id]
  private_dns_enabled = true

  tags = merge(local.tags, { Name = "${var.project}-appstream-api-ep" })
}

# ── AppStream Service Role ────────────────────────────────────────────────────
resource "aws_iam_role" "appstream_service" {
  name = "AmazonAppStreamServiceAccess"
  path = "/service-role/"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "appstream.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "appstream_service" {
  role       = aws_iam_role.appstream_service.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonAppStreamServiceAccess"
}

resource "time_sleep" "iam_propagation" {
  depends_on      = [aws_iam_role_policy_attachment.appstream_service]
  create_duration = "20s"
}

# ── AppStream Image Builder ────────────────────────────────────────────────────
# MANUAL STEP after this reaches RUNNING:
#   Console → WorkSpaces Applications → Image Builders → Connect
#   Install apps → Image Assistant → name: var.appstream_custom_image → Create Image
#   Same image is used by both APP and DESKTOP fleets
resource "aws_appstream_image_builder" "poc_builder" {
  name                           = local.builder_name
  instance_type                  = var.instance_type
  image_name                     = var.appstream_base_image
  enable_default_internet_access = false

  vpc_config {
    subnet_ids         = [var.private_subnet_id]
    security_group_ids = [aws_security_group.appstream_sg.id]
  }

  depends_on = [time_sleep.iam_propagation]

  tags = merge(local.tags, { Name = local.builder_name })
}

# ═════════════════════════════════════════════════════════════════════════════
# PHASE 2 — APP Fleet + Stack
# Deployed when mode = "APP" or "BOTH"
# Fleet name: {project}-fleet
# ═════════════════════════════════════════════════════════════════════════════

resource "aws_appstream_fleet" "poc_fleet_app" {
  count         = local.deploy_app ? 1 : 0
  name          = "${var.project}-fleet"
  instance_type = var.instance_type
  fleet_type    = "ON_DEMAND"
  image_name    = var.appstream_custom_image
  stream_view   = "APP"

  compute_capacity {
    desired_instances = var.desired_instances
  }

  vpc_config {
    subnet_ids         = [var.private_subnet_id]
    security_group_ids = [aws_security_group.appstream_sg.id]
  }

  max_user_duration_in_seconds   = var.max_user_duration
  disconnect_timeout_in_seconds  = var.disconnect_timeout
  enable_default_internet_access = false

  tags = merge(local.tags, { Name = "${var.project}-fleet" })
}

resource "aws_appstream_stack" "poc_stack_app" {
  count        = local.deploy_app ? 1 : 0
  name         = "${var.project}-stack"
  display_name = "${var.project} Training Lab (APP)"
  description  = "${var.project} remote training — APP mode"

  user_settings {
    action     = "CLIPBOARD_COPY_FROM_LOCAL_DEVICE"
    permission = "ENABLED"
  }
  user_settings {
    action     = "CLIPBOARD_COPY_TO_LOCAL_DEVICE"
    permission = "ENABLED"
  }
  user_settings {
    action     = "FILE_UPLOAD"
    permission = "DISABLED"
  }
  user_settings {
    action     = "FILE_DOWNLOAD"
    permission = "DISABLED"
  }
  user_settings {
    action     = "PRINTING_TO_LOCAL_DEVICE"
    permission = "DISABLED"
  }

  tags = merge(local.tags, { Name = "${var.project}-stack" })
}

resource "aws_appstream_fleet_stack_association" "poc_app" {
  count      = local.deploy_app ? 1 : 0
  fleet_name = aws_appstream_fleet.poc_fleet_app[0].name
  stack_name = aws_appstream_stack.poc_stack_app[0].name
}

# ═════════════════════════════════════════════════════════════════════════════
# PHASE 2 — DESKTOP Fleet + Stack
# Deployed when mode = "DESKTOP" or "BOTH"
# Fleet name: {project}-fleet-desktop
# Same image as APP — stream_view on the fleet controls what users see
# ═════════════════════════════════════════════════════════════════════════════

resource "aws_appstream_fleet" "poc_fleet_desktop" {
  count         = local.deploy_desktop ? 1 : 0
  name          = "${var.project}-fleet-desktop"
  instance_type = var.instance_type
  fleet_type    = "ON_DEMAND"
  image_name    = var.appstream_custom_image
  stream_view   = "DESKTOP"

  compute_capacity {
    desired_instances = var.desired_instances
  }

  vpc_config {
    subnet_ids         = [var.private_subnet_id]
    security_group_ids = [aws_security_group.appstream_sg.id]
  }

  max_user_duration_in_seconds   = var.max_user_duration
  disconnect_timeout_in_seconds  = var.disconnect_timeout
  enable_default_internet_access = false

  tags = merge(local.tags, { Name = "${var.project}-fleet-desktop" })
}

resource "aws_appstream_stack" "poc_stack_desktop" {
  count        = local.deploy_desktop ? 1 : 0
  name         = "${var.project}-stack-desktop"
  display_name = "${var.project} Training Lab (DESKTOP)"
  description  = "${var.project} remote training — DESKTOP mode"

  user_settings {
    action     = "CLIPBOARD_COPY_FROM_LOCAL_DEVICE"
    permission = "ENABLED"
  }
  user_settings {
    action     = "CLIPBOARD_COPY_TO_LOCAL_DEVICE"
    permission = "ENABLED"
  }
  user_settings {
    action     = "FILE_UPLOAD"
    permission = "DISABLED"
  }
  user_settings {
    action     = "FILE_DOWNLOAD"
    permission = "DISABLED"
  }
  user_settings {
    action     = "PRINTING_TO_LOCAL_DEVICE"
    permission = "DISABLED"
  }

  tags = merge(local.tags, { Name = "${var.project}-stack-desktop" })
}

resource "aws_appstream_fleet_stack_association" "poc_desktop" {
  count      = local.deploy_desktop ? 1 : 0
  fleet_name = aws_appstream_fleet.poc_fleet_desktop[0].name
  stack_name = aws_appstream_stack.poc_stack_desktop[0].name
}

# ── AppStream Test User ───────────────────────────────────────────────────────
resource "aws_appstream_user" "test_user" {
  authentication_type = "USERPOOL"
  user_name           = var.test_user_email
  first_name          = split(".", split("@", var.test_user_email)[0])[0]
  last_name           = "User"
}

resource "aws_appstream_user_stack_association" "test_user_app" {
  count               = local.deploy_app ? 1 : 0
  authentication_type = "USERPOOL"
  stack_name          = aws_appstream_stack.poc_stack_app[0].name
  user_name           = var.test_user_email
  depends_on          = [aws_appstream_user.test_user]
}

resource "aws_appstream_user_stack_association" "test_user_desktop" {
  count               = local.deploy_desktop ? 1 : 0
  authentication_type = "USERPOOL"
  stack_name          = aws_appstream_stack.poc_stack_desktop[0].name
  user_name           = var.test_user_email
  depends_on          = [aws_appstream_user.test_user]
}
