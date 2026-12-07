"""Registro automático de envíos en Shalom Pro (módulo adicional de la API).

Se conecta a main.py con dos líneas al final de ese archivo:

    from registro import montar
    montar(app, auth_cliente, auth_worker)

Endpoints para las apps (con x-api-key):
    POST /origen            El admin elige la agencia de origen del día.
    GET  /origen            Consulta el origen de hoy.
    POST /registrar         Envía hasta 100 pedidos para registrar en Shalom Pro.
    GET  /registros/{job}   Estado y N° de registro de cada pedido.

Endpoints para el trabajador (con x-worker-key):
    GET  /worker/registros/pendientes
    POST /worker/registros/resultado

Todo se guarda en memoria (igual que main.py): un reinicio de Render borra la cola.
"""
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field

from agencias import CONTENIDOS, _norm, buscar_agencias, resolver_agencia

LIMA = timezone(timedelta(hours=-5))
MAX_POR_PEDIDO = 100
TIEMPO_EN_PROCESO = 180   # segundos antes de volver a entregar un registro tomado
CONSERVAR = 24 * 3600     # los resultados se conservan 24 h


def _hoy() -> str:
    return datetime.now(LIMA).strftime("%Y-%m-%d")


def _resolver_contenido(txt: str):
    n = _norm(txt)
    if not n:
        return None
    for c in CONTENIDOS:
        if _norm(c) == n or _norm(c).startswith(n) or n in _norm(c):
            return c
    return None


def _limpiar(txt: str) -> str:
    return re.sub(r"\s+", " ", str(txt or "")).strip()


class Origen(BaseModel):
    origen: str = Field(min_length=2, max_length=120)


class Registro(BaseModel):
    destino: str = Field(min_length=2, max_length=160)
    dni: str = Field(pattern=r"^\d{8}$")
    nombres: str = Field(min_length=1, max_length=80)
    apellidos: str = Field(min_length=1, max_length=80)
    celular: str = Field(pattern=r"^\d{9}$")
    contenido: str = Field(min_length=2, max_length=80)
    clave: str = Field(pattern=r"^\d{4}$")
    paquete: str = Field(default="XXS", max_length=20)
    referencia: Optional[str] = Field(default=None, max_length=60)


class PedidoRegistro(BaseModel):
    registros: List[Registro] = Field(min_length=1, max_length=MAX_POR_PEDIDO)
    permitir_duplicados: bool = False


class ResultadoRegistro(BaseModel):
    id: str
    ok: bool
    n_registro: Optional[str] = Field(default=None, max_length=60)
    error: Optional[str] = Field(default=None, max_length=300)


