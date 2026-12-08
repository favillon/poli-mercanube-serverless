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

  # Entrega 4 - alta disponibilidad:
  #  * DynamoDB ya replica cada escritura en 3 zonas de disponibilidad de la región.
  #  * En prod, Global Tables agrega réplicas en otra región (activo-activo, RPO de
  #    segundos) para sobrevivir a la caída de una región completa. Exige streams.
  #  * deletion_protection evita que un terraform destroy o un error humano borre pedidos.
  stream_enabled              = length(var.regiones_replica) > 0
  stream_view_type            = length(var.regiones_replica) > 0 ? "NEW_AND_OLD_IMAGES" : null
  deletion_protection_enabled = var.ambiente == "prod"

  dynamic "replica" {
    for_each = toset(var.regiones_replica)
    content {
      region_name            = replica.value
      point_in_time_recovery = true
    }
  }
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
  # Hallazgo de la política OPA en la entrega 4: sin esta tabla, un reintento
  # podría duplicar pedidos. En prod se protege igual que la de pedidos.
  deletion_protection_enabled = var.ambiente == "prod"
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

# Entrega 4 (CKV2_AWS_61): ciclo de vida de los comprobantes. Pasan a acceso
# infrecuente a los 30 días y las versiones antiguas se borran a los 90: el
# versionado protege contra borrados accidentales sin acumular costo indefinido.
resource "aws_s3_bucket_lifecycle_configuration" "comprobantes" {
  bucket = aws_s3_bucket.comprobantes.id
  rule {
    id     = "comprobantes"
    status = "Enabled"
    filter {}
    transition {
      days          = 30
      storage_class = "STANDARD_IA"
    }
    noncurrent_version_expiration { noncurrent_days = 90 }
    abort_incomplete_multipart_upload { days_after_initiation = 1 }
  }
}
