# MercaNube – Flujo serverless de pedidos (Entrega 2)

Flujo orientado a eventos montado **localmente** sobre **Floci**, el emulador gratuito
y de código abierto de AWS (reemplazo de LocalStack, que desde marzo de 2026 exige
token). Toda la infraestructura se crea con **Terraform**, igual que en la entrega 1.

```
Cliente ──x-api-key──► API Gateway (REST, plan de uso: 5 rps / ráfaga 10)
                          │ POST /pedidos            │ GET /pedidos/{id}
                          ▼                          ▼
                 λ crear-pedido               λ consultar-pedido
      (idempotencia + transacción)                   │
            │              │                         │
            ▼              ▼                         ▼
      DynamoDB        SQS eventos-pedidos ──3 fallos──► SQS DLQ ──► alarma
   (pedidos, idem)          │ (event source mapping)
            ▲               ▼
            └──────── λ notificar ──► S3 comprobantes (firmados con HMAC)
                     Secrets Manager (mapa API key→comercio, llave HMAC)
```

## Estructura

```
mercanube-serverless/
├── compose.yaml          # Floci en Docker
├── infra/                # Terraform: API, Lambdas, SQS+DLQ, DynamoDB, S3, IAM, secretos, alarmas
├── src/                  # Código de las Lambdas (Python 3.12) comentado
├── tests/test_flujo.py   # Pruebas unitarias (moto) – no requieren Docker
└── scripts/pruebas_e2e.py# Pruebas de punta a punta contra Floci → evidencia/
```

---

## Paso a paso para montarlo localmente

### Paso 0. Requisitos (una sola vez)

| Herramienta | Versión | Verificar con |
|---|---|---|
| Docker Desktop (Windows/Mac) o Docker Engine (Linux) | 24+ | `docker version` |
| Terraform | 1.6+ | `terraform -version` |
| Python | 3.10+ | `python --version` |
| AWS CLI v2 (opcional, para inspeccionar) | 2.x | `aws --version` |

Instalación rápida de Terraform: Windows `winget install Hashicorp.Terraform`,
Mac `brew install terraform`, Linux: https://developer.hashicorp.com/terraform/install

Dependencias Python del script de pruebas:

```bash
pip install boto3 "moto[all]" pytest
```

### Paso 1. Descomprimir y entrar a la carpeta

```bash
cd mercanube-serverless
```

### Paso 2. (Recomendado) Precargar la imagen de Lambda

Floci ejecuta cada Lambda en un contenedor con la imagen oficial de AWS. Si la
descarga ocurre en la primera invocación puede superar el tiempo de arranque.

```bash
docker pull public.ecr.aws/lambda/python:3.12
```

### Paso 3. Levantar Floci

```bash
docker compose up -d
docker compose logs -f floci        # Ctrl+C cuando diga que está listo
curl http://localhost:4566/_floci/health
```

Consola web para ver los recursos: http://localhost:4566/_floci/ui

> Windows: si `curl` no responde en PowerShell use `curl.exe` o abra la URL en el navegador.

### Paso 4. Variables de entorno de AWS (apuntan a Floci)

Linux / Mac:
```bash
export AWS_ENDPOINT_URL=http://localhost:4566 AWS_DEFAULT_REGION=us-east-1
export AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test
```
Windows PowerShell:
```powershell
$env:AWS_ENDPOINT_URL="http://localhost:4566"; $env:AWS_DEFAULT_REGION="us-east-1"
$env:AWS_ACCESS_KEY_ID="test"; $env:AWS_SECRET_ACCESS_KEY="test"
```

### Paso 5. Pruebas unitarias (opcional, no usan Floci)

```bash
pytest -v tests/
```
Debe mostrar `6 passed`. **Captura 1** para el documento.

### Paso 6. Desplegar la infraestructura con Terraform

```bash
cd infra
terraform init
terraform validate
terraform plan -out tfplan         # Captura 2: resumen "Plan: N to add"
terraform apply tfplan             # Captura 3: "Apply complete!" y outputs
terraform output api_url
cd ..
```

Verificación de idempotencia de la IaC (igual que en la entrega 1):
```bash
terraform -chdir=infra plan -detailed-exitcode   # código 0 = sin cambios pendientes
```

### Paso 7. Ejecutar las pruebas de punta a punta (evidencia funcional)

```bash
python scripts/pruebas_e2e.py
```

Tarda unos 2 minutos (el caso 10 espera los 3 reintentos antes de la DLQ).
Al final imprime `10/10 casos cumplen` y guarda todo en `evidencia/resultado_e2e.txt`.
**Captura 4**: la salida completa (o adjunte el archivo).

| # | Caso | Esperado |
|---|---|---|
| 1 | Sin API key | 403 |
| 2 | Crear pedido | 201 + `pedido_id` |
| 3 | Consumo asíncrono | estado `NOTIFICADO` |
| 4 | Comprobante en S3 | `tenant_0001/comprobantes/<id>.json` |
| 5 | Reintento misma Idempotency-Key | 200, mismo `pedido_id`, `Idempotent-Replay: true` |
| 6 | Misma clave, otro cuerpo | 422 |
| 7 | Otro comercio lee el pedido | 404 |
| 8 | Cuerpo inválido | 400 |
| 9 | 40 peticiones concurrentes | algunas 429 |
| 10 | Fallo en el consumidor | mensaje en la DLQ |

