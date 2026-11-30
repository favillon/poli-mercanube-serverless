# provider.tf - Proveedores y conexión con Floci (emulador local de AWS).
# El MISMO código se despliega en AWS real quitando el bloque "endpoints"
# y las credenciales de prueba (ver envs/ en la entrega 1).
terraform {
  required_version = ">= 1.6"
  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 6.0" }
    archive = { source = "hashicorp/archive", version = "~> 2.4" }
    random  = { source = "hashicorp/random", version = "~> 3.6" }
  }
}

provider "aws" {
  region     = var.region
  access_key = "test" # Floci acepta cualquier valor no vacío
  secret_key = "test"

  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true
  s3_use_path_style           = true

  # Cada servicio usado debe apuntar a Floci.
  endpoints {
    apigateway     = var.endpoint
    cloudwatch     = var.endpoint
    dynamodb       = var.endpoint
    iam            = var.endpoint
    lambda         = var.endpoint
    logs           = var.endpoint
    s3             = var.endpoint
    secretsmanager = var.endpoint
    sqs            = var.endpoint
    sts            = var.endpoint
  }

  default_tags {
    tags = {
      Project     = "mercanube"
      Environment = var.ambiente
      ManagedBy   = "terraform"
      Component   = "serverless-pedidos"
    }
  }
}
