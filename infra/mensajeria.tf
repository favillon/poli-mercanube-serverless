# mensajeria.tf - Cola de eventos de pedidos y su cola de mensajes fallidos (DLQ).

resource "aws_sqs_queue" "eventos_dlq" {
  name                      = "${local.nombre}-eventos-pedidos-dlq"
  message_retention_seconds = 1209600 # 14 días para investigar y reprocesar
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "eventos" {
  name                       = "${local.nombre}-eventos-pedidos"
  visibility_timeout_seconds = 30     # >= 6 x timeout de la Lambda (5 s)
  message_retention_seconds  = 345600 # 4 días
  receive_wait_time_seconds  = 10     # Long polling: menos llamadas vacías
  sqs_managed_sse_enabled    = true

  # Reintentos: tras N recepciones fallidas el mensaje pasa a la DLQ.
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.eventos_dlq.arn
    maxReceiveCount     = var.max_recepciones
  })
}

# Solo la cola principal puede usar la DLQ.
resource "aws_sqs_queue_redrive_allow_policy" "dlq" {
  queue_url = aws_sqs_queue.eventos_dlq.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.eventos.arn]
  })
}
