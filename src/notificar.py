"""
notificar.py - Lambda consumidora de la cola SQS  mercanube-eventos-pedidos.

Por cada evento PedidoCreado:
  1. Idempotencia del consumidor: reserva el evento_id con una escritura
     condicional. Si ya fue procesado (SQS entrega "al menos una vez"), lo omite.
  2. Genera el comprobante firmado (HMAC con secreto de Secrets Manager) en S3.
  3. "Envía" la notificación al comprador si dio consentimiento (Ley 1581).
     En local el envío se registra en el log; en AWS sería SES/SNS.
  4. Actualiza el estado del pedido a NOTIFICADO.

Devuelve batchItemFailures: solo los mensajes que fallaron vuelven a la cola;
tras 3 recepciones fallidas SQS los mueve a la DLQ (redrive policy).
"""
import hashlib
import hmac
import json
import os
import time

from botocore.exceptions import ClientError

import comun
from comun import log, metrica

tabla_pedidos = comun.dynamodb.Table(os.environ["TABLA_PEDIDOS"])
tabla_idem = comun.dynamodb.Table(os.environ["TABLA_IDEMPOTENCIA"])
BUCKET = os.environ["BUCKET_COMPROBANTES"]


class EventoYaProcesado(Exception):
    pass


def reservar(evento_id):
    """Escritura condicional: solo un consumidor puede reservar el evento."""
    try:
        tabla_idem.put_item(
            Item={"pk": f"evento#{evento_id}", "estado": "EN_PROCESO",
                  "expira_en": int(time.time()) + 7 * 24 * 3600},
            ConditionExpression="attribute_not_exists(pk)")
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise EventoYaProcesado(evento_id)
        raise


def procesar(evento):
    tenant_id, pedido_id = evento["tenant_id"], evento["pedido_id"]
    pedido = tabla_pedidos.get_item(Key={"tenant_id": tenant_id, "pedido_id": pedido_id})["Item"]

    # Gancho de la demo: permite provocar un error real para ver reintentos y DLQ.
    if pedido.get("simular_fallo") == "notificacion":
        raise RuntimeError("fallo simulado del proveedor de notificaciones")

    # Comprobante firmado: la llave HMAC vive en Secrets Manager, no en el código.
    comprobante = {"pedido_id": pedido_id, "tenant_id": tenant_id,
                   "total": str(pedido["total"]), "items": pedido["items"],
                   "emitido_en": int(time.time())}
    cuerpo = json.dumps(comprobante, default=str, sort_keys=True)
    firma = hmac.new(comun.obtener_config()["firma_hmac"].encode(), cuerpo.encode(),
                     hashlib.sha256).hexdigest()
    comun.s3.put_object(
        Bucket=BUCKET, Key=f"{tenant_id}/comprobantes/{pedido_id}.json",   # prefijo por comercio
        Body=json.dumps({"comprobante": comprobante, "firma_hmac_sha256": firma}, default=str),
        ContentType="application/json", ServerSideEncryption="AES256")

    if pedido.get("consentimiento_notificaciones"):
        log("INFO", "notificación enviada (canal email simulado)", tenant_id=tenant_id,
            pedido_id=pedido_id, destino=comun.enmascarar_email(pedido["cliente_email"]))
    else:
        log("INFO", "notificación omitida: sin consentimiento", tenant_id=tenant_id,
            pedido_id=pedido_id)

    tabla_pedidos.update_item(
        Key={"tenant_id": tenant_id, "pedido_id": pedido_id},
        UpdateExpression="SET estado = :e, notificado_en = :t",
        ExpressionAttributeValues={":e": "NOTIFICADO", ":t": int(time.time())})


def handler(event, context):
    fallidos = []
    for registro in event.get("Records", []):
        msg_id = registro["messageId"]
        intento = int(registro.get("attributes", {}).get("ApproximateReceiveCount", "1"))
        inicio = time.time()
        evento_id = None
        try:
            evento = json.loads(registro["body"])
            evento_id = evento["evento_id"]
            reservar(evento_id)
            procesar(evento)
            tabla_idem.update_item(Key={"pk": f"evento#{evento_id}"},
                                   UpdateExpression="SET estado = :e",
                                   ExpressionAttributeValues={":e": "PROCESADO"})
            metrica("EventosProcesados", 1, Funcion="notificar")
            metrica("LatenciaNotificar", round((time.time() - inicio) * 1000, 1),
                    "Milliseconds", Funcion="notificar")
            # SLI de frescura (entrega 4): segundos desde que ocurrió el pedido hasta
            # que quedó NOTIFICADO. El SLO pide que el 99 % tarde menos de 60 s.
            if evento.get("ocurrido_en"):
                metrica("EdadEventoNotificado", max(0, round(time.time() - int(evento["ocurrido_en"]), 1)),
                        "Seconds", Funcion="notificar")
            log("INFO", "evento procesado", evento_id=evento_id, message_id=msg_id,
                intento=intento, correlacion_id=evento.get("correlacion_id"))
        except EventoYaProcesado:
            metrica("EventosDuplicadosOmitidos", 1, Funcion="notificar")
            log("INFO", "evento duplicado omitido (idempotencia)", evento_id=evento_id,
                message_id=msg_id, intento=intento)
        except Exception as e:                      # noqa: BLE001 - se reporta y reintenta
            # Libera la reserva para que el reintento pueda volver a procesarlo.
            if evento_id:
                tabla_idem.delete_item(Key={"pk": f"evento#{evento_id}"})
            fallidos.append({"itemIdentifier": msg_id})
            metrica("EventosFallidos", 1, Funcion="notificar")
            log("ERROR", "fallo procesando evento; se reintentará", evento_id=evento_id,
                message_id=msg_id, intento=intento, error=str(e),
                destino_final="DLQ" if intento >= int(os.environ.get("MAX_RECEPCIONES", "3")) else "reintento")
    return {"batchItemFailures": fallidos}
