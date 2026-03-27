## variables.tf — all parameters here; copy to a .tfvars file to replicate for a new customer
##
## New customer example (customer2.tfvars):
##   project           = "customer2-poc"
##   region            = "us-east-1"
##   vpc_id            = "vpc-xxxxxxxx"
##   private_subnet_id = "subnet-xxxxxxxx"
##   vpc_cidr          = "10.x.x.x/xx"
##   mode              = "APP"          # or DESKTOP or BOTH
##
## Deploy: terraform apply -var-file=customer2.tfvars

variable "project" {
  description = "Project prefix — all resource names derived from this. Change to replicate for a new customer."
  default     = "your-project"
}

variable "region" {
  default = "us-west-2"
}

variable "aws_profile" {
  description = "AWS CLI profile name (SSO or named profile). Leave empty to use env vars (AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY) instead."
  default     = ""
}

variable "vpc_id" {
  default = "vpc-xxxxxxxxxxxx"
}

variable "private_subnet_id" {
  default = "subnet-xxxxxxxxxxxx"
}

variable "vpc_cidr" {
  default = "10.0.0.0/24"
}

variable "appstream_base_image" {
  description = "AWS managed base image for Image Builder"
  default     = "AppStream-WinServer2022-11-10-2025"
}

variable "appstream_custom_image" {
  description = "Custom image built from Image Builder after manual app install. Used by both APP and DESKTOP fleets."
  default     = "your-project-image"
}

variable "mode" {
  description = <<-EOT
    Streaming mode to deploy:
      APP     — individual app windows only
      DESKTOP — full Windows desktop only
      BOTH    — APP and DESKTOP fleets side by side (same image, same SGs)

    Changing APP → BOTH adds DESKTOP resources without touching the APP fleet.
    Changing DESKTOP → BOTH adds APP resources without touching the DESKTOP fleet.
  EOT
  default = "APP"
  validation {
    condition     = contains(["APP", "DESKTOP", "BOTH"], var.mode)
    error_message = "mode must be APP, DESKTOP, or BOTH."
  }
}

variable "desired_instances" {
  description = "Number of concurrent streaming instances per fleet"
  default     = 1
}

variable "instance_type" {
  description = "AppStream instance type"
  default     = "stream.standard.large"
}

variable "max_user_duration" {
  description = "Max session length in seconds (default 4 hours)"
  default     = 14400
}

variable "disconnect_timeout" {
  description = "Idle disconnect timeout in seconds (default 5 min)"
  default     = 300
}

variable "test_user_email" {
  description = "Email for AppStream test user — invite sent automatically"
  default     = "admin@your-company.com"
}

variable "tags" {
  description = "Tags applied to all resources"
  type        = map(string)
  default     = { Project = "YourProject-PoC" }
}

variable "ec2_password" {
  description = "Password for ec2-user on the test EC2 instance. Override in your .tfvars — do not use the default in production."
  default     = "ChangeMe123!"
  sensitive   = true
}
