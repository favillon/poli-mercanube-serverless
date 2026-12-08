"""
canary_ensayo.py - Ensayo del canary con tráfico sintético (CI con Floci y dev).

En el emulador no hay métricas de CloudWatch por versión, así que este ensayo
genera su propio tráfico a través del alias "vivo" y mide cada invocación. La
respuesta de Lambda informa qué versión atendió la llamada (ExecutedVersion),
lo que permite separar estable y canary igual que en producción.

Pasos:
  1. Cambia una variable de entorno y publica una versión nueva (simula un release).
  2. Ejecuta scripts/canary.py (MISMA lógica de producción) con ventanas cortas,
     usando como fuente de métricas el tráfico sintético.
  3. --forzar-fallo publica una versión que responde 500 para demostrar el rollback.

    python scripts/canary_ensayo.py --endpoint http://localhost:4566 \
        --funcion mercanube-local-crear-pedido [--forzar-fallo]
"""
import argparse
import json
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from canary import Canary, Metricas  # noqa: E402

ETAPAS_ENSAYO = [(0.10, 1), (0.25, 1), (0.50, 1), (1.00, 0)]
INVOCACIONES_POR_VENTANA = 400   # con 10 % llegan ~40 a la canary; se extiende si faltan


def percentil(v, p):
    if not v:
        return 0.0
    v = sorted(v)
    return v[min(len(v) - 1, int(round((len(v) - 1) * p / 100)))]


class FuenteSintetica:
    """Genera tráfico por el alias durante la "espera" y agrega métricas por versión."""

    def __init__(self, lam, funcion, alias, evento, n=INVOCACIONES_POR_VENTANA):
        self.lam, self.funcion, self.alias, self.evento, self.n = lam, funcion, alias, evento, n
        self.muestras = []   # (version, ms, error)

    def nueva_etapa(self):
        self.muestras = []

    def generar(self, _segundos):
        # Acumula: si la ventana se extiende por falta de datos, se suman muestras.
        for _ in range(self.n):
            t0 = time.perf_counter()
            r = self.lam.invoke(FunctionName=f"{self.funcion}:{self.alias}",
                                Payload=json.dumps(self.evento).encode())
            ms = (time.perf_counter() - t0) * 1000
            cuerpo = json.loads(r["Payload"].read() or b"{}")
            error = bool(r.get("FunctionError")) or int(cuerpo.get("statusCode", 200)) >= 500
            self.muestras.append((str(r.get("ExecutedVersion")), ms, error))

    def leer(self, version, desde, hasta):
        m = [s for s in self.muestras if s[0] == str(version)]
        lat = [s[1] for s in m]
        return Metricas(len(m), sum(1 for s in m if s[2]), 0, percentil(lat, 95), percentil(lat, 99))


def publicar_version(lam, funcion, forzar_fallo):
    cfg = lam.get_function_configuration(FunctionName=funcion)
    variables = cfg.get("Environment", {}).get("Variables", {})
    variables["RELEASE"] = str(int(time.time()))
    if forzar_fallo:
        # La función lee el secreto antes que cualquier otra cosa (incluso antes de
        # validar el API key), así que un secreto inexistente hace fallar TODAS las
        # invocaciones de la versión nueva: un release roto garantizado.
        variables["SECRET_ID"] = "arn:aws:secretsmanager:us-east-1:000000000000:secret:no-existe"
    lam.update_function_configuration(FunctionName=funcion, Environment={"Variables": variables})
    lam.get_waiter("function_updated_v2").wait(FunctionName=funcion)
    return lam.publish_version(FunctionName=funcion)["Version"]


def main():
    import boto3
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint")
    ap.add_argument("--funcion", required=True)
    ap.add_argument("--api-key-id", default="")
    ap.add_argument("--forzar-fallo", action="store_true")
    a = ap.parse_args()
    lam = boto3.client("lambda", endpoint_url=a.endpoint, region_name="us-east-1")
    evento = {"httpMethod": "GET", "pathParameters": {"pedido_id": "ped_ensayo"},
              "requestContext": {"identity": {"apiKeyId": a.api_key_id}}}
    nueva = publicar_version(lam, a.funcion, a.forzar_fallo)
    fuente = FuenteSintetica(lam, a.funcion, "vivo", evento)
    ok = Canary(lam, fuente, a.funcion, dormir=fuente.generar).ejecutar(nueva, etapas=ETAPAS_ENSAYO)
    sys.exit(0 if ok != a.forzar_fallo else 1)   # con --forzar-fallo, el éxito es revertir


if __name__ == "__main__":
    main()
