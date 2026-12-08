package main

import rego.v1

plan(rcs, amb) := {"variables": {"ambiente": {"value": amb}}, "resource_changes": rcs}

rc(tipo, dir, after) := {"type": tipo, "address": dir, "mode": "managed", "change": {"actions": ["create"], "after": after}}

test_cola_sin_dlq_falla if {
	count(deny) == 1 with input as plan([rc("aws_sqs_queue", "aws_sqs_queue.x", {"name": "x", "sqs_managed_sse_enabled": true})], "local")
}

test_cola_con_dlq_pasa if {
	count(deny) == 0 with input as plan([rc("aws_sqs_queue", "aws_sqs_queue.x", {"name": "x", "sqs_managed_sse_enabled": true, "redrive_policy": "{}"})], "local")
}

test_lambda_sin_xray_falla if {
	count(deny) == 1 with input as plan([rc("aws_lambda_function", "aws_lambda_function.f", {"publish": true, "tracing_config": [{"mode": "PassThrough"}], "reserved_concurrent_executions": -1})], "local")
}

test_prod_exige_concurrencia_reservada if {
	f := rc("aws_lambda_function", "aws_lambda_function.fn[\"crear-pedido\"]", {"publish": true, "tracing_config": [{"mode": "Active"}], "reserved_concurrent_executions": -1})
	count(deny) == 0 with input as plan([f], "dev")
	count(deny) == 1 with input as plan([f], "prod")
}

test_etiquetas_obligatorias if {
	count(deny) == 1 with input as plan([rc("aws_sns_topic", "aws_sns_topic.t", {"tags_all": {"Project": "mercanube"}})], "local")
}
