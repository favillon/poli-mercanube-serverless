# minimo_privilegio.rego - Mínimo privilegio validado sobre el código HCL (entrega 4).
# Se evalúa con:  conftest test --parser hcl2 -p policies/iam infra/seguridad.tf
# Lee los bloques data "aws_iam_policy_document" ANTES del plan, cuando los ARN
# aún no existen, para detener el cambio en el PR y no en producción.
package iam

import rego.v1

# Únicas acciones que pueden usar resources = ["*"]: AWS no permite acotarlas.
comodin_permitido := {"xray:PutTraceSegments", "xray:PutTelemetryRecords"}

# Acciones que NINGUNA función de pedidos necesita (escalada de privilegios o borrado masivo).
prohibidas := {"iam:PassRole", "iam:CreateRole", "iam:AttachRolePolicy", "dynamodb:DeleteTable",
	"dynamodb:Scan", "s3:DeleteBucket", "s3:PutBucketPolicy", "kms:Decrypt", "sts:AssumeRole"}

# El parser HCL entrega una lista si hay varios statement y un objeto si hay uno solo.
statements(doc) := doc.statement if is_array(doc.statement)

statements(doc) := [doc.statement] if is_object(doc.statement)

# Según la versión de Conftest, cada bloque data llega como objeto (<= 0.56) o
# dentro de una lista (>= 0.60). Se aceptan ambos para que la política nunca
# deje de revisar en silencio al actualizar la herramienta.
bloques(raw) := raw if is_array(raw)

bloques(raw) := [raw] if is_object(raw)

documentos contains [nombre, st] if {
	some nombre, raw in input.data.aws_iam_policy_document
	some doc in bloques(raw)
	some st in statements(doc)
	not es_confianza(st)
}

# Las políticas de confianza (quién asume el rol) se revisan aparte.
es_confianza(st) if st.principals

deny contains msg if {
	some [nombre, st] in documentos
	some a in st.actions
	contains(a, "*")
	msg := sprintf("[%s] acción con comodín '%s': liste acciones exactas", [nombre, a])
}

deny contains msg if {
	some [nombre, st] in documentos
	"*" in st.resources
	some a in st.actions
	not a in comodin_permitido
	msg := sprintf("[%s] '%s' sobre resources=[\"*\"]: acote el recurso por ARN", [nombre, a])
}

deny contains msg if {
	some [nombre, st] in documentos
	some a in st.actions
	a in prohibidas
	msg := sprintf("[%s] acción prohibida para funciones de negocio: %s", [nombre, a])
}

deny contains msg if {
	some [nombre, st] in documentos
	st.effect == "Allow"
	not st.sid
	msg := sprintf("[%s] cada statement Allow debe tener 'sid' para auditarlo", [nombre])
}

warn contains msg if {
	some [nombre, st] in documentos
	not st.sid
	msg := sprintf("[%s] statement sin 'sid' (recomendado para auditoría)", [nombre])
}
