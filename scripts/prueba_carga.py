"""
prueba_carga.py - Prueba de carga del flujo de pedidos con medición de p50/p95/p99.

Ejecuta los handlers REALES de las Lambdas (src/) contra un emulador de AWS
(Floci o moto_server en AWS_ENDPOINT_URL) en dos fases:
  * base: tráfico normal (C_BASE usuarios concurrentes)
  * pico: 3x el tráfico base, como en Black Friday (RNF-02)
y luego drena la cola con el consumidor `notificar` para medir la frescura
(edad del evento al quedar NOTIFICADO).

Los valores absolutos dependen del emulador y de la máquina; lo que valida es:
  1) que el método de medición de percentiles funciona y alimenta el SLO,
  2) cómo se degrada la cola (p99) al triplicar la concurrencia,
  3) que no hay errores ni pedidos duplicados bajo concurrencia.
En AWS real la misma medición la hace k6 contra el API (ver README).

    AWS_ENDPOINT_URL=http://localhost:4566 python scripts/prueba_carga.py   # Floci
    python scripts/prueba_carga.py   # sin endpoint: levanta moto en un hilo (puerto 4599)
"""
import concurrent.futures as cf
import importlib
import json
import os
import pathlib
import statistics
import sys
import time
import uuid

import boto3

RAIZ = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))
SALIDA = RAIZ / "evidencia" / "u4"
REGION = "us-east-1"
N_BASE, C_BASE = int(os.environ.get("N_BASE", 600)), 4
N_PICO, C_PICO = 3 * N_BASE, 12     # 3x pedidos y 3x concurrencia
KEYS = {"keyid-t1": "tenant_0001", "keyid-t2": "tenant_0002", "keyid-t3": "tenant_0003"}


def preparar():
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
    os.environ["AWS_DEFAULT_REGION"] = os.environ["AWS_REGION"] = REGION
    sufijo = uuid.uuid4().hex[:6]
    ddb = boto3.client("dynamodb", region_name=REGION)
    for nombre, llaves in {f"carga-pedidos-{sufijo}": [("tenant_id", "HASH"), ("pedido_id", "RANGE")],
                           f"carga-idem-{sufijo}": [("pk", "HASH")]}.items():
        ddb.create_table(TableName=nombre, BillingMode="PAY_PER_REQUEST",
                         AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"} for a, _ in llaves],
                         KeySchema=[{"AttributeName": a, "KeyType": t} for a, t in llaves])
    sqs = boto3.client("sqs", region_name=REGION)
    url = sqs.create_queue(QueueName=f"carga-eventos-{sufijo}")["QueueUrl"]
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(Bucket=f"carga-comprobantes-{sufijo}")
    arn = boto3.client("secretsmanager", region_name=REGION).create_secret(
        Name=f"carga-cfg-{sufijo}",
        SecretString=json.dumps({"tenants_por_api_key": KEYS, "firma_hmac": "clave-carga"}))["ARN"]
    os.environ.update({"TABLA_PEDIDOS": f"carga-pedidos-{sufijo}", "TABLA_IDEMPOTENCIA": f"carga-idem-{sufijo}",
                       "COLA_EVENTOS_URL": url, "BUCKET_COMPROBANTES": f"carga-comprobantes-{sufijo}",
                       "SECRET_ID": arn, "SERVICIO": "carga"})
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        mods = {m: importlib.import_module(m) for m in ["crear_pedido", "consultar_pedido", "notificar"]}
    return mods, sqs, url


class Ctx:
    aws_request_id = "carga"


def una_compra(mods, i):
    key = list(KEYS)[i % len(KEYS)]
    cuerpo = {"items": [{"sku": f"SKU-{i % 37}", "cantidad": 1 + i % 3, "precio": 25000}],
              "cliente": {"email": f"comprador{i}@correo.com", "consentimiento_notificaciones": True}}
    ev = {"body": json.dumps(cuerpo), "headers": {"Idempotency-Key": f"carga-{uuid.uuid4().hex[:20]}"},
          "requestContext": {"identity": {"apiKeyId": key}}}
    t0 = time.perf_counter()
    r = mods["crear_pedido"].handler(ev, Ctx())
    t_crear = (time.perf_counter() - t0) * 1000
    pedido_id = json.loads(r["body"]).get("pedido_id")
    t0 = time.perf_counter()
    r2 = mods["consultar_pedido"].handler(
        {"pathParameters": {"pedido_id": pedido_id}, "requestContext": {"identity": {"apiKeyId": key}}}, Ctx())
    t_consulta = (time.perf_counter() - t0) * 1000
    return r["statusCode"], t_crear, r2["statusCode"], t_consulta


