resource "aws_db_instance" "projects" {
  engine                  = "postgres"
  engine_version          = "14.12"
  instance_class          = "db.t4g.medium"
  allocated_storage       = 50
  backup_retention_period = 7
  publicly_accessible     = false
}
