# observabilidad.tf - Log groups con retención y alarmas mínimas.

resource "aws_cloudwatch_log_group" "lambda" {
  for_each          = toset(local.funciones)
  name              = "/aws/lambda/${local.nombre}-${each.key}"
  retention_in_days = 14 # Evita costo de logs infinitos
}

# Alarma 1: cualquier mensaje en la DLQ es un pedido sin notificar.
resource "aws_cloudwatch_metric_alarm" "dlq_con_mensajes" {
  alarm_name          = "${local.nombre}-dlq-con-mensajes"
  alarm_description   = "Hay eventos de pedidos que agotaron los reintentos"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.eventos_dlq.name }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}

# Alarma 2: errores de las funciones.
resource "aws_cloudwatch_metric_alarm" "errores_lambda" {
  for_each            = toset(local.funciones)
  alarm_name          = "${local.nombre}-${each.key}-errores"
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = "${local.nombre}-${each.key}" }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}

# Alarma 3: edad del mensaje más antiguo (el consumidor se está atrasando).
resource "aws_cloudwatch_metric_alarm" "cola_atrasada" {
  alarm_name          = "${local.nombre}-cola-atrasada"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateAgeOfOldestMessage"
  dimensions          = { QueueName = aws_sqs_queue.eventos.name }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 120 # segundos
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}
