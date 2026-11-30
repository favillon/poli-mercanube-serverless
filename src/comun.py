"""
comun.py - Utilidades compartidas por las Lambdas de MercaNube.

Incluye:
  * Clientes AWS reutilizados entre invocaciones (se crean en el "init" de la
    Lambda, fuera del handler, para reducir la latencia en arranques calientes).
  * Logger estructurado en JSON (un objeto JSON por línea).
  * Métricas en CloudWatch Embedded Metric Format (EMF): en AWS, CloudWatch
    convierte estas líneas de log en métricas sin llamadas extra a la API.
  * Lectura del secreto de configuración con caché en memoria.
"""
import json
import os
import time

import boto3

# AWS_ENDPOINT_URL lo inyecta Floci en cada contenedor Lambda; en AWS real no
# existe y boto3 usa los endpoints oficiales. El código es el mismo en ambos.
_REGION = os.environ.get("AWS_REGION", "us-east-1")
dynamodb = boto3.resource("dynamodb", region_name=_REGION)
sqs = boto3.client("sqs", region_name=_REGION)
s3 = boto3.client("s3", region_name=_REGION)
secrets = boto3.client("secretsmanager", region_name=_REGION)

SERVICIO = os.environ.get("SERVICIO", "mercanube")
AMBIENTE = os.environ.get("AMBIENTE", "local")


def log(nivel, mensaje, **campos):
    """Escribe un log estructurado. Nunca se registran datos personales
    completos (Ley 1581): el correo del comprador se enmascara antes."""
    registro = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
        "nivel": nivel,
        "servicio": SERVICIO,
        "ambiente": AMBIENTE,
        "mensaje": mensaje,
    }
    registro.update(campos)
    print(json.dumps(registro, ensure_ascii=False, default=str))


def metrica(nombre, valor, unidad="Count", **dimensiones):
    """Emite una métrica en formato EMF (CloudWatch Embedded Metric Format)."""
    dims = {"Servicio": SERVICIO, **dimensiones}
    print(json.dumps({
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [{
                "Namespace": "MercaNube/Serverless",
                "Dimensions": [list(dims.keys())],
                "Metrics": [{"Name": nombre, "Unit": unidad}],
            }],
        },
        **dims,
        nombre: valor,
    }))


def enmascarar_email(email):
    """juan.perez@correo.com -> ju***@correo.com"""
    if not email or "@" not in email:
        return "***"
    usuario, dominio = email.split("@", 1)
    return f"{usuario[:2]}***@{dominio}"


_cache_secreto = {"valor": None, "expira": 0}


def obtener_config():
    """Lee el secreto de Secrets Manager y lo guarda 5 minutos en memoria.
    Así no se paga una llamada a Secrets Manager en cada invocación y una
    rotación del secreto se refleja en pocos minutos."""
    ahora = time.time()
    if _cache_secreto["valor"] is None or ahora > _cache_secreto["expira"]:
        resp = secrets.get_secret_value(SecretId=os.environ["SECRET_ID"])
        _cache_secreto["valor"] = json.loads(resp["SecretString"])
        _cache_secreto["expira"] = ahora + 300
    return _cache_secreto["valor"]


def respuesta(status, cuerpo, headers=None):
    """Formato de respuesta de una integración Lambda proxy de API Gateway."""
    base = {"Content-Type": "application/json"}
    base.update(headers or {})
    return {"statusCode": status, "headers": base,
            "body": json.dumps(cuerpo, ensure_ascii=False, default=str)}
