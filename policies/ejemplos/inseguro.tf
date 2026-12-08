# inseguro.tf - Ejemplo DELIBERADAMENTE incorrecto. No se despliega: sirve para
# demostrar en el pipeline que las políticas detienen estos errores comunes.
data "aws_iam_policy_document" "atajo_peligroso" {
  statement {
    sid       = "TodoDynamo"
    actions   = ["dynamodb:*"] # comodín de acción
    resources = ["*"]          # comodín de recurso
  }
  statement {
    sid       = "Escalada"
    actions   = ["iam:PassRole"] # permite escalar privilegios
    resources = ["*"]
  }
}
