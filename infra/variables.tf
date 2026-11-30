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
