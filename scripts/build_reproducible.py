"""
build_reproducible.py - Empaqueta src/ en un zip DETERMINISTA (entrega 4).

Un build es reproducible cuando las mismas fuentes producen exactamente los mismos
bytes, sin importar la máquina, la hora o el orden en que el sistema de archivos
liste los archivos. Así el pipeline puede:
  1. construir el artefacto UNA sola vez,
  2. registrar su SHA-256 (y su SBOM),
  3. promover ese mismo archivo de dev a prod: lo que se probó es lo que se despliega.

Fuentes de no-determinismo que se eliminan:
  * fecha de modificación -> se fija en 1980-01-01 (mínimo de ZIP) o SOURCE_DATE_EPOCH
  * orden de los archivos -> orden alfabético
  * permisos/usuario      -> 0644 para todos
  * archivos generados    -> se excluyen __pycache__ y *.pyc

Uso:
    python scripts/build_reproducible.py            # crea build/funciones.zip
    python scripts/build_reproducible.py --verificar # construye dos veces y compara
"""
import argparse
import hashlib
import json
import os
import pathlib
import sys
import tempfile
import zipfile

RAIZ = pathlib.Path(__file__).resolve().parent.parent
FUENTES = RAIZ / "src"
SALIDA = RAIZ / "build" / "funciones.zip"
EXCLUIR = {"__pycache__"}


def fecha_fija():
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "315532800"))  # 1980-01-01
    import time
    return time.gmtime(max(epoch, 315532800))[:6]


def construir(destino: pathlib.Path) -> str:
    destino.parent.mkdir(parents=True, exist_ok=True)
    archivos = sorted(
        p for p in FUENTES.rglob("*")
        if p.is_file() and not EXCLUIR.intersection(p.parts) and p.suffix != ".pyc"
    )
    fecha = fecha_fija()
    with zipfile.ZipFile(destino, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for p in archivos:
            info = zipfile.ZipInfo(str(p.relative_to(FUENTES)).replace(os.sep, "/"), date_time=fecha)
            info.external_attr = 0o100644 << 16   # archivo regular, rw-r--r--
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3                # Unix, igual en Windows y Linux
            z.writestr(info, p.read_bytes(), compresslevel=9)
    return hashlib.sha256(destino.read_bytes()).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verificar", action="store_true",
                    help="construye dos veces en rutas distintas y exige el mismo SHA-256")
    args = ap.parse_args()

    sha = construir(SALIDA)
    resultado = {"artefacto": str(SALIDA.relative_to(RAIZ)), "sha256": sha,
                 "bytes": SALIDA.stat().st_size}

    if args.verificar:
        with tempfile.TemporaryDirectory() as tmp:
            sha2 = construir(pathlib.Path(tmp) / "otra_ruta" / "funciones.zip")
        resultado["sha256_segundo_build"] = sha2
        resultado["reproducible"] = sha == sha2
        print(json.dumps(resultado, indent=2))
        if sha != sha2:
            print("ERROR: el build no es reproducible", file=sys.stderr)
            sys.exit(1)
    else:
        print(json.dumps(resultado, indent=2))
    (SALIDA.parent / "funciones.zip.sha256").write_text(f"{sha}  funciones.zip\n")


if __name__ == "__main__":
    main()
