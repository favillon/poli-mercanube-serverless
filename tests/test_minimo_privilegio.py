"""
Prueba de mínimo privilegio (entrega 4).

Compara los permisos DECLARADOS en infra/seguridad.tf con una matriz de permisos
APROBADA. Si alguien agrega una acción a un rol (aunque sea inofensiva), la prueba
falla y el PR necesita actualizar también esta matriz, lo que obliga a que la
ampliación de permisos pase por revisión explícita del equipo de plataforma
(CODEOWNERS sobre tests/ y policies/).

    pytest -v tests/test_minimo_privilegio.py
"""
import pathlib

import hcl2  # lo provee bc-python-hcl2 (dependencia de checkov)
import pytest

TF = pathlib.Path(__file__).resolve().parent.parent / "infra" / "seguridad.tf"

LOGS = {"logs:CreateLogStream", "logs:PutLogEvents", "xray:PutTraceSegments", "xray:PutTelemetryRecords"}

MATRIZ_APROBADA = {
    "crear_pedido": LOGS | {"dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:UpdateItem",
                            "sqs:SendMessage", "secretsmanager:GetSecretValue"},
    "consultar_pedido": LOGS | {"dynamodb:GetItem", "secretsmanager:GetSecretValue"},
    "notificar": LOGS | {"sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes",
                         "sqs:ChangeMessageVisibility", "dynamodb:GetItem", "dynamodb:UpdateItem",
                         "dynamodb:PutItem", "dynamodb:DeleteItem", "s3:PutObject",
                         "secretsmanager:GetSecretValue"},
}

# Lo que cada función NO debe poder hacer aunque alguien lo agregue "por si acaso".
NUNCA = {
    "crear_pedido": {"s3:PutObject", "sqs:ReceiveMessage", "dynamodb:DeleteItem"},
    "consultar_pedido": {"dynamodb:PutItem", "dynamodb:UpdateItem", "sqs:SendMessage", "s3:PutObject"},
    "notificar": {"sqs:SendMessage", "s3:GetObject"},
}


def _limpiar(v):
    """python-hcl2 >= 7 conserva las comillas de HCL ("\"valor\""); se normalizan."""
    if isinstance(v, str):
        return v[1:-1] if len(v) >= 2 and v[0] == v[-1] == '"' else v
    if isinstance(v, list):
        return [_limpiar(x) for x in v]
    if isinstance(v, dict):
        return {_limpiar(k): _limpiar(x) for k, x in v.items()}
    return v


def _attr(v):
    """bc-python-hcl2 envuelve cada atributo en una lista de un elemento."""
    return v[0] if isinstance(v, list) and len(v) == 1 and isinstance(v[0], (list, str)) else v


def _statements(doc):
    st = doc.get("statement", [])
    st = st if isinstance(st, list) else [st]
    return [{k: _attr(v) for k, v in s.items()} for s in st]


@pytest.fixture(scope="module")
def documentos():
    with TF.open() as f:
        datos = _limpiar(hcl2.load(f))
    docs = {}
    for bloque in datos.get("data", []):
        for nombre, doc in bloque.get("aws_iam_policy_document", {}).items():
            docs[nombre] = doc
    return docs


def acciones(documentos, nombre):
    total = set()
    for st in _statements(documentos[nombre]):
        total |= set(st.get("actions", []))
    # source_policy_documents hereda el documento "logs" (escritura en su log group + X-Ray)
    return total | (LOGS if documentos[nombre].get("source_policy_documents") else set())


@pytest.mark.parametrize("funcion", sorted(MATRIZ_APROBADA))
def test_permisos_coinciden_con_matriz_aprobada(documentos, funcion):
    assert acciones(documentos, funcion) == MATRIZ_APROBADA[funcion]


@pytest.mark.parametrize("funcion", sorted(NUNCA))
def test_acciones_prohibidas_por_funcion(documentos, funcion):
    assert not acciones(documentos, funcion) & NUNCA[funcion]


def test_s3_acotado_al_prefijo_de_comprobantes(documentos):
    st = [s for s in _statements(documentos["notificar"]) if s.get("sid") == "EscribirComprobantes"][0]
    assert all(r.endswith("/*/comprobantes/*}") or r.endswith("/*/comprobantes/*") for r in st["resources"])


def test_solo_xray_usa_comodin(documentos):
    for nombre, doc in documentos.items():
        for st in _statements(doc):
            if "*" in st.get("resources", []):
                assert set(st["actions"]) <= {"xray:PutTraceSegments", "xray:PutTelemetryRecords"}, nombre
