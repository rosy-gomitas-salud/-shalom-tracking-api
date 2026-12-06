import os
import secrets
import time
import uuid
from typing import Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

app = FastAPI(title="Shalom Tracking API", version="2.0")

API_KEYS = [k.strip() for k in os.getenv("API_KEYS", "").split(",") if k.strip()]
WORKER_KEY = os.getenv("WORKER_KEY", "").strip()

MAX_ENVIOS_POR_PEDIDO = 200
TIEMPO_EN_PROCESO = 120
VIDA_DE_TRABAJOS = 24 * 3600

ITEMS: Dict[str, dict] = {}
JOBS: Dict[str, dict] = {}


def _igual(a: Optional[str], b: str) -> bool:
    return bool(a) and bool(b) and secrets.compare_digest(a.encode(), b.encode())


def auth_cliente(x_api_key: Optional[str] = Header(None)):
    if not any(_igual(x_api_key, k) for k in API_KEYS):
        raise HTTPException(status_code=401, detail="API key inválida")


def auth_worker(x_worker_key: Optional[str] = Header(None)):
    if not _igual(x_worker_key, WORKER_KEY):
        raise HTTPException(status_code=401, detail="Worker key inválida")


def _limpiar():
    limite = time.time() - VIDA_DE_TRABAJOS
    viejos = [j for j, v in JOBS.items() if v["creado"] < limite]
    for j in viejos:
        for i in JOBS[j]["items"]:
            ITEMS.pop(i, None)
        JOBS.pop(j, None)


class Envio(BaseModel):
    numero_orden: str = Field(..., min_length=1, max_length=20)
    codigo_orden: str = Field(..., min_length=1, max_length=20)


class Pedido(BaseModel):
    envios: List[Envio]


class Resultado(BaseModel):
    id: str
    ok: bool
    resultado: Optional[dict] = None
    error: Optional[str] = None


@app.get("/")
def raiz():
    return {"servicio": "Shalom Tracking API", "docs": "/docs"}


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/rastrear", dependencies=[Depends(auth_cliente)])
def rastrear(p: Pedido):
    _limpiar()
    if not p.envios:
        raise HTTPException(400, "Lista vacía")
    if len(p.envios) > MAX_ENVIOS_POR_PEDIDO:
        raise HTTPException(400, f"Máximo {MAX_ENVIOS_POR_PEDIDO} envíos por pedido")
    job_id = uuid.uuid4().hex[:12]
    ids = []
    for e in p.envios:
        iid = uuid.uuid4().hex[:12]
        ITEMS[iid] = {
            "id": iid,
            "job_id": job_id,
            "numero_orden": e.numero_orden.strip(),
            "codigo_orden": e.codigo_orden.strip(),
            "estado": "pendiente",
            "resultado": None,
            "error": None,
            "tomado": 0,
        }
        ids.append(iid)
    JOBS[job_id] = {"creado": time.time(), "items": ids}
    return {"job_id": job_id, "total": len(ids)}


@app.get("/resultados/{job_id}", dependencies=[Depends(auth_cliente)])
def resultados(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Pedido no encontrado")
    items = [ITEMS[i] for i in job["items"]]
    cuenta = {"pendiente": 0, "en_proceso": 0, "listo": 0, "error": 0}
    for it in items:
        cuenta[it["estado"]] += 1
    return {
        "job_id": job_id,
        "terminado": cuenta["pendiente"] == 0 and cuenta["en_proceso"] == 0,
        "resumen": cuenta,
        "envios": [
            {
                "numero_orden": it["numero_orden"],
                "codigo_orden": it["codigo_orden"],
                "estado": it["estado"],
                "resultado": it["resultado"],
                "error": it["error"],
            }
            for it in items
        ],
    }


@app.get("/worker/pendientes", dependencies=[Depends(auth_worker)])
def worker_pendientes(limite: int = Query(10, ge=1, le=200)):
    ahora = time.time()
    salida = []
    for it in ITEMS.values():
        if len(salida) >= limite:
            break
        trabado = it["estado"] == "en_proceso" and ahora - it["tomado"] >= TIEMPO_EN_PROCESO
        if it["estado"] == "pendiente" or trabado:
            it["estado"] = "en_proceso"
            it["tomado"] = ahora
            salida.append(
                {"id": it["id"], "numero_orden": it["numero_orden"], "codigo_orden": it["codigo_orden"]}
            )
    return {"envios": salida}


@app.post("/worker/resultado", dependencies=[Depends(auth_worker)])
def worker_resultado(r: Resultado):
    it = ITEMS.get(r.id)
    if not it:
        raise HTTPException(404, "Envío no encontrado")
    if r.ok:
        it["estado"] = "listo"
        it["resultado"] = r.resultado
        it["error"] = None
    else:
        it["estado"] = "error"
        it["resultado"] = None
        it["error"] = r.error or "Error de rastreo"
    return {"ok": True}
