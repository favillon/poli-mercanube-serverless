# observabilidad.tf - Logs, SLO, alertas por burn rate, p95/p99 y tablero.
#
# Entrega 4: las alarmas ya no se definen por "número de errores", sino contra
# los objetivos de servicio (SLO). Un SLO de 99,9 % en 30 días deja un presupuesto
# de error de 0,1 % (unos 43 minutos). Se alerta según la VELOCIDAD con que se
# gasta ese presupuesto (burn rate), con dos ventanas como recomienda Google SRE:
#   - Rápida: 14,4x durante 1 h (y confirmada en 5 min)  -> se gasta el 2 % del
#     presupuesto mensual en una hora. Página al equipo de guardia.
#   - Lenta:   6x durante 6 h (y confirmada en 30 min)   -> se gasta el 5 % en 6 h.
#     Abre ticket; no despierta a nadie.

locals {
  presupuesto_error = 1 - var.slo_disponibilidad # 0,001 para 99,9 %
  api_dims = {
    ApiName = aws_api_gateway_rest_api.api.name
    Stage   = aws_api_gateway_stage.dev.stage_name
  }
  ventanas_burn = {
    rapida_larga = { periodo = 3600, factor = 14.4 }
    rapida_corta = { periodo = 300, factor = 14.4 }
    lenta_larga  = { periodo = 21600, factor = 6 }
    lenta_corta  = { periodo = 1800, factor = 6 }
  }
}

resource "aws_cloudwatch_log_group" "lambda" {
  for_each          = toset(local.funciones)
  name              = "/aws/lambda/${local.nombre}-${each.key}"
  retention_in_days = 14 # Evita costo de logs infinitos
}

resource "aws_cloudwatch_log_group" "api_acceso" {
  name              = "/aws/apigateway/${local.nombre}-acceso"
  retention_in_days = 14
}

# ---------- Canal de alertas ----------
resource "aws_sns_topic" "alertas" {
  name              = "${local.nombre}-alertas"
  kms_master_key_id = "alias/aws/sns" # Cifrado en reposo
}

resource "aws_sns_topic_subscription" "guardia" {
  count     = var.correo_alertas == "" ? 0 : 1
  topic_arn = aws_sns_topic.alertas.arn
  protocol  = "email"
  endpoint  = var.correo_alertas
}

# ---------- SLO 1: disponibilidad del API (no 5XX) -> burn rate ----------
resource "aws_cloudwatch_metric_alarm" "burn_rate" {
  for_each            = local.ventanas_burn
  alarm_name          = "${local.nombre}-slo-disponibilidad-${each.key}"
  alarm_description   = "Tasa de 5XX supera ${each.value.factor}x el presupuesto de error en ${each.value.periodo / 60} min"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  threshold           = each.value.factor * local.presupuesto_error
  treat_missing_data  = "notBreaching"

  metric_query {
    id          = "tasa_error"
    expression  = "IF(total > 0, errores / total, 0)"
    label       = "Fracción de respuestas 5XX"
    return_data = true
  }
  metric_query {
    id = "errores"
    metric {
      namespace   = "AWS/ApiGateway"
      metric_name = "5XXError"
      dimensions  = local.api_dims
      period      = each.value.periodo
      stat        = "Sum"
    }
  }
  metric_query {
    id = "total"
    metric {
      namespace   = "AWS/ApiGateway"
      metric_name = "Count"
      dimensions  = local.api_dims
      period      = each.value.periodo
      stat        = "Sum"
    }
  }
}

# Multiventana: solo alerta si la ventana larga Y la corta superan el umbral.
# La larga evita falsos positivos; la corta hace que la alerta se apague rápido
# cuando el problema ya se resolvió.
resource "aws_cloudwatch_composite_alarm" "burn_rapido" {
  alarm_name        = "${local.nombre}-slo-burn-rapido-PAGINA"
  alarm_description = "Consumo rápido del presupuesto de error: atender ya (runbook RB-01)"
  alarm_rule        = "ALARM(\"${aws_cloudwatch_metric_alarm.burn_rate["rapida_larga"].alarm_name}\") AND ALARM(\"${aws_cloudwatch_metric_alarm.burn_rate["rapida_corta"].alarm_name}\")"
  alarm_actions     = [aws_sns_topic.alertas.arn]
}

resource "aws_cloudwatch_composite_alarm" "burn_lento" {
  alarm_name        = "${local.nombre}-slo-burn-lento-TICKET"
  alarm_description = "Consumo sostenido del presupuesto de error: revisar en horario laboral (RB-02)"
  alarm_rule        = "ALARM(\"${aws_cloudwatch_metric_alarm.burn_rate["lenta_larga"].alarm_name}\") AND ALARM(\"${aws_cloudwatch_metric_alarm.burn_rate["lenta_corta"].alarm_name}\")"
  alarm_actions     = [aws_sns_topic.alertas.arn]
}