def montar(app, auth_cliente, auth_worker):
    lock = threading.Lock()
    ORIGENES: Dict[str, Dict[str, str]] = {}   # cliente -> {"fecha":..., "origen":...}
    REGS: Dict[str, dict] = {}
    JOBS: Dict[str, dict] = {}
    HUELLAS: Dict[str, str] = {}               # huella de pedido -> id del registro

    def purgar():
        limite = time.time() - CONSERVAR
        for rid in [k for k, v in REGS.items() if v["creado"] < limite]:
            h = REGS[rid].get("huella")
            if h and HUELLAS.get(h) == rid:
                HUELLAS.pop(h, None)
            REGS.pop(rid, None)
        for jid in [k for k, v in JOBS.items() if v["creado"] < limite]:
            JOBS.pop(jid, None)

    def huella(r: Registro, cliente: str, origen: str) -> str:
        base = r.referencia or f"{r.dni}|{r.destino}|{r.contenido}"
        return f"{cliente}|{_hoy()}|{origen}|{_limpiar(base).lower()}"

    # ---------- Catálogo ----------
    @app.get("/agencias")
    def agencias(buscar: str = "", limite: int = Query(20, ge=1, le=600), cliente: str = Depends(auth_cliente)):
        return {"agencias": buscar_agencias(buscar, limite)}

    @app.get("/contenidos")
    def contenidos(cliente: str = Depends(auth_cliente)):
        return {"contenidos": CONTENIDOS}

    # ---------- Apps ----------
    @app.post("/origen")
    def fijar_origen(datos: Origen, cliente: str = Depends(auth_cliente)):
        canon = resolver_agencia(_limpiar(datos.origen))
        if not canon:
            raise HTTPException(422, {"mensaje": "Esa agencia no está en el catálogo (GET /agencias?buscar=...).",
                                      "sugerencias": buscar_agencias(_limpiar(datos.origen).split(" ")[0], 8)})
        with lock:
            ORIGENES[cliente] = {"fecha": _hoy(), "origen": canon}
            return {"ok": True, "fecha": _hoy(), "origen": ORIGENES[cliente]["origen"]}

    @app.get("/origen")
    def ver_origen(cliente: str = Depends(auth_cliente)):
        with lock:
            o = ORIGENES.get(cliente)
            if not o or o["fecha"] != _hoy():
                return {"fecha": _hoy(), "origen": None}
            return {"fecha": o["fecha"], "origen": o["origen"]}

    @app.post("/registrar")
    def registrar(pedido: PedidoRegistro, cliente: str = Depends(auth_cliente)):
        invalidos = []
        for n, r in enumerate(pedido.registros):
            if not resolver_agencia(_limpiar(r.destino)):
                invalidos.append({"posicion": n, "campo": "destino", "valor": r.destino,
                                  "sugerencias": buscar_agencias(_limpiar(r.destino).split(" ")[0], 5)})
            if not _resolver_contenido(r.contenido):
                invalidos.append({"posicion": n, "campo": "contenido", "valor": r.contenido, "opciones": CONTENIDOS})
        if invalidos:
            raise HTTPException(422, {"mensaje": "Hay datos que no están en el catálogo de Shalom.", "invalidos": invalidos})
        with lock:
            purgar()
            o = ORIGENES.get(cliente)
            if not o or o["fecha"] != _hoy():
                raise HTTPException(409, "Falta elegir la agencia de origen de hoy (POST /origen).")
            origen = o["origen"]
            job_id = uuid.uuid4().hex[:12]
            ids, duplicados = [], []
            for r in pedido.registros:
                h = huella(r, cliente, origen)
                previo = HUELLAS.get(h)
                if previo and not pedido.permitir_duplicados and REGS.get(previo, {}).get("estado") != "error":
                    duplicados.append({"referencia": r.referencia, "dni": r.dni, "registro_existente": previo})
                    continue
                rid = uuid.uuid4().hex[:12]
                REGS[rid] = {
                    "id": rid, "job_id": job_id, "cliente": cliente, "huella": h,
                    "origen": origen, "destino": resolver_agencia(_limpiar(r.destino)), "dni": r.dni,
                    "nombres": _limpiar(r.nombres), "apellidos": _limpiar(r.apellidos),
                    "celular": r.celular, "contenido": _resolver_contenido(r.contenido),
                    "clave": r.clave, "paquete": _limpiar(r.paquete), "referencia": r.referencia,
                    "estado": "pendiente", "n_registro": None, "error": None,
                    "tomado": 0.0, "creado": time.time(), "actualizado": time.time(),
                }
                HUELLAS[h] = rid
                ids.append(rid)
            if not ids and duplicados:
                raise HTTPException(409, {"mensaje": "Todos los pedidos ya estaban registrados hoy.", "duplicados": duplicados})
            JOBS[job_id] = {"creado": time.time(), "items": ids, "cliente": cliente}
            return {"job_id": job_id, "origen": origen, "total": len(ids), "duplicados": duplicados}

    @app.get("/registros/{job_id}")
    def ver_registros(job_id: str, cliente: str = Depends(auth_cliente)):
        with lock:
            job = JOBS.get(job_id)
            if not job or job["cliente"] != cliente:
                raise HTTPException(404, "Solicitud inexistente o vencida.")
            filas = []
            for rid in job["items"]:
                r = REGS.get(rid)
                if r:
                    filas.append({k: r[k] for k in ("id", "referencia", "dni", "destino", "estado", "n_registro", "error")})
            hechos = sum(1 for f in filas if f["estado"] in ("registrado", "error"))
            return {"job_id": job_id, "origen": REGS[job["items"][0]]["origen"] if job["items"] and job["items"][0] in REGS else None,
                    "total": len(filas), "terminados": hechos, "completo": hechos == len(filas), "registros": filas}

    # ---------- Trabajador ----------
    @app.get("/worker/registros/pendientes")
    def pendientes(limite: int = Query(1, ge=1, le=5), trabajador: str = Depends(auth_worker)):
        with lock:
            ahora = time.time()
            salida = []
            for r in REGS.values():
                libre = r["estado"] == "pendiente" or (r["estado"] == "en_proceso" and ahora - r["tomado"] > TIEMPO_EN_PROCESO)
                if not libre:
                    continue
                r["estado"], r["tomado"], r["actualizado"] = "en_proceso", ahora, ahora
                salida.append({k: r[k] for k in ("id", "origen", "destino", "dni", "nombres", "apellidos",
                                                  "celular", "contenido", "clave", "paquete", "referencia")})
                if len(salida) >= limite:
                    break
            return {"registros": salida}

    @app.post("/worker/registros/resultado")
    def resultado(datos: ResultadoRegistro, trabajador: str = Depends(auth_worker)):
        with lock:
            r = REGS.get(datos.id)
            if not r:
                raise HTTPException(404, "Registro inexistente o vencido.")
            if r["estado"] == "registrado":
                return {"ok": True}
            if datos.ok:
                if not datos.n_registro:
                    raise HTTPException(422, "Falta n_registro.")
                r["estado"], r["n_registro"], r["error"] = "registrado", datos.n_registro, None
            else:
                r["estado"], r["error"] = "error", datos.error or "Error desconocido"
            r["actualizado"] = time.time()
            return {"ok": True}

