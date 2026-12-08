# variables.tf - Valores que cambian por ambiente (local, dev, prod).
variable "endpoint" {
  type        = string
  default     = "http://localhost:4566"
  description = "Endpoint de Floci. En AWS real no se usa."
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "ambiente" {
  type    = string
  default = "local"
  validation {
    condition     = contains(["local", "dev", "prod"], var.ambiente)
    error_message = "ambiente debe ser local, dev o prod."
  }
}

variable "tenants" {
  type        = list(string)
  default     = ["tenant_0001", "tenant_0002"]
  description = "Comercios de prueba. Cada uno recibe su propio API key."
}

variable "max_recepciones" {
  type        = number
  default     = 3
  description = "Entregas fallidas antes de mover el mensaje a la DLQ."
}

variable "throttle_rate" {
  type        = number
  default     = 5
  description = "Peticiones por segundo sostenidas por API key (rate limiting)."
}

variable "throttle_burst" {
  type        = number
  default     = 10
  description = "Ráfaga máxima por API key."
}

variable "cuota_diaria" {
  type        = number
  default     = 1000
  description = "Peticiones por día por API key."
}

locals {
  nombre = "mercanube-${var.ambiente}"
}

# ---------------------------------------------------------------------------
# Entrega 4: automatización, despliegue canary, escalabilidad y observabilidad
# ---------------------------------------------------------------------------
variable "usar_emulador" {
  type        = bool
  default     = true
  description = "true: Floci (local y CI). false: AWS real con credenciales OIDC del pipeline."
}

variable "artefacto_lambda" {
  type        = string
  default     = "../build/funciones.zip"
  description = "Zip reproducible generado por scripts/build_reproducible.py. El pipeline lo construye UNA vez y promueve el mismo archivo (mismo SHA-256) a todos los ambientes."
}

variable "concurrencia_reservada" {
  type        = map(number)
  default     = { "crear-pedido" = -1, "consultar-pedido" = -1, "notificar" = -1 }
  description = "Concurrencia reservada por función (-1 = sin reserva). En prod crear-pedido reserva capacidad para que otra función no le quite cupo."
}

variable "slo_disponibilidad" {
  type        = number
  default     = 0.999
  description = "SLO de disponibilidad del API de pedidos (RNF-01)."
  validation {
    condition     = var.slo_disponibilidad > 0.9 && var.slo_disponibilidad < 1
    error_message = "El SLO debe estar entre 0.9 y 1 (sin incluir 1)."
  }
}

variable "umbral_p95_ms" {
  type        = number
  default     = 800
  description = "Umbral del p95 de latencia de crear-pedido (RNF-03)."
}

variable "umbral_p99_ms" {
  type        = number
  default     = 1500
  description = "Umbral del p99: protege la cola de la distribución, donde se esconden los cold starts y los reintentos."
}

variable "regiones_replica" {
  type        = list(string)
  default     = []
  description = "Regiones donde DynamoDB replica las tablas (Global Tables). Vacío en local y dev; [\"us-west-2\"] en prod para recuperación regional."
}

variable "correo_alertas" {
  type        = string
  default     = ""
  description = "Correo del equipo de guardia para las alertas (vacío = sin suscripción)."
}