# ---------- SLO 2: latencia p95 y p99 del API ----------
resource "aws_cloudwatch_metric_alarm" "latencia_p95" {
  alarm_name          = "${local.nombre}-api-latencia-p95"
  alarm_description   = "p95 de latencia del API > ${var.umbral_p95_ms} ms (RNF-03)"
  namespace           = "AWS/ApiGateway"
  metric_name         = "Latency"
  dimensions          = local.api_dims
  extended_statistic  = "p95"
  period              = 300
  evaluation_periods  = 3 # 15 min sostenidos: un pico aislado no despierta a nadie
  datapoints_to_alarm = 3
  threshold           = var.umbral_p95_ms
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alertas.arn]
}

resource "aws_cloudwatch_metric_alarm" "latencia_p99" {
  alarm_name          = "${local.nombre}-api-latencia-p99"
  alarm_description   = "p99 de latencia del API > ${var.umbral_p99_ms} ms: cola larga (cold starts, reintentos)"
  namespace           = "AWS/ApiGateway"
  metric_name         = "Latency"
  dimensions          = local.api_dims
  extended_statistic  = "p99"
  period              = 300
  evaluation_periods  = 3
  datapoints_to_alarm = 2
  threshold           = var.umbral_p99_ms
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alertas.arn]
}

# ---------- SLO 3: frescura de notificaciones (99 % < 60 s) ----------
resource "aws_cloudwatch_metric_alarm" "frescura_p99" {
  alarm_name          = "${local.nombre}-notificacion-frescura-p99"
  alarm_description   = "El p99 de la edad del evento al notificar supera 60 s"
  namespace           = "MercaNube/Serverless"
  metric_name         = "EdadEventoNotificado"
  dimensions          = { Servicio = "notificar", Funcion = "notificar" }
  extended_statistic  = "p99"
  period              = 300
  evaluation_periods  = 2
  threshold           = 60
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alertas.arn]
}

# ---------- Alarmas de síntomas operativos (entrega 2) ----------
# Cualquier mensaje en la DLQ es un pedido sin notificar.
resource "aws_cloudwatch_metric_alarm" "dlq_con_mensajes" {
  alarm_name          = "${local.nombre}-dlq-con-mensajes"
  alarm_description   = "Hay eventos de pedidos que agotaron los reintentos (runbook RB-03: redrive)"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.eventos_dlq.name }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alertas.arn]
}

# Errores por función: también es la señal que usa el canary para revertir.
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
  alarm_actions       = [aws_sns_topic.alertas.arn]
}

# Saturación: la función está llegando a su techo de concurrencia.
resource "aws_cloudwatch_metric_alarm" "throttles" {
  for_each            = toset(local.funciones)
  alarm_name          = "${local.nombre}-${each.key}-throttles"
  namespace           = "AWS/Lambda"
  metric_name         = "Throttles"
  dimensions          = { FunctionName = "${local.nombre}-${each.key}" }
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alertas.arn]
}

# El consumidor se está atrasando (edad del mensaje más antiguo).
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
  alarm_actions       = [aws_sns_topic.alertas.arn]
}

# ---------- Tablero: las cuatro señales doradas del flujo de pedidos ----------
resource "aws_cloudwatch_dashboard" "pedidos" {
  dashboard_name = "${local.nombre}-pedidos-slo"
  dashboard_body = jsonencode({
    widgets = [
      {
        type = "metric", x = 0, y = 0, width = 12, height = 6
        properties = {
          title       = "Latencia del API (p50 / p95 / p99)"
          region      = var.region
          metrics     = [for p in ["p50", "p95", "p99"] : ["AWS/ApiGateway", "Latency", "ApiName", local.api_dims.ApiName, "Stage", local.api_dims.Stage, { stat = p, label = p }]]
          annotations = { horizontal = [{ value = var.umbral_p95_ms, label = "SLO p95" }] }
        }
      },
      {
        type = "metric", x = 12, y = 0, width = 12, height = 6
        properties = {
          title  = "Tráfico y errores (Count, 4XX, 5XX)"
          region = var.region
          metrics = [for m in ["Count", "4XXError", "5XXError"] :
          ["AWS/ApiGateway", m, "ApiName", local.api_dims.ApiName, "Stage", local.api_dims.Stage, { stat = "Sum" }]]
        }
      },
      {
        type = "metric", x = 0, y = 6, width = 12, height = 6
        properties = {
          title  = "Saturación: concurrencia y throttles por función"
          region = var.region
          metrics = concat(
            [for f in local.funciones : ["AWS/Lambda", "ConcurrentExecutions", "FunctionName", "${local.nombre}-${f}", { stat = "Maximum" }]],
            [for f in local.funciones : ["AWS/Lambda", "Throttles", "FunctionName", "${local.nombre}-${f}", { stat = "Sum" }]]
          )
        }
      },
      {
        type = "metric", x = 12, y = 6, width = 12, height = 6
        properties = {
          title  = "Cola de eventos: profundidad, edad y DLQ"
          region = var.region
          metrics = [
            ["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", aws_sqs_queue.eventos.name],
            ["AWS/SQS", "ApproximateAgeOfOldestMessage", "QueueName", aws_sqs_queue.eventos.name],
            ["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", aws_sqs_queue.eventos_dlq.name, { label = "DLQ" }]
          ]
        }
      }
    ]
  })
}
