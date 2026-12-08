"""
pruebas_e2e.py - Pruebas de punta a punta contra el flujo desplegado en Floci.

Genera la evidencia funcional de la entrega: cada caso imprime lo que envió,
lo que recibió y si cumple lo esperado. El resultado también queda en
evidencia/resultado_e2e.txt para adjuntarlo al documento.

Uso (desde la carpeta del proyecto, con Floci arriba y terraform apply hecho):
    python scripts/pruebas_e2e.py
"""
import concurrent.futures as cf
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

import boto3

ENDPOINT = os.environ.get("AWS_ENDPOINT_URL", "http://localhost:4566")
RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.makedirs(os.path.join(RAIZ, "evidencia"), exist_ok=True)
SALIDA = open(os.path.join(RAIZ, "evidencia", "resultado_e2e.txt"), "w", encoding="utf-8")
RESULTADOS = []


def p(*a):
    texto = " ".join(str(x) for x in a)
    print(texto)
    SALIDA.write(texto + "\n")


def tf_outputs():
    out = subprocess.run([os.environ.get("TF_BIN", "terraform"), f"-chdir={os.path.join(RAIZ, 'infra')}", "output", "-json"],
                         capture_output=True, text=True, check=True).stdout
    return {k: v["value"] for k, v in json.loads(out).items()}


def llamar(metodo, url, api_key=None, cuerpo=None, idem=None):
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["x-api-key"] = api_key
    if idem:
        headers["Idempotency-Key"] = idem
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    req = urllib.request.Request(url, data=datos, headers=headers, method=metodo)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, dict(r.headers), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode()


def caso(nombre, ok, detalle=""):
    RESULTADOS.append((nombre, ok))
    p(f"  -> {'CUMPLE' if ok else 'NO CUMPLE'}  {detalle}\n")


