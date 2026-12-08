# provider.tf - Proveedores y conexión con Floci (local/CI) o con AWS real (dev/prod).
#
# Entrega 4: el MISMO código se aplica en los dos destinos. Con usar_emulador = true
# (valor por defecto) todos los servicios apuntan a Floci y se usan credenciales de
# prueba; con usar_emulador = false el pipeline entra a AWS con un rol temporal
# obtenido por OIDC (sin llaves fijas) y el bloque endpoints desaparece.
terraform {
  required_version = ">= 1.6"
  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 6.0" }
    random = { source = "hashicorp/random", version = "~> 3.6" }
  }

  # En AWS real el estado vive en S3 con bloqueo nativo y cifrado (entrega 1).
  # El pipeline lo activa con:  terraform init -backend-config=envs/<ambiente>.s3.tfbackend
  # En local y en CI con Floci se usa el backend local por defecto.
}

provider "aws" {
  region = var.region

  # Credenciales de prueba solo contra el emulador; en AWS vienen del rol OIDC.
  access_key = var.usar_emulador ? "test" : null
  secret_key = var.usar_emulador ? "test" : null

  skip_credentials_validation = var.usar_emulador
  skip_metadata_api_check     = var.usar_emulador
  skip_requesting_account_id  = var.usar_emulador
  s3_use_path_style           = var.usar_emulador

  # Cada servicio usado apunta a Floci solo cuando se usa el emulador.
  dynamic "endpoints" {
    for_each = var.usar_emulador ? [var.endpoint] : []
    content {
      apigateway     = endpoints.value
      cloudwatch     = endpoints.value
      dynamodb       = endpoints.value
      iam            = endpoints.value
      lambda         = endpoints.value
      logs           = endpoints.value
      s3             = endpoints.value
      secretsmanager = endpoints.value
      sns            = endpoints.value
      sqs            = endpoints.value
      sts            = endpoints.value
    }
  }

  default_tags {
    tags = {
      Project     = "mercanube"
      Environment = var.ambiente
      ManagedBy   = "terraform"
      Component   = "serverless-pedidos"
      Owner       = "equipo-plataforma"
    }
  }
}
