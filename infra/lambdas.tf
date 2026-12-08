# lambdas.tf - Funciones, versiones inmutables, alias "vivo" y disparador desde SQS.
#
# Entrega 4:
#   * El paquete ya no lo arma Terraform: lo construye scripts/build_reproducible.py
#     (zip determinista). El pipeline lo construye una sola vez y promueve el MISMO
#     archivo, con el mismo SHA-256, de dev a prod: lo que se probó es lo que se despliega.
#   * Cada apply publica una versión inmutable (publish = true).
#   * El tráfico no llama a $LATEST sino al alias "vivo". El canary
#     (scripts/canary.py) mueve el peso del alias entre la versión estable y la nueva.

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
  filename         = var.artefacto_lambda
  source_code_hash = filebase64sha256(var.artefacto_lambda)
  publish          = true # Versión inmutable por cada cambio de código o configuración

  reserved_concurrent_executions = var.concurrencia_reservada[each.key]

  # Trazas distribuidas: API Gateway -> Lambda -> DynamoDB/SQS -> Lambda (X-Ray).
  tracing_config {
    mode = "Active"
  }

  environment {
    variables = merge(local.variables_comunes, { SERVICIO = each.key })
  }

  depends_on = [aws_cloudwatch_log_group.lambda, aws_iam_role_policy.lambda]
}

# Alias estable por función. Terraform lo crea apuntando a la versión publicada,
# pero después NO lo toca: quien mueve el tráfico es el canary del pipeline.
# Si Terraform reescribiera function_version, cada apply mandaría el 100 % del
# tráfico a la versión nueva y anularía el canary.
resource "aws_lambda_alias" "vivo" {
  for_each         = local.handlers
  name             = "vivo"
  description      = "Tráfico de producción. Peso controlado por scripts/canary.py"
  function_name    = aws_lambda_function.fn[each.key].function_name
  function_version = aws_lambda_function.fn[each.key].version

  lifecycle {
    ignore_changes = [function_version, routing_config]
  }
}

# Trigger: SQS -> alias de notificar. Lambda hace el polling; solo los mensajes que la
# función reporta como fallidos vuelven a la cola (ReportBatchItemFailures).
resource "aws_lambda_event_source_mapping" "eventos" {
  event_source_arn = aws_sqs_queue.eventos.arn
  # En AWS el consumidor también entra por el alias; en Floci, por la función (ver api.tf).
  function_name                      = var.usar_emulador ? aws_lambda_function.fn["notificar"].arn : aws_lambda_alias.vivo["notificar"].arn
  batch_size                         = 10
  maximum_batching_window_in_seconds = 1
  function_response_types            = ["ReportBatchItemFailures"]

  scaling_config {
    maximum_concurrency = 5 # Techo de consumidores: protege a los proveedores de envío
  }
}