def main():
    o = tf_outputs()
    url, keys = o["api_url"], o["api_keys"]
    k1, k2 = keys["tenant_0001"], keys["tenant_0002"]
    aws = dict(endpoint_url=ENDPOINT, region_name="us-east-1",
               aws_access_key_id="test", aws_secret_access_key="test")
    sqs, s3 = boto3.client("sqs", **aws), boto3.client("s3", **aws)
    pedido = {"items": [{"sku": "CAM-001", "cantidad": 2, "precio": 45000},
                        {"sku": "GOR-010", "cantidad": 1, "precio": 30000}],
              "cliente": {"email": "ana.gomez@correo.com", "consentimiento_notificaciones": True}}
    p("=" * 70, f"\nEVIDENCIA E2E MercaNube serverless  {time.strftime('%Y-%m-%d %H:%M:%S')}")
    p(f"API: {url}\n" + "=" * 70)

    p("[1] POST /pedidos SIN x-api-key (control de acceso)")
    s, _, b = llamar("POST", f"{url}/pedidos", cuerpo=pedido, idem="sin-llave-0001")
    p(f"  status={s} body={b}")
    caso("Acceso sin API key rechazado", s == 403)

    p("[2] POST /pedidos con API key del tenant_0001 (flujo feliz)")
    clave = f"pedido-{uuid.uuid4().hex[:10]}"
    t0 = time.time()
    s, _, b = llamar("POST", f"{url}/pedidos", k1, pedido, clave)
    p(f"  Idempotency-Key={clave}  status={s}  latencia={round((time.time()-t0)*1000)} ms (incluye cold start)")
    p(f"  body={b}")
    pid = json.loads(b).get("pedido_id")
    caso("Pedido creado", s == 201 and pid is not None)

    p("[3] Esperando que la Lambda notificar procese el evento desde SQS ...")
    estado = None
    for _ in range(30):
        s, _, b = llamar("GET", f"{url}/pedidos/{pid}", k1)
        estado = json.loads(b).get("estado")
        if estado == "NOTIFICADO":
            break
        time.sleep(1)
    p(f"  GET /pedidos/{pid} -> {b}")
    caso("Evento consumido de forma asíncrona", estado == "NOTIFICADO")

    p("[4] Comprobante firmado en S3 (prefijo por comercio)")
    objs = s3.list_objects_v2(Bucket=o["bucket_comprobantes"], Prefix="tenant_0001/").get("Contents", [])
    claves = [x["Key"] for x in objs]
    p(f"  objetos: {claves}")
    caso("Comprobante almacenado", f"tenant_0001/comprobantes/{pid}.json" in claves)

    p("[5] Reintento del cliente con la MISMA Idempotency-Key")
    s, h, b = llamar("POST", f"{url}/pedidos", k1, pedido, clave)
    replay = {k.lower(): v for k, v in h.items()}.get("idempotent-replay")
    p(f"  status={s} Idempotent-Replay={replay} body={b}")
    caso("No se duplicó el pedido", s == 200 and json.loads(b).get("pedido_id") == pid)

    p("[6] Misma Idempotency-Key con OTRO cuerpo")
    otro = dict(pedido, items=[{"sku": "X-1", "cantidad": 9, "precio": 1}])
    s, _, b = llamar("POST", f"{url}/pedidos", k1, otro, clave)
    p(f"  status={s} body={b}")
    caso("Reuso indebido de la clave detectado", s == 422)

    p("[7] tenant_0002 intenta leer el pedido de tenant_0001 (aislamiento)")
    s, _, b = llamar("GET", f"{url}/pedidos/{pid}", k2)
    p(f"  status={s} body={b}")
    caso("Aislamiento entre comercios", s == 404)

    p("[8] Validación de entrada (pedido sin items)")
    s, _, b = llamar("POST", f"{url}/pedidos", k1, {"items": [], "cliente": {"email": "a@b.co"}},
                     f"val-{uuid.uuid4().hex[:8]}")
    p(f"  status={s} body={b}")
    caso("Entrada inválida rechazada", s == 400)

    p("[9] Rate limiting: 40 peticiones concurrentes con el API key de tenant_0002")
    time.sleep(2)   # deja recargar el token bucket
    with cf.ThreadPoolExecutor(max_workers=20) as ex:
        codigos = list(ex.map(lambda _: llamar("GET", f"{url}/pedidos/no-existe", k2)[0], range(40)))
    resumen = {c: codigos.count(c) for c in sorted(set(codigos))}
    p(f"  códigos recibidos: {resumen}  (404 = atendida, 429 = limitada)")
    caso("Exceso de peticiones limitado con 429", resumen.get(429, 0) > 0)

    p("[10] Error en el consumidor -> reintentos -> DLQ")
    malo = dict(pedido, simular_fallo="notificacion")
    s, _, b = llamar("POST", f"{url}/pedidos", k1, malo, f"falla-{uuid.uuid4().hex[:8]}")
    pid_malo = json.loads(b).get("pedido_id")
    p(f"  pedido con fallo simulado: {pid_malo} (status {s}). Esperando hasta 3 min ...")
    en_dlq = 0
    for i in range(36):
        attrs = sqs.get_queue_attributes(QueueUrl=o["cola_dlq_url"],
                                         AttributeNames=["ApproximateNumberOfMessages"])["Attributes"]
        en_dlq = int(attrs["ApproximateNumberOfMessages"])
        if en_dlq > 0:
            break
        time.sleep(5)
    if en_dlq:
        msg = sqs.receive_message(QueueUrl=o["cola_dlq_url"], AttributeNames=["All"],
                                  VisibilityTimeout=0)["Messages"][0]
        p(f"  mensaje en DLQ tras {msg['Attributes'].get('ApproximateReceiveCount')} recepciones: {msg['Body']}")
    s, _, b = llamar("GET", f"{url}/pedidos/{pid_malo}", k1)
    p(f"  estado del pedido: {json.loads(b).get('estado')}")
    caso("Mensaje fallido aislado en la DLQ", en_dlq > 0)

    p("=" * 70 + "\nRESUMEN")
    for nombre, ok in RESULTADOS:
        p(f"  [{'OK' if ok else 'XX'}] {nombre}")
    total = sum(ok for _, ok in RESULTADOS)
    p(f"\n  {total}/{len(RESULTADOS)} casos cumplen\n" + "=" * 70)
    SALIDA.close()
    sys.exit(0 if total == len(RESULTADOS) else 1)


if __name__ == "__main__":
    main()
