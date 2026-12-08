"""
Pruebas del canary (entrega 4). Cubren la lógica de decisión y la interacción
con el alias de Lambda: promoción completa, rollback por errores, rollback por
latencia, extensión por falta de datos y rollback si nunca llegan datos.

    pytest -v tests/test_canary.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from canary import Canary, Metricas, evaluar  # noqa: E402

SANA = Metricas(invocaciones=1000, errores=2, throttles=0, p95_ms=180, p99_ms=420)


class LambdaFalsa:
    """Registra cada cambio del alias para verificar el reparto de tráfico."""

    def __init__(self, estable="6"):
        self.version, self.pesos, self.historial = estable, {}, []

    def get_alias(self, FunctionName, Name):
        return {"FunctionVersion": self.version}

    def update_alias(self, FunctionName, Name, FunctionVersion, RoutingConfig):
        self.version = FunctionVersion
        self.pesos = RoutingConfig["AdditionalVersionWeights"]
        self.historial.append((FunctionVersion, dict(self.pesos)))


class FuenteFalsa:
    def __init__(self, canary_por_etapa, estable=SANA):
        self.canary, self.estable, self.llamadas = list(canary_por_etapa), estable, 0

    def leer(self, version, desde, hasta):
        if version == "7":
            self.llamadas += 1
            return self.canary.pop(0) if len(self.canary) > 1 else self.canary[0]
        return self.estable


def correr(lam, fuente):
    eventos = []
    ok = Canary(lam, fuente, "mercanube-prod-crear-pedido", dormir=lambda s: None,
                log=eventos.append).ejecutar("7")
    return ok, eventos


# ---------- Lógica pura ----------
def test_promueve_si_todo_esta_dentro_de_umbral():
    assert evaluar(SANA, SANA).decision == "promover"


def test_revierte_por_tasa_de_error():
    mala = Metricas(1000, 30, 0, 200, 400)          # 3 % de errores
    v = evaluar(mala, SANA)
    assert v.decision == "revertir" and any("tasa de error" in m for m in v.motivos)


def test_revierte_por_regresion_relativa_de_latencia():
    # 500 ms cumple el SLO de 800 ms, pero es 2,7x más lenta que la estable.
    lenta = Metricas(1000, 1, 0, 500, 700)
    v = evaluar(lenta, SANA)
    assert v.decision == "revertir" and any("1,2 x estable" in m for m in v.motivos)


def test_no_revierte_por_ruido_en_latencias_pequenas():
    # 30 ms contra 12 ms es 2,5x, pero 18 ms de diferencia es ruido, no regresión.
    assert evaluar(Metricas(1000, 0, 0, 30, 60), Metricas(1000, 0, 0, 12, 40)).decision == "promover"


def test_revierte_por_p99():
    cola = Metricas(1000, 1, 0, 200, 2400)
    assert evaluar(cola, SANA).decision == "revertir"


def test_inconcluso_sin_suficientes_datos():
    assert evaluar(Metricas(10, 0, 0, 100, 100), SANA).decision == "inconcluso"


# ---------- Interacción con el alias ----------
def test_flujo_completo_promueve_al_100():
    lam = LambdaFalsa()
    ok, eventos = correr(lam, FuenteFalsa([SANA]))
    assert ok
    assert [p for _, p in lam.historial] == [{"7": 0.10}, {"7": 0.25}, {"7": 0.50}, {}]
    assert lam.version == "7" and lam.pesos == {}


def test_rollback_en_la_segunda_etapa():
    lam = LambdaFalsa()
    ok, _ = correr(lam, FuenteFalsa([SANA, Metricas(1000, 50, 0, 200, 400)]))
    assert not ok
    # 10 % -> 25 % -> rollback: 100 % de vuelta a la versión estable.
    assert lam.historial[-1] == ("6", {}) and lam.version == "6"


def test_extiende_ventana_y_luego_promueve():
    lam = LambdaFalsa()
    pocos = Metricas(20, 0, 0, 150, 200)
    fuente = FuenteFalsa([pocos, SANA])
    ok, eventos = correr(lam, fuente)
    assert ok and fuente.llamadas >= 4


def test_revierte_si_nunca_hay_datos():
    lam = LambdaFalsa()
    ok, _ = correr(lam, FuenteFalsa([Metricas(5, 0, 0, 100, 100)]))
    assert not ok and lam.version == "6"


# ---------- Ensayo con tráfico sintético (lo que corre en CI contra Floci) ----------
import io  # noqa: E402
import json  # noqa: E402
import random  # noqa: E402

from canary_ensayo import ETAPAS_ENSAYO, FuenteSintetica  # noqa: E402


class LambdaConRuteo(LambdaFalsa):
    """Simula el reparto ponderado del alias y una versión nueva sana o rota."""

    def __init__(self, nueva_rota):
        super().__init__("6")
        self.nueva_rota, self.rnd = nueva_rota, random.Random(42)

    def invoke(self, FunctionName, Payload):
        peso = self.pesos.get("7", 0.0)
        version = "7" if self.rnd.random() < peso else self.version
        rota = version == "7" and self.nueva_rota
        cuerpo = {"statusCode": 500 if rota else 200}
        return {"ExecutedVersion": version, "Payload": io.BytesIO(json.dumps(cuerpo).encode())}


def test_ensayo_sintetico_promueve_version_sana():
    lam = LambdaConRuteo(nueva_rota=False)
    fuente = FuenteSintetica(lam, "f", "vivo", {})
    assert Canary(lam, fuente, "f", dormir=fuente.generar, log=lambda *_: None).ejecutar("7", ETAPAS_ENSAYO)
    assert lam.version == "7"


def test_ensayo_sintetico_revierte_version_rota():
    lam = LambdaConRuteo(nueva_rota=True)
    fuente = FuenteSintetica(lam, "f", "vivo", {})
    assert not Canary(lam, fuente, "f", dormir=fuente.generar, log=lambda *_: None).ejecutar("7", ETAPAS_ENSAYO)
    assert lam.version == "6" and lam.pesos == {}
