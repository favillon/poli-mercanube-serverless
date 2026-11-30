"""
Pruebas unitarias/integración del flujo con servicios AWS simulados (moto).
No necesitan Docker ni Floci: validan la lógica de las Lambdas.

    pip install boto3 "moto[all]" pytest
    pytest -v tests/
"""
import importlib
import json
import os
import sys
import uuid

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

KEY_T1, KEY_T2 = "keyid-tenant1", "keyid-tenant2"


class Ctx:
    aws_request_id = "req-test"


@pytest.fixture
def entorno(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(TableName="pedidos", BillingMode="PAY_PER_REQUEST",
                         AttributeDefinitions=[{"AttributeName": "tenant_id", "AttributeType": "S"},
                                               {"AttributeName": "pedido_id", "AttributeType": "S"}],
                         KeySchema=[{"AttributeName": "tenant_id", "KeyType": "HASH"},
                                    {"AttributeName": "pedido_id", "KeyType": "RANGE"}])
        ddb.create_table(TableName="idem", BillingMode="PAY_PER_REQUEST",
                         AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
                         KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}])
        sqs = boto3.client("sqs", region_name="us-east-1")
        url = sqs.create_queue(QueueName="eventos")["QueueUrl"]
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="comprobantes")
        sm = boto3.client("secretsmanager", region_name="us-east-1")
        arn = sm.create_secret(Name="cfg", SecretString=json.dumps({
            "tenants_por_api_key": {KEY_T1: "tenant_0001", KEY_T2: "tenant_0002"},
            "firma_hmac": "secreto-de-prueba"}))["ARN"]
        for k, v in {"TABLA_PEDIDOS": "pedidos", "TABLA_IDEMPOTENCIA": "idem",
                     "COLA_EVENTOS_URL": url, "BUCKET_COMPROBANTES": "comprobantes",
                     "SECRET_ID": arn}.items():
            monkeypatch.setenv(k, v)
        for m in ["comun", "crear_pedido", "consultar_pedido", "notificar"]:
            sys.modules.pop(m, None)
        mods = {m: importlib.import_module(m) for m in ["crear_pedido", "consultar_pedido", "notificar"]}
        yield {"sqs": sqs, "url": url, **mods}


def evento_post(cuerpo, clave, key_id=KEY_T1):
    return {"body": json.dumps(cuerpo), "headers": {"Idempotency-Key": clave},
            "requestContext": {"identity": {"apiKeyId": key_id}}}


PEDIDO = {"items": [{"sku": "CAM-001", "cantidad": 2, "precio": 45000}],
          "cliente": {"email": "ana.gomez@correo.com", "consentimiento_notificaciones": True}}


def drenar_cola(e):
    """Simula el event source mapping: recibe mensajes y llama a notificar."""
    msgs = e["sqs"].receive_message(QueueUrl=e["url"], MaxNumberOfMessages=10,
                                    AttributeNames=["All"]).get("Messages", [])
    registros = [{"messageId": m["MessageId"], "body": m["Body"],
                  "attributes": m.get("Attributes", {})} for m in msgs]
    return registros, e["notificar"].handler({"Records": registros}, Ctx())


def test_flujo_completo(entorno):
    r = entorno["crear_pedido"].handler(evento_post(PEDIDO, "clave-0001-aaaa"), Ctx())
    assert r["statusCode"] == 201
    pid = json.loads(r["body"])["pedido_id"]
    assert json.loads(r["body"])["total"] == "90000"
    registros, res = drenar_cola(entorno)
    assert len(registros) == 1 and res["batchItemFailures"] == []
    g = entorno["consultar_pedido"].handler(
        {"pathParameters": {"pedido_id": pid}, "requestContext": {"identity": {"apiKeyId": KEY_T1}}}, Ctx())
    assert json.loads(g["body"])["estado"] == "NOTIFICADO"
    obj = boto3.client("s3").get_object(Bucket="comprobantes", Key=f"tenant_0001/comprobantes/{pid}.json")
    assert "firma_hmac_sha256" in json.loads(obj["Body"].read())


def test_idempotencia_api(entorno):
    r1 = entorno["crear_pedido"].handler(evento_post(PEDIDO, "clave-repetida"), Ctx())
    r2 = entorno["crear_pedido"].handler(evento_post(PEDIDO, "clave-repetida"), Ctx())
    assert r1["statusCode"] == 201 and r2["statusCode"] == 200
    assert json.loads(r1["body"])["pedido_id"] == json.loads(r2["body"])["pedido_id"]
    assert r2["headers"]["Idempotent-Replay"] == "true"
    otro = dict(PEDIDO, items=[{"sku": "X", "cantidad": 1, "precio": 1}])
    r3 = entorno["crear_pedido"].handler(evento_post(otro, "clave-repetida"), Ctx())
    assert r3["statusCode"] == 422
    items = boto3.client("dynamodb").scan(TableName="pedidos")["Items"]
    assert len(items) == 1


def test_consumidor_idempotente(entorno):
    entorno["crear_pedido"].handler(evento_post(PEDIDO, "clave-dup-0001"), Ctx())
    msgs = entorno["sqs"].receive_message(QueueUrl=entorno["url"])["Messages"]
    rec = {"messageId": "m1", "body": msgs[0]["Body"], "attributes": {}}
    # Misma entrega dos veces (at-least-once): la segunda se omite.
    assert entorno["notificar"].handler({"Records": [rec]}, Ctx())["batchItemFailures"] == []
    assert entorno["notificar"].handler({"Records": [dict(rec, messageId="m2")]}, Ctx())["batchItemFailures"] == []


def test_fallo_reporta_item(entorno):
    malo = dict(PEDIDO, simular_fallo="notificacion")
    entorno["crear_pedido"].handler(evento_post(malo, "clave-falla-0001"), Ctx())
    registros, res = drenar_cola(entorno)
    assert res["batchItemFailures"] == [{"itemIdentifier": registros[0]["messageId"]}]


def test_aislamiento_tenants(entorno):
    r = entorno["crear_pedido"].handler(evento_post(PEDIDO, "clave-tenant-01"), Ctx())
    pid = json.loads(r["body"])["pedido_id"]
    g = entorno["consultar_pedido"].handler(
        {"pathParameters": {"pedido_id": pid}, "requestContext": {"identity": {"apiKeyId": KEY_T2}}}, Ctx())
    assert g["statusCode"] == 404


def test_validaciones(entorno):
    sin_clave = evento_post(PEDIDO, "")
    assert entorno["crear_pedido"].handler(sin_clave, Ctx())["statusCode"] == 400
    malo = {"items": [], "cliente": {"email": "x@y.co"}}
    assert entorno["crear_pedido"].handler(evento_post(malo, "clave-valida-1"), Ctx())["statusCode"] == 400
    desconocida = evento_post(PEDIDO, "clave-valida-2", key_id="otra")
    assert entorno["crear_pedido"].handler(desconocida, Ctx())["statusCode"] == 403
