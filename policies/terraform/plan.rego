# plan.rego - Reglas sobre el plan de Terraform/OpenTofu (JSON), por ambiente.
# Se evalúa con:  tofu show -json tfplan > plan.json && conftest test -p policies/terraform plan.json
# A diferencia de la regla IAM, aquí se ven los valores ya resueltos de cada ambiente.
package main

import rego.v1

cambios contains rc if {
	some rc in input.resource_changes
	rc.mode == "managed"
	not "delete" in rc.change.actions
}

recursos(tipo) := [rc | some rc in cambios; rc.type == tipo]

ambiente := v if {
	v := input.variables.ambiente.value
} else := "local"

# --- Cifrado y exposición ---
deny contains msg if {
	some rc in recursos("aws_sqs_queue")
	not rc.change.after.sqs_managed_sse_enabled
	not rc.change.after.kms_master_key_id
	msg := sprintf("%s: la cola debe cifrarse en reposo", [rc.address])
}

deny contains msg if {
	some rc in recursos("aws_dynamodb_table")
	not rc.change.after.server_side_encryption[0].enabled
	msg := sprintf("%s: la tabla debe cifrarse en reposo", [rc.address])
}

deny contains msg if {
	some rc in recursos("aws_s3_bucket_public_access_block")
	some campo in ["block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets"]
	rc.change.after[campo] != true
	msg := sprintf("%s: %s debe ser true", [rc.address, campo])
}

# --- Resiliencia ---
deny contains msg if {
	some rc in recursos("aws_sqs_queue")
	not endswith(rc.change.after.name, "-dlq")
	not rc.change.after.redrive_policy
	not rc.change.after_unknown.redrive_policy # se resuelve con el ARN de la DLQ al aplicar
	msg := sprintf("%s: toda cola de trabajo necesita DLQ (redrive_policy)", [rc.address])
}

deny contains msg if {
	some rc in recursos("aws_dynamodb_table")
	rc.address == "aws_dynamodb_table.pedidos"
	not rc.change.after.point_in_time_recovery[0].enabled
	msg := sprintf("%s: la tabla de pedidos exige PITR (RPO <= 5 min)", [rc.address])
}

# --- Observabilidad ---
deny contains msg if {
	some rc in recursos("aws_lambda_function")
	rc.change.after.tracing_config[0].mode != "Active"
	msg := sprintf("%s: X-Ray debe estar activo para la trazabilidad", [rc.address])
}

deny contains msg if {
	some rc in recursos("aws_cloudwatch_log_group")
	not rc.change.after.retention_in_days
	msg := sprintf("%s: los logs deben tener retención (costo y Ley 1581)", [rc.address])
}

# --- Despliegue: el tráfico entra por el alias, nunca por $LATEST ---
deny contains msg if {
	some rc in recursos("aws_lambda_function")
	rc.change.after.publish != true
	msg := sprintf("%s: publish=true es obligatorio para poder hacer canary y rollback", [rc.address])
}

# --- Gobierno: etiquetas obligatorias (default_tags del proveedor) ---
etiquetas_obligatorias := {"Project", "Environment", "ManagedBy", "Owner"}

deny contains msg if {
	some rc in cambios
	rc.change.after.tags_all
	faltan := etiquetas_obligatorias - {k | some k, _ in rc.change.after.tags_all}
	count(faltan) > 0
	msg := sprintf("%s: faltan etiquetas %v", [rc.address, faltan])
}

# --- Reglas solo de producción ---
deny contains msg if {
	ambiente == "prod"
	some rc in recursos("aws_lambda_function")
	contains(rc.address, "crear-pedido")
	rc.change.after.reserved_concurrent_executions < 1
	msg := sprintf("%s: en prod la ruta crítica necesita concurrencia reservada", [rc.address])
}

deny contains msg if {
	ambiente == "prod"
	some rc in recursos("aws_dynamodb_table")
	rc.address == "aws_dynamodb_table.pedidos"
	count(object.get(rc.change.after, "replica", [])) == 0
	msg := sprintf("%s: en prod los pedidos se replican en otra región", [rc.address])
}

deny contains msg if {
	ambiente == "prod"
	some rc in recursos("aws_dynamodb_table")
	rc.change.after.deletion_protection_enabled != true
	msg := sprintf("%s: en prod la protección contra borrado es obligatoria", [rc.address])
}
