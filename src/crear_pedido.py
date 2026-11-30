"""
crear_pedido.py - Lambda detrás de  POST /pedidos  (API Gateway REST, proxy).

Flujo:
  1. Identifica el comercio (tenant) a partir del API key que validó API Gateway.
     El tenant NUNCA se toma de un campo enviado por el cliente (RNF-09).
  2. Exige la cabecera Idempotency-Key y valida el cuerpo.
  3. En UNA transacción DynamoDB guarda el registro de idempotencia y el pedido.
     Si la clave ya existía, devuelve la respuesta original (no duplica pedidos).
  4. Publica el evento PedidoCreado en SQS para el procesamiento asíncrono.
"""
import hashlib
import json
import os
import time
import uuid
from decimal import Decimal

from botocore.exceptions import ClientError

import comun
from comun import log, metrica, respuesta

TABLA_PEDIDOS = os.environ["TABLA_PEDIDOS"]
TABLA_IDEMPOTENCIA = os.environ["TABLA_IDEMPOTENCIA"]
COLA_EVENTOS_URL = os.environ["COLA_EVENTOS_URL"]
TTL_IDEMPOTENCIA_SEG = 24 * 3600          # las claves se recuerdan 24 horas

tabla_idem = comun.dynamodb.Table(TABLA_IDEMPOTENCIA)
cliente_ddb = comun.dynamodb.meta.client   # acepta tipos Python (serializa solo)

ARRANQUE_EN_FRIO = True                     # True solo en la primera invocación


class ErrorValidacion(Exception):
    pass


def validar(cuerpo):
    """Valida el pedido y devuelve (items, total). Reglas mínimas de negocio."""
    items = cuerpo.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 50:
        raise ErrorValidacion("items debe ser una lista de 1 a 50 productos")
    total = Decimal("0")
    limpios = []
    for it in items:
        try:
            sku = str(it["sku"])[:40]
            cantidad = int(it["cantidad"])
            precio = Decimal(str(it["precio"]))
        except (KeyError, TypeError, ValueError, ArithmeticError):
            raise ErrorValidacion("cada item requiere sku, cantidad y precio")
        if cantidad <= 0 or precio < 0:
            raise ErrorValidacion("cantidad debe ser > 0 y precio >= 0")
        limpios.append({"sku": sku, "cantidad": cantidad, "precio": precio})
        total += precio * cantidad
    cliente = cuerpo.get("cliente") or {}
    if "@" not in str(cliente.get("email", "")):
        raise ErrorValidacion("cliente.email es obligatorio")
    return limpios, total, cliente


def publicar_evento(evento):
    comun.sqs.send_message(
        QueueUrl=COLA_EVENTOS_URL,
        MessageBody=json.dumps(evento, default=str),
        MessageAttributes={
            "tipo": {"DataType": "String", "StringValue": evento["tipo"]},
            "tenant_id": {"DataType": "String", "StringValue": evento["tenant_id"]},
        },
    )


