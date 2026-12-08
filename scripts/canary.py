"""
canary.py - Despliegue canary de una Lambda mediante pesos del alias "vivo" (entrega 4).

Es el equivalente serverless de Argo Rollouts (que se usa para Catálogo y el
monolito en EKS, ver gitops/): mismas etapas, mismas métricas y mismos criterios
de rollback, para que el equipo razone igual sobre los dos mundos.

Etapas:      10 % -> 25 % -> 50 % -> 100 %   (cada una con su ventana de observación)
Métricas:    se comparan SIEMPRE contra la versión estable (análisis relativo) y
             contra el SLO (análisis absoluto):
               * tasa de error de la versión canary <= 1 %  y  <= estable + 0,5 pp
               * p95 de duración de la canary <= 800 ms     y  <= 1,2 x estable
                 (la regla relativa solo aplica si la diferencia supera 50 ms)
               * p99 de duración de la canary <= 1500 ms
               * throttles de la canary = 0
Validez:     si la canary no recibió al menos MIN_INVOCACIONES, el resultado es
             "inconcluso": se extiende la ventana (máx. 2 veces) y luego se revierte.
             Nunca se promueve sin datos.
Rollback:    el peso vuelve a 0 (100 % a la versión estable) en una sola llamada a
             UpdateAlias. No hay que redesplegar nada: la versión estable sigue
             publicada y "caliente". El pipeline termina en rojo y abre un incidente.

Uso en el pipeline:
    python scripts/canary.py --funcion mercanube-prod-crear-pedido --version-nueva 7

Salida: un JSON por etapa (evidencia) y código 0 = promovida, 1 = revertida.
"""
import argparse
import datetime as dt
import json
import sys
import time
from dataclasses import dataclass, asdict, field

ETAPAS = [(0.10, 300), (0.25, 300), (0.50, 600), (1.00, 0)]  # (peso, segundos de observación)
MIN_INVOCACIONES = 50
MAX_EXTENSIONES = 2


@dataclass
class Criterios:
    max_tasa_error: float = 0.01          # 1 %
    max_delta_error_pp: float = 0.005     # +0,5 puntos porcentuales sobre la estable
    max_p95_ms: float = 800.0             # RNF-03
    max_ratio_p95: float = 1.20           # no más de 20 % más lenta que la estable...
    tolerancia_p95_ms: float = 50.0       # ...y además más de 50 ms (evita revertir por ruido)
    max_p99_ms: float = 1500.0
    max_throttles: int = 0


@dataclass
class Metricas:
    invocaciones: int
    errores: int
    throttles: int
    p95_ms: float
    p99_ms: float

    @property
    def tasa_error(self) -> float:
        return self.errores / self.invocaciones if self.invocaciones else 0.0


@dataclass
class Veredicto:
    decision: str                       # "promover" | "revertir" | "inconcluso"
    motivos: list = field(default_factory=list)


def evaluar(canary: Metricas, estable: Metricas, c: Criterios = Criterios()) -> Veredicto:
    """Lógica pura de decisión: sin AWS, por eso se prueba con casos unitarios."""
    if canary.invocaciones < MIN_INVOCACIONES:
        return Veredicto("inconcluso", [f"solo {canary.invocaciones} invocaciones (< {MIN_INVOCACIONES})"])
    fallas = []
    if canary.tasa_error > c.max_tasa_error:
        fallas.append(f"tasa de error {canary.tasa_error:.2%} > {c.max_tasa_error:.0%}")
    if canary.tasa_error > estable.tasa_error + c.max_delta_error_pp:
        fallas.append(f"error canary {canary.tasa_error:.2%} supera estable {estable.tasa_error:.2%} + 0,5 pp")
    if canary.p95_ms > c.max_p95_ms:
        fallas.append(f"p95 {canary.p95_ms:.0f} ms > {c.max_p95_ms:.0f} ms (SLO)")
    if (estable.p95_ms and canary.p95_ms > estable.p95_ms * c.max_ratio_p95
            and canary.p95_ms - estable.p95_ms > c.tolerancia_p95_ms):
        fallas.append(f"p95 canary {canary.p95_ms:.0f} ms > 1,2 x estable ({estable.p95_ms:.0f} ms)")
    if canary.p99_ms > c.max_p99_ms:
        fallas.append(f"p99 {canary.p99_ms:.0f} ms > {c.max_p99_ms:.0f} ms")
    if canary.throttles > c.max_throttles:
        fallas.append(f"{canary.throttles} throttles")
    return Veredicto("revertir", fallas) if fallas else Veredicto("promover", ["todas las métricas dentro de umbral"])


