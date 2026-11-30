# datos.tf - Almacenamiento: DynamoDB (pedidos e idempotencia) y S3 (comprobantes).

# Pedidos: la llave de partición es el comercio, así cada consulta queda
# confinada a un tenant (aislamiento, RNF-09).
resource "aws_dynamodb_table" "pedidos" {
  name         = "${local.nombre}-pedidos"
  billing_mode = "PAY_PER_REQUEST" # Escala con la demanda; sin capacidad que planear
  hash_key     = "tenant_id"
  range_key    = "pedido_id"

  attribute {
    name = "tenant_id"
    type = "S"
  }
  attribute {
    name = "pedido_id"
    type = "S"
  }

  server_side_encryption { enabled = true } # Cifrado en reposo (RNF-04)
  point_in_time_recovery { enabled = true } # Recuperación a un punto en el tiempo (RNF-06)
}

# Idempotencia: claves de la API ("tenant#Idempotency-Key") y del consumidor
# ("evento#<id>"). El TTL borra los registros vencidos sin costo.
resource "aws_dynamodb_table" "idempotencia" {
  name         = "${local.nombre}-idempotencia"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"

  attribute {
    name = "pk"
    type = "S"
  }

  ttl {
    attribute_name = "expira_en"
    enabled        = true
  }

  server_side_encryption { enabled = true }
}

# Comprobantes firmados, con prefijo por comercio: tenant_0001/comprobantes/...
resource "aws_s3_bucket" "comprobantes" {
  bucket        = "${local.nombre}-comprobantes"
  force_destroy = true # Solo en local, para que "terraform destroy" limpie todo
}

resource "aws_s3_bucket_public_access_block" "comprobantes" {
  bucket                  = aws_s3_bucket.comprobantes.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "comprobantes" {
  bucket = aws_s3_bucket.comprobantes.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_versioning" "comprobantes" {
  bucket = aws_s3_bucket.comprobantes.id
  versioning_configuration { status = "Enabled" }
}
