# Customer Example — current deployment
# Copy this file and edit to replicate for a new customer

project           = "your-project"
region            = "us-west-2"
aws_profile       = "YourSSOProfile"
vpc_id            = "vpc-xxxxxxxxxxxx"
private_subnet_id = "subnet-xxxxxxxxxxxx"
vpc_cidr          = "10.0.0.0/24"

appstream_base_image   = "AppStream-WinServer2022-11-10-2025"
appstream_custom_image = "your-project-image"
instance_type          = "stream.standard.large"
desired_instances      = 1
stream_view            = "APP"

test_user_email = "admin@your-company.com"

tags = {
  Project     = "YourProject-PoC"
  Environment = "poc"
}
