output "fleet_name" {
  value       = aws_appstream_fleet.poc_fleet.name
  description = "AppStream fleet name"
}

output "stack_name" {
  value       = aws_appstream_stack.poc_stack.name
  description = "AppStream stack name"
}

output "stream_view" {
  value       = var.stream_view
  description = "Streaming mode: APP or DESKTOP"
}

output "image_builder_name" {
  value       = aws_appstream_image_builder.poc_builder.name
  description = "Connect via console to install apps and create image"
}

output "test_ec2_private_ip" {
  value       = aws_instance.test_ec2.private_ip
  description = "Test EC2 IP — SSH (PuTTY) and HTTP (Chrome) from AppStream"
}

output "next_steps" {
  value = <<-EOT
    ── NEXT STEPS ──────────────────────────────────────────────────────
    1. Console → WorkSpaces Applications → Image Builders → ${aws_appstream_image_builder.poc_builder.name} → Connect
    2. Install apps → Image Assistant → name: ${var.appstream_custom_image} → Create Image
    3. Update appstream_custom_image in tfvars if needed → terraform apply
    4. Check email (${var.test_user_email}) for AppStream invite
    5. Login → stream view: ${var.stream_view}
       Browser test : http://${aws_instance.test_ec2.private_ip}
       SSH test     : PuTTY → ${aws_instance.test_ec2.private_ip}:22  user: ec2-user  pass: <ec2_password variable>

    To deploy DESKTOP mode alongside this:
      terraform apply -var="stream_view=DESKTOP"
    ────────────────────────────────────────────────────────────────────
  EOT
}