def percentil(valores, p):
    v = sorted(valores)
    k = (len(v) - 1) * p / 100
    f, c = int(k), min(int(k) + 1, len(v) - 1)
    return round(v[f] + (v[c] - v[f]) * (k - f), 1)


def resumen(lat):
    return {"n": len(lat), "p50": percentil(lat, 50), "p95": percentil(lat, 95),
            "p99": percentil(lat, 99), "max": round(max(lat), 1), "media": round(statistics.mean(lat), 1)}


def fase(mods, nombre, n, conc):
    print(f"fase {nombre}: {n} pedidos, concurrencia {conc}", file=sys.stderr)
    t0 = time.perf_counter()
    with cf.ThreadPoolExecutor(max_workers=conc) as ex:
        res = list(ex.map(lambda i: una_compra(mods, i), range(n)))
    dur = time.perf_counter() - t0
    crear = [r[1] for r in res]
    return {"fase": nombre, "concurrencia": conc, "pedidos": n, "duracion_s": round(dur, 1),
            "throughput_rps": round(n / dur, 1),
            "errores_5xx": sum(1 for r in res if r[0] >= 500 or r[2] >= 500),
            "no_201": sum(1 for r in res if r[0] != 201),
            "crear_pedido_ms": resumen(crear), "consultar_pedido_ms": resumen([r[3] for r in res]),
            "_crudo": crear}


def drenar(mods, sqs, url):
    edades, procesados, vacios = [], 0, 0
    import io, contextlib
    print("drenando la cola con notificar...", file=sys.stderr)
    while vacios < 2:
        msgs = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, AttributeNames=["All"],
                                   WaitTimeSeconds=0).get("Messages", [])
        if not msgs:
            vacios += 1
            continue
        registros = [{"messageId": m["MessageId"], "body": m["Body"],
                      "attributes": {"ApproximateReceiveCount": m["Attributes"].get("ApproximateReceiveCount", "1")}}
                     for m in msgs]
        with contextlib.redirect_stdout(io.StringIO()):
            r = mods["notificar"].handler({"Records": registros}, Ctx())
        fallidos = {f["itemIdentifier"] for f in r["batchItemFailures"]}
        ahora = time.time()
        for m in msgs:
            if m["MessageId"] not in fallidos:
                edades.append(ahora - json.loads(m["Body"])["ocurrido_en"])
                sqs.delete_message(QueueUrl=url, ReceiptHandle=m["ReceiptHandle"])
                procesados += 1
    return {"eventos_notificados": procesados,
            "edad_al_notificar_s": {"p50": percentil(edades, 50), "p95": percentil(edades, 95),
                                    "p99": percentil(edades, 99)} if edades else {}}


def main():
    import io, contextlib
    servidor = None
    if not os.environ.get("AWS_ENDPOINT_URL"):
        import logging
        logging.getLogger("werkzeug").setLevel(logging.ERROR)
        from moto.server import ThreadedMotoServer
        servidor = ThreadedMotoServer(ip_address="127.0.0.1", port=4599, verbose=False)
        servidor.start()
        os.environ["AWS_ENDPOINT_URL"] = "http://127.0.0.1:4599"
    mods, sqs, url = preparar()
    with contextlib.redirect_stdout(io.StringIO()):   # los handlers imprimen logs JSON
        una_compra(mods, 0)                           # calentamiento (cold start fuera de la medición)
        base = fase(mods, "base", N_BASE, C_BASE)
        pico = fase(mods, "pico_3x", N_PICO, C_PICO)
    fresc = drenar(mods, sqs, url)
    crudo = {"base": base.pop("_crudo"), "pico_3x": pico.pop("_crudo")}
    informe = {"emulador": os.environ.get("AWS_ENDPOINT_URL"), "fases": [base, pico], "frescura": fresc,
               "slo": {"p95_ms": 800, "p99_ms": 1500},
               "cumple_slo": all(f["crear_pedido_ms"]["p95"] <= 800 and f["crear_pedido_ms"]["p99"] <= 1500
                                 for f in (base, pico))}
    SALIDA.mkdir(parents=True, exist_ok=True)
    (SALIDA / "carga_resultado.json").write_text(json.dumps(informe, indent=2, ensure_ascii=False))
    (SALIDA / "carga_latencias_crudas.json").write_text(json.dumps(crudo))
    print(json.dumps(informe, indent=2, ensure_ascii=False))
    if servidor:
        servidor.stop()


if __name__ == "__main__":
    main()
