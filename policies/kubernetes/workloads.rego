# workloads.rego - Reglas para los manifiestos de gitops/ (entrega 4).
# conftest test -p policies/kubernetes gitops/
package main

import rego.v1

es_carga if input.kind in {"Deployment", "Rollout", "StatefulSet"}

contenedores contains c if {
	es_carga
	some c in input.spec.template.spec.containers
}

deny contains msg if {
	some c in contenedores
	not contains(c.image, "@sha256:")
	msg := sprintf("%s/%s: la imagen debe fijarse por digest (build reproducible)", [input.metadata.name, c.name])
}

deny contains msg if {
	some c in contenedores
	not c.resources.limits.memory
	msg := sprintf("%s/%s: defina límites de memoria", [input.metadata.name, c.name])
}

deny contains msg if {
	some c in contenedores
	not c.readinessProbe
	msg := sprintf("%s/%s: sin readinessProbe el ALB enviaría tráfico a pods no listos", [input.metadata.name, c.name])
}

deny contains msg if {
	es_carga
	not input.spec.template.spec.securityContext.runAsNonRoot
	msg := sprintf("%s: los pods deben correr como no-root", [input.metadata.name])
}

deny contains msg if {
	some c in contenedores
	c.securityContext.allowPrivilegeEscalation != false
	msg := sprintf("%s/%s: allowPrivilegeEscalation debe ser false", [input.metadata.name, c.name])
}

deny contains msg if {
	es_carga
	not input.spec.template.spec.topologySpreadConstraints
	msg := sprintf("%s: reparta las réplicas entre zonas (topologySpreadConstraints)", [input.metadata.name])
}

deny contains msg if {
	input.kind == "Rollout"
	not input.spec.strategy.canary.analysis
	msg := sprintf("%s: un canary sin análisis automático no puede revertir solo", [input.metadata.name])
}