### Paso 8. Ver logs estructurados y la DLQ (más capturas)

```bash
aws logs tail /aws/lambda/mercanube-local-crear-pedido --since 15m
aws logs tail /aws/lambda/mercanube-local-notificar --since 15m      # Captura 5
aws sqs get-queue-attributes --queue-url $(terraform -chdir=infra output -raw cola_dlq_url) \
    --attribute-names ApproximateNumberOfMessages                    # Captura 6
aws dynamodb scan --table-name mercanube-local-pedidos --max-items 3
aws s3 ls s3://mercanube-local-comprobantes --recursive
```
Si `aws logs tail` no muestra nada, los mismos logs JSON están en
`docker logs floci` y en la consola http://localhost:4566/_floci/ui (**Captura 7**).

### Paso 9. Probar a mano con curl (opcional)

```bash
URL=$(terraform -chdir=infra output -raw api_url)
KEY=$(terraform -chdir=infra output -json api_keys | python -c "import sys,json;print(json.load(sys.stdin)['tenant_0001'])")
curl -i -X POST "$URL/pedidos" -H "x-api-key: $KEY" -H "Idempotency-Key: demo-manual-001" \
     -H "Content-Type: application/json" \
     -d '{"items":[{"sku":"CAM-001","cantidad":1,"precio":45000}],"cliente":{"email":"ana@correo.com","consentimiento_notificaciones":true}}'
```

### Paso 10. Reprocesar la DLQ (después de corregir la causa)

```bash
aws sqs start-message-move-task \
  --source-arn $(aws sqs get-queue-attributes --queue-url $(terraform -chdir=infra output -raw cola_dlq_url) \
     --attribute-names QueueArn --query Attributes.QueueArn --output text)
```

### Paso 11. Apagar y limpiar

```bash
terraform -chdir=infra destroy -auto-approve
docker compose down
```

---

## Problemas frecuentes

| Síntoma | Causa / solución |
|---|---|
| `terraform apply` falla con *connection refused* | Floci no está arriba: `docker compose ps` |
| La Lambda responde 502 o *timeout* la primera vez | Imagen no precargada: paso 2 y reintentar |
| `Lambda requires Docker` en logs de Floci | Falta montar `/var/run/docker.sock` (ya está en `compose.yaml`; en Windows active *Expose daemon* en Docker Desktop si fuera necesario) |
| Caso 9 sin 429 | Su máquina es lenta y no alcanza 5 rps; baje `throttle_rate` en `infra/variables.tf` a 1 y repita `apply` |
| Caso 10 no llega a la DLQ | Espere 2-3 min más (visibilidad 30 s × 3 intentos) |
| Puerto 4566 ocupado | Pare LocalStack u otro emulador: `docker ps` |

## Pasar a AWS real

Quite el bloque `endpoints` y las credenciales de prueba de `infra/provider.tf`,
configure un backend S3 remoto (como en `envs/prod/backend.tf` de la entrega 1) y
ejecute el mismo `terraform plan/apply` desde el pipeline con OIDC.

---

## Entrega 4: automatización, despliegue continuo, escalabilidad y resiliencia

| Pieza | Dónde |
|---|---|
| Pipeline CI/CD (7 etapas, OIDC, aprobación para prod) | `.github/workflows/ci-cd.yml` |
| Pipeline local que genera las evidencias (etapas 1-4) | `scripts/ci_local.sh` → `evidencia/u4/` |
| Build reproducible + SBOM | `scripts/build_reproducible.py`, `build/sbom.cdx.json` |
| Canary de Lambda (alias `vivo`, 10/25/50/100 %, rollback automático) | `scripts/canary.py`, `scripts/canary_ensayo.py`, `infra/lambdas.tf` |
| Canary en EKS (Argo Rollouts + AnalysisTemplate, KEDA, PDB) | `gitops/apps/catalogo/` |
| SLO, burn rate multiventana, p95/p99, tablero | `infra/observabilidad.tf` |
| Políticas como código (OPA/Conftest) | `policies/iam`, `policies/terraform`, `policies/kubernetes` |
| Excepciones de seguridad justificadas | `.checkov.yaml` |
| Prueba de mínimo privilegio | `tests/test_minimo_privilegio.py` |
| Prueba de carga con percentiles | `scripts/prueba_carga.py` |
| Valores por ambiente (sin secretos) | `envs/` |
| Diagramas y capturas | `docs/diagramas/`, `docs/figuras/` |

```bash
pip install -r requirements-dev.txt
./scripts/ci_local.sh            # requiere tofu, tflint, conftest, gitleaks, kubeconform, actionlint
python scripts/prueba_carga.py   # p50/p95/p99 en fase base y pico 3x
```
