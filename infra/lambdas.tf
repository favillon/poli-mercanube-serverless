# lambdas.tf - Funciones y su disparador desde SQS.

# Empaqueta src/ en un zip. Las tres funciones comparten paquete (comun.py)
# y cambian solo el handler; en prod cada una tendría su propio artefacto.
data "archive_file" "codigo" {
  type        = "zip"
  source_dir  = "${path.module}/../src"
  output_path = "${path.module}/build/funciones.zip"
  excludes    = ["__pycache__"]
}

locals {
  handlers = {
    "crear-pedido"     = "crear_pedido.handler"
    "consultar-pedido" = "consultar_pedido.handler"
    "notificar"        = "notificar.handler"
  }
  variables_comunes = {
    TABLA_PEDIDOS       = aws_dynamodb_table.pedidos.name
    TABLA_IDEMPOTENCIA  = aws_dynamodb_table.idempotencia.name
    COLA_EVENTOS_URL    = aws_sqs_queue.eventos.url
    BUCKET_COMPROBANTES = aws_s3_bucket.comprobantes.bucket
    SECRET_ID           = aws_secretsmanager_secret.config.arn # Solo el ID, nunca el valor
    MAX_RECEPCIONES     = tostring(var.max_recepciones)
    AMBIENTE            = var.ambiente
  }
}

resource "aws_lambda_function" "fn" {
  for_each         = local.handlers
  function_name    = "${local.nombre}-${each.key}"
  role             = aws_iam_role.lambda[each.key].arn
  handler          = each.value
  runtime          = "python3.12"
  architectures    = ["x86_64"]
  memory_size      = 256 # Más memoria = más CPU = cold start más corto
  timeout          = 5
  filename         = data.archive_file.codigo.output_path
  source_code_hash = data.archive_file.codigo.output_base64sha256

  environment {
    variables = merge(local.variables_comunes, { SERVICIO = each.key })
  }

  depends_on = [aws_cloudwatch_log_group.lambda, aws_iam_role_policy.lambda]
}

# Trigger: SQS -> notificar. Lambda hace el polling; solo los mensajes que la
# función reporta como fallidos vuelven a la cola (ReportBatchItemFailures).
resource "aws_lambda_event_source_mapping" "eventos" {
  event_source_arn                   = aws_sqs_queue.eventos.arn
  function_name                      = aws_lambda_function.fn["notificar"].arn
  batch_size                         = 10
  maximum_batching_window_in_seconds = 1
  function_response_types            = ["ReportBatchItemFailures"]

  scaling_config {
    maximum_concurrency = 5 # Techo de consumidores: protege a los proveedores de envío
  }
}