class FuenteCloudWatch:
    """Lee métricas por versión ejecutada. Lambda publica Invocations, Errors,
    Throttles y Duration con las dimensiones FunctionName + Resource (alias) +
    ExecutedVersion, lo que permite separar estable y canary dentro del mismo alias."""

    def __init__(self, cliente_cw, funcion, alias):
        self.cw, self.funcion, self.alias = cliente_cw, funcion, alias

    def _consulta(self, qid, metrica, stat, version):
        return {"Id": qid, "ReturnData": True, "MetricStat": {
            "Metric": {"Namespace": "AWS/Lambda", "MetricName": metrica, "Dimensions": [
                {"Name": "FunctionName", "Value": self.funcion},
                {"Name": "Resource", "Value": f"{self.funcion}:{self.alias}"},
                {"Name": "ExecutedVersion", "Value": str(version)}]},
            "Period": 60, "Stat": stat}}

    def leer(self, version, desde, hasta) -> Metricas:
        q = [self._consulta("inv", "Invocations", "Sum", version),
             self._consulta("err", "Errors", "Sum", version),
             self._consulta("thr", "Throttles", "Sum", version),
             self._consulta("p95", "Duration", "p95", version),
             self._consulta("p99", "Duration", "p99", version)]
        r = self.cw.get_metric_data(MetricDataQueries=q, StartTime=desde, EndTime=hasta)
        v = {m["Id"]: m["Values"] for m in r["MetricDataResults"]}
        return Metricas(int(sum(v.get("inv", []))), int(sum(v.get("err", []))),
                        int(sum(v.get("thr", []))), max(v.get("p95", []) or [0]),
                        max(v.get("p99", []) or [0]))


class Canary:
    def __init__(self, cliente_lambda, fuente, funcion, alias="vivo", dormir=time.sleep,
                 ahora=lambda: dt.datetime.now(dt.timezone.utc), log=print):
        self.lam, self.fuente, self.funcion, self.alias = cliente_lambda, fuente, funcion, alias
        self.dormir, self.ahora, self.log = dormir, ahora, log

    def _pesar(self, estable, nueva, peso):
        if peso >= 1.0:
            self.lam.update_alias(FunctionName=self.funcion, Name=self.alias,
                                  FunctionVersion=str(nueva), RoutingConfig={"AdditionalVersionWeights": {}})
        else:
            self.lam.update_alias(FunctionName=self.funcion, Name=self.alias,
                                  FunctionVersion=str(estable),
                                  RoutingConfig={"AdditionalVersionWeights": {str(nueva): peso}})

    def revertir(self, estable):
        self.lam.update_alias(FunctionName=self.funcion, Name=self.alias, FunctionVersion=str(estable),
                              RoutingConfig={"AdditionalVersionWeights": {}})

    def ejecutar(self, version_nueva, etapas=ETAPAS) -> bool:
        alias = self.lam.get_alias(FunctionName=self.funcion, Name=self.alias)
        estable = alias["FunctionVersion"]
        if str(estable) == str(version_nueva):
            self.log(json.dumps({"evento": "sin_cambios", "version": estable}))
            return True
        self.log(json.dumps({"evento": "inicio", "funcion": self.funcion,
                             "estable": estable, "nueva": str(version_nueva)}))
        for peso, ventana in etapas:
            self._pesar(estable, version_nueva, peso)
            # Una etapa nueva abre una ventana de análisis nueva; las extensiones la acumulan.
            getattr(self.fuente, "nueva_etapa", lambda: None)()
            if peso >= 1.0:
                self.log(json.dumps({"evento": "promovida", "version": str(version_nueva), "peso": 1.0}))
                return True
            inicio, extensiones = self.ahora(), 0
            while True:
                self.dormir(ventana)
                fin = self.ahora()
                m_canary = self.fuente.leer(version_nueva, inicio, fin)
                m_estable = self.fuente.leer(estable, inicio, fin)
                v = evaluar(m_canary, m_estable)
                self.log(json.dumps({"evento": "analisis", "peso": peso, "decision": v.decision,
                                     "motivos": v.motivos, "canary": asdict(m_canary),
                                     "estable": asdict(m_estable)}, ensure_ascii=False))
                if v.decision == "inconcluso" and extensiones < MAX_EXTENSIONES:
                    extensiones += 1
                    continue
                break
            if v.decision != "promover":
                self.revertir(estable)
                self.log(json.dumps({"evento": "rollback", "a_version": estable,
                                     "motivos": v.motivos}, ensure_ascii=False))
                return False
        return True


def main():
    import boto3
    ap = argparse.ArgumentParser()
    ap.add_argument("--funcion", required=True)
    ap.add_argument("--version-nueva", required=True)
    ap.add_argument("--alias", default="vivo")
    a = ap.parse_args()
    lam, cw = boto3.client("lambda"), boto3.client("cloudwatch")
    ok = Canary(lam, FuenteCloudWatch(cw, a.funcion, a.alias), a.funcion, a.alias).ejecutar(a.version_nueva)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
