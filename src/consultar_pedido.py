"""
consultar_pedido.py - Lambda detrás de  GET /pedidos/{pedido_id}.

La consulta siempre usa como llave de partición el tenant del API key, por lo
que un comercio no puede leer pedidos de otro aunque conozca el pedido_id
(misma idea que el esquema por comercio + RLS de la entrega 1).
"""
import os

import comun
from comun import log, respuesta

tabla = comun.dynamodb.Table(os.environ["TABLA_PEDIDOS"])


def handler(event, context):
    identidad = (event.get("requestContext") or {}).get("identity") or {}
    tenant_id = comun.obtener_config()["tenants_por_api_key"].get(identidad.get("apiKeyId") or "")
    if not tenant_id:
        return respuesta(403, {"error": "comercio no autorizado"})

    pedido_id = (event.get("pathParameters") or {}).get("pedido_id", "")
    item = tabla.get_item(Key={"tenant_id": tenant_id, "pedido_id": pedido_id}).get("Item")
    if not item:
        # 404 y no 403: no se revela si el pedido existe en otro comercio.
        log("INFO", "pedido no encontrado", tenant_id=tenant_id, pedido_id=pedido_id)
        return respuesta(404, {"error": "pedido no encontrado"})

    item.pop("simular_fallo", None)
    item["cliente_email"] = comun.enmascarar_email(item.get("cliente_email"))
    return respuesta(200, item)
