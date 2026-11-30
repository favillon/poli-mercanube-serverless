# outputs.tf - Datos que usa el script de pruebas.
output "api_id" {
  value = aws_api_gateway_rest_api.api.id
}

output "api_url" {
  description = "URL base de la API en Floci"
  value       = "${var.endpoint}/restapis/${aws_api_gateway_rest_api.api.id}/${aws_api_gateway_stage.dev.stage_name}/_user_request_"
}

output "api_keys" {
  description = "API key por comercio (usar: terraform output -json api_keys)"
  value       = { for t, k in aws_api_gateway_api_key.tenant : t => k.value }
  sensitive   = true
}

output "cola_eventos_url" {
  value = aws_sqs_queue.eventos.url
}

output "cola_dlq_url" {
  value = aws_sqs_queue.eventos_dlq.url
}

output "bucket_comprobantes" {
  value = aws_s3_bucket.comprobantes.bucket
}

output "tabla_pedidos" {
  value = aws_dynamodb_table.pedidos.name
}
