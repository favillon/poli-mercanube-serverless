# .tflint.hcl - Buenas prácticas de Terraform (entrega 4).
config {
  call_module_type = "local"
}

plugin "terraform" {
  enabled = true
  preset  = "recommended"
}

# En el pipeline de GitHub se agrega el ruleset de AWS (tipos de instancia,
# runtimes obsoletos, etc.). Requiere descargar el plugin con `tflint --init`.
# plugin "aws" {
#   enabled = true
#   version = "0.38.0"
#   source  = "github.com/terraform-linters/tflint-ruleset-aws"
# }
