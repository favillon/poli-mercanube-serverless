# api.tf - API Gateway REST: rutas, API keys por comercio y rate limiting.

resource "aws_api_gateway_rest_api" "api" {
  name           = "${local.nombre}-api-pedidos"
  description    = "API pública de pedidos de MercaNube"
  api_key_source = "HEADER" # El cliente envía x-api-key
  endpoint_configuration { types = ["REGIONAL"] }

  lifecycle { create_before_destroy = true } # Checkov CKV_AWS_237
}

# Entrega 4 (hallazgo de Checkov CKV2_AWS_53): API Gateway valida el cuerpo y los
# parámetros ANTES de invocar la Lambda; un JSON mal formado ya no cuesta una invocación.
resource "aws_api_gateway_request_validator" "completo" {
  rest_api_id                 = aws_api_gateway_rest_api.api.id
  name                        = "cuerpo-y-parametros"
  validate_request_body       = true
  validate_request_parameters = true
}

# /pedidos  y  /pedidos/{pedido_id}
resource "aws_api_gateway_resource" "pedidos" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_rest_api.api.root_resource_id
  path_part   = "pedidos"
}

resource "aws_api_gateway_resource" "pedido" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_resource.pedidos.id
  path_part   = "{pedido_id}"
}

locals {
  rutas = {
    crear    = { recurso = aws_api_gateway_resource.pedidos.id, metodo = "POST", fn = "crear-pedido" }
    consulta = { recurso = aws_api_gateway_resource.pedido.id, metodo = "GET", fn = "consultar-pedido" }
  }
}

resource "aws_api_gateway_method" "m" {
  for_each         = local.rutas
  rest_api_id      = aws_api_gateway_rest_api.api.id
  resource_id      = each.value.recurso
  http_method      = each.value.metodo
  authorization    = "NONE" # Control de acceso por API key + plan de uso
  api_key_required = true   # Sin x-api-key válido -> 403 antes de invocar la Lambda

  request_validator_id = aws_api_gateway_request_validator.completo.id
  request_parameters = each.value.metodo == "POST" ? {
    "method.request.header.Idempotency-Key" = true # Obligatoria: sin ella, 400 en el borde
  } : { "method.request.path.pedido_id" = true }
}

resource "aws_api_gateway_integration" "i" {
  for_each                = local.rutas
  rest_api_id             = aws_api_gateway_rest_api.api.id
  resource_id             = each.value.recurso
  http_method             = aws_api_gateway_method.m[each.key].http_method
  type                    = "AWS_PROXY"
  integration_http_method = "POST"
  # Entrega 4: en AWS la API invoca el alias "vivo", no $LATEST, para que el
  # canary pueda repartir el tráfico entre la versión estable y la nueva.
  # En Floci la integración con un alias falla antes de ejecutar la función
  # (500 en 1 ms en el pipeline), así que en el emulador se invoca la función
  # directamente, como en la entrega 2.
  uri = var.usar_emulador ? aws_lambda_function.fn[each.value.fn].invoke_arn : aws_lambda_alias.vivo[each.value.fn].invoke_arn
}

# Permite que SOLO esta API invoque cada función.
resource "aws_lambda_permission" "api" {
  for_each      = local.rutas
  statement_id  = "PermitirApiGateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.fn[each.value.fn].function_name
  qualifier     = var.usar_emulador ? null : aws_lambda_alias.vivo[each.value.fn].name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.api.execution_arn}/*/${each.value.metodo}/*"
}

resource "aws_api_gateway_deployment" "d" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  # Redespliega cuando cambian rutas o integraciones.
  triggers = {
    redeploy = sha1(jsonencode([aws_api_gateway_method.m, aws_api_gateway_integration.i]))
  }
  lifecycle { create_before_destroy = true }
  depends_on = [aws_api_gateway_integration.i]
}

resource "aws_api_gateway_stage" "dev" {
  rest_api_id   = aws_api_gateway_rest_api.api.id
  deployment_id = aws_api_gateway_deployment.d.id
  stage_name    = "dev"

  # Entrega 4: trazas X-Ray y registro de acceso con el id de correlación.
  xray_tracing_enabled = true
  access_log_settings {
    destination_arn = aws_cloudwatch_log_group.api_acceso.arn
    format = jsonencode({
      requestId   = "$context.requestId"
      apiKeyId    = "$context.identity.apiKeyId"
      ruta        = "$context.resourcePath"
      metodo      = "$context.httpMethod"
      status      = "$context.status"
      latenciaMs  = "$context.responseLatency"
      integracion = "$context.integrationLatency"
      xrayTraceId = "$context.xrayTraceId"
    })
  }
}

# Entrega 4 (CKV2_AWS_4): métricas detalladas y logs de ejecución por método.
resource "aws_api_gateway_method_settings" "todos" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  stage_name  = aws_api_gateway_stage.dev.stage_name
  method_path = "*/*"
  settings {
    metrics_enabled        = true # Latencia y errores por método en CloudWatch
    logging_level          = "INFO"
    data_trace_enabled     = false                  # Nunca registrar cuerpos: contienen datos personales (Ley 1581)
    throttling_rate_limit  = var.throttle_rate * 20 # Techo global del stage por encima del plan por comercio
    throttling_burst_limit = var.throttle_burst * 20
  }
}

# ---------- Un API key por comercio + plan de uso (rate limiting) ----------
resource "random_password" "api_key" {
  for_each = toset(var.tenants)
  length   = 32
  special  = false
}

resource "aws_api_gateway_api_key" "tenant" {
  for_each = toset(var.tenants)
  name     = "${local.nombre}-${each.key}"
  value    = random_password.api_key[each.key].result
  enabled  = true
}

resource "aws_api_gateway_usage_plan" "comercios" {
  name = "${local.nombre}-plan-comercios"
  api_stages {
    api_id = aws_api_gateway_rest_api.api.id
    stage  = aws_api_gateway_stage.dev.stage_name
  }
  throttle_settings {
    rate_limit  = var.throttle_rate  # Token bucket por API key
    burst_limit = var.throttle_burst # Exceso -> 429 Too Many Requests
  }
  quota_settings {
    limit  = var.cuota_diaria
    period = "DAY"
  }
}

resource "aws_api_gateway_usage_plan_key" "tenant" {
  for_each      = toset(var.tenants)
  key_id        = aws_api_gateway_api_key.tenant[each.key].id
  key_type      = "API_KEY"
  usage_plan_id = aws_api_gateway_usage_plan.comercios.id
}
