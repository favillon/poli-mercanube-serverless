package iam

import rego.v1

doc(st) := {"data": {"aws_iam_policy_document": {"x": {"statement": [st]}}}}

test_acepta_politica_acotada if {
	count(deny) == 0 with input as doc({"sid": "Leer", "actions": ["dynamodb:GetItem"], "resources": ["${aws_dynamodb_table.pedidos.arn}"]})
}

test_rechaza_accion_comodin if {
	count(deny) == 1 with input as doc({"sid": "Todo", "actions": ["dynamodb:*"], "resources": ["${aws_dynamodb_table.pedidos.arn}"]})
}

test_rechaza_recurso_comodin if {
	count(deny) == 1 with input as doc({"sid": "S3", "actions": ["s3:PutObject"], "resources": ["*"]})
}

test_permite_xray_con_comodin if {
	count(deny) == 0 with input as doc({"sid": "XRay", "actions": ["xray:PutTraceSegments"], "resources": ["*"]})
}

test_rechaza_accion_prohibida if {
	count(deny) == 1 with input as doc({"sid": "Mal", "actions": ["iam:PassRole"], "resources": ["${aws_iam_role.x.arn}"]})
}

test_ignora_politica_de_confianza if {
	count(deny) == 0 with input as doc({"actions": ["sts:AssumeRole"], "principals": [{"type": "Service"}]})
}

test_revisa_documento_con_un_solo_statement if {
	count(deny) == 1 with input as {"data": {"aws_iam_policy_document": {"x": {"statement": {"sid": "Uno", "actions": ["sqs:*"], "resources": ["${aws_sqs_queue.eventos.arn}"]}}}}}
}

# Formato de Conftest >= 0.60: cada bloque viene dentro de una lista.
test_revisa_formato_con_bloques_en_lista if {
	count(deny) == 2 with input as {"data": {"aws_iam_policy_document": {"x": [{"statement": [{"sid": "A", "actions": ["s3:*"], "resources": ["*"]}]}]}}}
}
