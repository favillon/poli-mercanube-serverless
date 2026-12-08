#!/usr/bin/env bash
# ci_local.sh - Reproduce en un portátil las etapas 1 a 4 del pipeline (ci-cd.yml)
# y guarda la salida de cada una en evidencia/u4/. La etapa 5 (apply en Floci)
# se ejecuta con:  docker compose up -d && cd infra && tofu apply -var-file=../envs/local.tfvars
set -uo pipefail
cd "$(dirname "$0")/.."
EV=evidencia/u4; mkdir -p "$EV"
TF=${TF_BIN:-tofu}
export SOURCE_DATE_EPOCH=315532800
fallas=0

etapa() {   # etapa <archivo> <descripción> <comando...>
  local archivo=$1 desc=$2; shift 2
  {
    echo "# $desc"
    echo "# comando: $*"
    echo "# fecha:   $(date +%Y-%m-%dT%H:%M:%S%z)"
    echo
  } > "$EV/$archivo"
  if "$@" >> "$EV/$archivo" 2>&1; then
    echo "  OK    $desc"
  else
    echo "  FALLA $desc (ver $EV/$archivo)"; fallas=$((fallas+1))
  fi
}

esperar_falla() {  # el comando DEBE fallar (demostración de que la política bloquea)
  ! "$@"
}

echo "== 1. Build reproducible"
etapa 01_build_reproducible.log "Build reproducible (dos builds, mismo SHA-256)" python3 scripts/build_reproducible.py --verificar
etapa 01b_sbom.log "SBOM CycloneDX" cyclonedx-py requirements requirements.txt -o build/sbom.cdx.json

echo "== 2. Pruebas"
etapa 02_pruebas.log "pytest + cobertura (umbral 80 %)" python3 -m pytest tests/ -v -p no:warnings --cov=src --cov=scripts/canary.py --cov-report=term --cov-fail-under=80

echo "== 3. Seguridad"
etapa 03_gitleaks.log "Gitleaks (historial completo)" gitleaks detect --source . --redact --verbose --no-color
etapa 04_pip_audit.log "pip-audit (ejecución + desarrollo)" pip-audit -r requirements.txt -r requirements-dev.txt --strict --progress-spinner off
# Checkov se instala aislado: pipx install checkov==3.4.14
etapa 06b_checkov.log "Checkov con excepciones justificadas" checkov -d infra --config-file .checkov.yaml
etapa 07b_politicas_verify.log "Pruebas de las políticas OPA" bash -c "conftest verify --no-color -p policies/iam && conftest verify --no-color -p policies/terraform"
etapa 07c_politicas_iam.log "Mínimo privilegio sobre el HCL (OPA)" conftest test --no-color --parser hcl2 -p policies/iam --namespace iam infra/seguridad.tf
etapa 07d_politica_bloquea_inseguro.log "La política BLOQUEA el ejemplo inseguro (se espera FAIL)" esperar_falla conftest test --no-color --parser hcl2 -p policies/iam --namespace iam policies/ejemplos/inseguro.tf
etapa 08_kubernetes.log "Manifiestos GitOps: esquema + políticas" bash -c "kubeconform -strict -summary -kubernetes-version 1.31.0 -schema-location default -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' gitops/ && conftest test --no-color -p policies/kubernetes gitops/"
etapa 08b_actionlint.log "Lint del pipeline (actionlint)" actionlint -color=false .github/workflows/ci-cd.yml

echo "== 4. IaC"
etapa 05_iac_validacion.log "fmt + init + validate + tflint" bash -c "cd infra && $TF fmt -check -recursive && $TF init -input=false -backend=false -no-color >/dev/null && $TF validate -no-color && tflint --config ../.tflint.hcl --format compact && echo 'tflint: sin hallazgos'"
# El plan de verificación usa un estado VACÍO: no debe depender de lo que se haya
# desplegado antes en esta máquina (p. ej. un terraform.tfstate de la entrega 2).
VACIO=$(mktemp -d)/vacio.tfstate
for amb in local prod; do
  etapa 09_plan_$amb.log "Plan $amb + políticas OPA sobre el plan" bash -c "cd infra && $TF plan -input=false -no-color -refresh=false -lock=false -state=$VACIO -var-file=../envs/$amb.tfvars -var usar_emulador=true -out=/tmp/plan-$amb.bin | grep -E '^Plan:|will be created' | sed 's/^ *//' && $TF show -json /tmp/plan-$amb.bin > /tmp/plan-$amb.json && conftest test --no-color -p ../policies/terraform /tmp/plan-$amb.json"
done

echo
if [ "$fallas" -eq 0 ]; then echo "PIPELINE LOCAL EN VERDE"; else echo "PIPELINE LOCAL CON $fallas FALLA(S)"; fi
exit "$fallas"