def handler(event, context):
    global ARRANQUE_EN_FRIO
    inicio = time.time()
    request_id = getattr(context, "aws_request_id", str(uuid.uuid4()))
    if ARRANQUE_EN_FRIO:
        metrica("ArranqueEnFrio", 1, Funcion="crear-pedido")
        ARRANQUE_EN_FRIO = False

    # 1. Tenant derivado del API key (API Gateway ya rechazó llaves inválidas).
    identidad = (event.get("requestContext") or {}).get("identity") or {}
    api_key_id = identidad.get("apiKeyId")
    tenant_id = comun.obtener_config()["tenants_por_api_key"].get(api_key_id or "")
    if not tenant_id:
        log("WARN", "API key sin comercio asociado", request_id=request_id)
        return respuesta(403, {"error": "comercio no autorizado"})

    # 2. Idempotency-Key obligatoria (las cabeceras llegan con mayúsculas variables).
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    clave = headers.get("idempotency-key", "").strip()
    if not 8 <= len(clave) <= 64:
        return respuesta(400, {"error": "cabecera Idempotency-Key requerida (8-64 caracteres)"})

    try:
        cuerpo = json.loads(event.get("body") or "{}", parse_float=Decimal)
        items, total, cliente = validar(cuerpo)
    except (ValueError, ErrorValidacion) as e:
        log("INFO", "pedido rechazado por validación", tenant_id=tenant_id,
            idempotency_key=clave, detalle=str(e))
        return respuesta(400, {"error": str(e)})

    # La huella del cuerpo permite detectar que una misma clave se reutilice
    # con un pedido distinto (error del cliente -> 422).
    huella = hashlib.sha256((event.get("body") or "").encode()).hexdigest()
    pk_idem = f"{tenant_id}#{clave}"
    pedido_id = "ped_" + uuid.uuid4().hex[:12]
    ahora = int(time.time())
    pedido = {
        "tenant_id": tenant_id, "pedido_id": pedido_id, "estado": "CREADO",
        "items": items, "total": total,
        "cliente_email": cliente["email"],
        "consentimiento_notificaciones": bool(cliente.get("consentimiento_notificaciones", False)),
        "simular_fallo": cuerpo.get("simular_fallo"),   # solo para la demo de la DLQ
        "creado_en": ahora,
    }

    # 3. Transacción: registro de idempotencia + pedido. Si la clave existe,
    #    la condición falla y NINGUNO de los dos se escribe.
    try:
        cliente_ddb.transact_write_items(TransactItems=[
            {"Put": {
                "TableName": TABLA_IDEMPOTENCIA,
                "Item": {"pk": pk_idem, "pedido_id": pedido_id, "huella": huella,
                         "publicado": False, "expira_en": ahora + TTL_IDEMPOTENCIA_SEG},
                "ConditionExpression": "attribute_not_exists(pk)",
            }},
            {"Put": {"TableName": TABLA_PEDIDOS, "Item": pedido}},
        ])
        repetido = False
    except ClientError as e:
        if e.response["Error"]["Code"] != "TransactionCanceledException":
            raise
        repetido = True

    if repetido:
        previo = tabla_idem.get_item(Key={"pk": pk_idem}, ConsistentRead=True)["Item"]
        if previo["huella"] != huella:
            metrica("IdempotenciaConflicto", 1, Funcion="crear-pedido")
            return respuesta(422, {"error": "Idempotency-Key ya usada con otro pedido"})
        pedido_id = previo["pedido_id"]
        metrica("PedidoDuplicadoEvitado", 1, Funcion="crear-pedido")
        log("INFO", "reintento idempotente: se devuelve el pedido original",
            tenant_id=tenant_id, pedido_id=pedido_id, idempotency_key=clave)
        if previo.get("publicado"):
            return respuesta(200, {"pedido_id": pedido_id, "estado": "CREADO"},
                             {"Idempotent-Replay": "true"})
        # El intento anterior guardó el pedido pero no alcanzó a publicar:
        # se publica ahora (el consumidor es idempotente, un duplicado no daña).
        pedido = comun.dynamodb.Table(TABLA_PEDIDOS).get_item(
            Key={"tenant_id": tenant_id, "pedido_id": pedido_id})["Item"]

    # 4. Evento de dominio hacia la cola. evento_id = pedido_id: es la llave de
    #    idempotencia del consumidor.
    publicar_evento({
        "evento_id": f"PedidoCreado:{pedido_id}", "tipo": "PedidoCreado",
        "tenant_id": tenant_id, "pedido_id": pedido_id, "total": pedido["total"],
        "correlacion_id": clave, "ocurrido_en": pedido["creado_en"],
    })
    tabla_idem.update_item(Key={"pk": pk_idem}, UpdateExpression="SET publicado = :t",
                           ExpressionAttributeValues={":t": True})

    latencia = round((time.time() - inicio) * 1000, 1)
    metrica("PedidosCreados", 1, Funcion="crear-pedido")
    metrica("LatenciaCrearPedido", latencia, "Milliseconds", Funcion="crear-pedido")
    log("INFO", "pedido creado", tenant_id=tenant_id, pedido_id=pedido_id,
        idempotency_key=clave, total=pedido["total"], items=len(pedido["items"]),
        cliente=comun.enmascarar_email(pedido["cliente_email"]), latencia_ms=latencia,
        request_id=request_id)
    status = 200 if repetido else 201
    return respuesta(status, {"pedido_id": pedido_id, "estado": "CREADO",
                              "total": pedido["total"]},
                     {"Idempotent-Replay": "true"} if repetido else None)
