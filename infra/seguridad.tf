# seguridad.tf - Secretos y roles IAM con mínimo privilegio (un rol por función).

# ---------- Secretos ----------
# La llave HMAC se genera aquí y nunca se escribe en el código ni en .tfvars.
# (En AWS real se cargaría fuera de Terraform o con rotación automática, para
#  que tampoco quede en el estado; ver sección 3 del documento.)
resource "random_password" "firma_hmac" {
  length  = 48
  special = false
}

resource "aws_secretsmanager_secret" "config" {
  name                    = "${local.nombre}/pedidos/config"
  description             = "Mapa API key -> comercio y llave de firma de comprobantes"
  recovery_window_in_days = 0 # Local: borrado inmediato. En prod: 7-30 días.
}

resource "aws_secretsmanager_secret_version" "config" {
  secret_id = aws_secretsmanager_secret.config.id
  secret_string = jsonencode({
    # El tenant se deriva del API key validado por API Gateway, nunca del cliente.
    tenants_por_api_key = { for t, k in aws_api_gateway_api_key.tenant : k.id => t }
    firma_hmac          = random_password.firma_hmac.result
  })
}

# ---------- Roles IAM ----------
data "aws_iam_policy_document" "asumir_lambda" {
  statement {
    sid     = "ConfianzaLambda"
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

locals {
  funciones = ["crear-pedido", "consultar-pedido", "notificar"]
}

resource "aws_iam_role" "lambda" {
  for_each           = toset(local.funciones)
  name               = "${local.nombre}-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.asumir_lambda.json
}

# Permiso común: escribir SOLO en su propio log group.
data "aws_iam_policy_document" "logs" {
  for_each = toset(local.funciones)
  statement {
    sid       = "EscribirLogsPropios"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.lambda[each.key].arn}:*"]
  }
  # Excepción documentada: X-Ray no admite permisos a nivel de recurso, por eso
  # exige "*". La política OPA (policies/terraform/iam.rego) permite el comodín
  # SOLO para estas dos acciones y rechaza cualquier otro.
  statement {
    sid       = "TrazasXRay"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
    resources = ["*"]
  }
}

# crear-pedido: escribir pedidos e idempotencia, publicar en la cola, leer el secreto.
data "aws_iam_policy_document" "crear_pedido" {
  source_policy_documents = [data.aws_iam_policy_document.logs["crear-pedido"].json]
  statement {
    sid       = "EscribirPedidos"
    actions   = ["dynamodb:PutItem", "dynamodb:GetItem"]
    resources = [aws_dynamodb_table.pedidos.arn]
  }
  statement {
    sid       = "Idempotencia"
    actions   = ["dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.idempotencia.arn]
  }
  statement {
    sid       = "PublicarEvento"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.eventos.arn]
  }
  statement {
    sid       = "LeerSecreto"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.config.arn]
  }
}

# consultar-pedido: solo lectura de pedidos.
data "aws_iam_policy_document" "consultar_pedido" {
  source_policy_documents = [data.aws_iam_policy_document.logs["consultar-pedido"].json]
  statement {
    sid       = "LeerPedidos"
    actions   = ["dynamodb:GetItem"]
    resources = [aws_dynamodb_table.pedidos.arn]
  }
  statement {
    sid       = "LeerSecreto"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.config.arn]
  }
}

# notificar: consumir la cola, actualizar pedido, idempotencia, escribir comprobantes.
data "aws_iam_policy_document" "notificar" {
  source_policy_documents = [data.aws_iam_policy_document.logs["notificar"].json]
  statement {
    sid       = "ConsumirCola"
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"]
    resources = [aws_sqs_queue.eventos.arn]
  }
  statement {
    sid       = "ActualizarPedidos"
    actions   = ["dynamodb:GetItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.pedidos.arn]
  }
  statement {
    sid       = "IdempotenciaConsumidor"
    actions   = ["dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem"]
    resources = [aws_dynamodb_table.idempotencia.arn]
  }
  statement {
    sid       = "EscribirComprobantes"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.comprobantes.arn}/*/comprobantes/*"]
  }
  statement {
    sid       = "LeerSecreto"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.config.arn]
  }
}

locals {
  politicas = {
    "crear-pedido"     = data.aws_iam_policy_document.crear_pedido.json
    "consultar-pedido" = data.aws_iam_policy_document.consultar_pedido.json
    "notificar"        = data.aws_iam_policy_document.notificar.json
  }
}

resource "aws_iam_role_policy" "lambda" {
  for_each = toset(local.funciones)
  name     = "minimo-privilegio"
  role     = aws_iam_role.lambda[each.key].id
  policy   = local.politicas[each.key]
}
