"""Registro automático de envíos en Shalom Pro, ejecutado por el teléfono worker.

Seguridad (registrar crea envíos reales):
  * Modo prueba por defecto: la app llena el formulario y NO pulsa el botón final.
    Para registrar de verdad hacen falta DOS llaves: REGISTRO_REAL=true en Render y
    modo "real" en el lote.
  * Nunca se reintenta automáticamente un registro que pudo haberse enviado
    (estado "incierto"): hay que verificarlo en Shalom Pro a mano.
  * Anti-duplicados: el mismo envío (referencia o DNI+destino+contenido) no se registra
    dos veces el mismo día con el mismo origen.
"""

from __future__ import annotations

import asyncio
import csv
import io
import re
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel, Field

from app.config import settings
from app.services.agencias import AGENCIAS, CONTENIDOS, _norm, buscar_agencias, resolver_agencia
from app.services.worker import TareaNoEntregada, WorkerHub

LIMA = timezone(timedelta(hours=-5))
FINALES = {"terminado", "cancelado"}
ACTIVOS = {"en_cola", "procesando", "esperando", "pausado"}


def _hoy() -> str:
    return datetime.now(LIMA).strftime("%Y-%m-%d")


def _limpiar(t: Any) -> str:
    return re.sub(r"\s+", " ", str(t or "")).strip()


def resolver_contenido(txt: str) -> str | None:
    n = _norm(txt)
    if not n:
        return None
    for c in CONTENIDOS:
        if _norm(c) == n:
            return c
    for c in CONTENIDOS:
        if _norm(c).startswith(n) or n in _norm(c):
            return c
    return None


class RegistroItem(BaseModel):
    destino: str = Field(..., min_length=2, max_length=160)
    dni: str = Field(..., pattern=r"^\d{8}$")
    nombres: str = Field(..., min_length=1, max_length=80)
    apellidos: str = Field(..., min_length=1, max_length=80)
    celular: str | None = Field(None, pattern=r"^\d{9}$")
    contenido: str = Field(..., min_length=2, max_length=80)
    clave: str = Field(..., pattern=r"^\d{4}$")
    paquete: str = Field("XXS", max_length=20)
    referencia: str | None = Field(None, max_length=60)


class LoteRegistroRequest(BaseModel):
    registros: list[RegistroItem] = Field(..., min_length=1)
    modo: str = Field("prueba", pattern=r"^(prueba|real)$")
    permitir_duplicados: bool = False


class OrigenRequest(BaseModel):
    origen: str = Field(..., min_length=2, max_length=120)


class Job:
    def __init__(self, items: list[dict[str, Any]], origen: str, modo: str):
        self.id = uuid.uuid4().hex[:10]
        self.creado = time.time()
        self.terminado_en: float | None = None
        self.origen = origen
        self.modo = modo
        self.estado = "en_cola"
        self.motivo: str | None = None
        self.continuar = asyncio.Event()
        self.continuar.set()
        self.despertar = asyncio.Event()
        self.cancelado = False
        self.forzar = False
        self.items = items


class GestorRegistros:
    def __init__(self, hub: WorkerHub):
        self.hub = hub
        self.origen: dict[str, str] | None = None
        self.jobs: "OrderedDict[str, Job]" = OrderedDict()
        self.huellas: dict[str, str] = {}   # huella -> id de item (solo registros reales)
        self._turno = asyncio.Lock()
        self.ultimo_formulario: dict[str, Any] | None = None

    # ---------------------------------------------------------- origen del día
    def fijar_origen(self, texto: str) -> str:
        canon = resolver_agencia(_limpiar(texto))
        if not canon:
            raise ValueError("Esa agencia no está en el catálogo.")
        self.origen = {"fecha": _hoy(), "origen": canon}
        return canon

    def ver_origen(self) -> dict[str, Any]:
        if self.origen and self.origen["fecha"] == _hoy():
            return {"fecha": _hoy(), "origen": self.origen["origen"]}
        return {"fecha": _hoy(), "origen": None}

    # ---------------------------------------------------------- validación
    def validar(self, registros: list[RegistroItem]) -> list[dict[str, Any]]:
        problemas = []
        for n, r in enumerate(registros):
            if not resolver_agencia(_limpiar(r.destino)):
                problemas.append({"posicion": n, "campo": "destino", "valor": r.destino,
                                  "sugerencias": [a["nombre"] for a in
                                                  buscar_agencias(_limpiar(r.destino).split(" ")[0], 5)]})
            if not resolver_contenido(r.contenido):
                problemas.append({"posicion": n, "campo": "contenido", "valor": r.contenido,
                                  "opciones": CONTENIDOS})
        return problemas

    @staticmethod
    def _huella(r: dict[str, Any], origen: str) -> str:
        base = r.get("referencia") or f"{r['dni']}|{r['destino']}|{r['contenido']}"
        return f"{_hoy()}|{origen}|{_limpiar(base).lower()}"

    # ---------------------------------------------------------- jobs
    def crear(self, req: LoteRegistroRequest) -> tuple[Job, list[dict[str, Any]]]:
        if not (self.origen and self.origen["fecha"] == _hoy()):
            raise PermissionError("Falta elegir la agencia de origen de hoy.")
        if req.modo == "real" and not settings.registro_real:
            raise PermissionError(
                "El registro real está desactivado en el servidor (REGISTRO_REAL). "
                "Usa el modo prueba o actívalo en Render."
            )
        if req.modo == "real" and not (settings.api_key or settings.api_keys):
            raise PermissionError(
                "Para registrar de verdad configura primero API_KEY en Render y ponla en Ajustes del panel: "
                "así nadie más puede crear registros con tu cuenta.")
        hoy = _hoy()
        self.huellas = {h: v for h, v in self.huellas.items() if h.startswith(hoy)}
        origen = self.origen["origen"]
        items, duplicados = [], []
        for r in req.registros:
            d = r.model_dump()
            d["destino"] = resolver_agencia(_limpiar(r.destino)) or r.destino
            d["contenido"] = resolver_contenido(r.contenido) or r.contenido
            d["nombres"], d["apellidos"] = _limpiar(r.nombres), _limpiar(r.apellidos)
            h = self._huella(d, origen)
            previo = self.huellas.get(h)
            if previo and not req.permitir_duplicados:
                duplicados.append({"dni": r.dni, "referencia": r.referencia, "existente": previo})
                continue
            d.update(item_id=uuid.uuid4().hex[:10], huella=h, estado="pendiente", n_registro=None,
                     error=None, campos=None, pantalla=None, intentos=0, duracion_ms=None)
            items.append(d)
        if not items:
            raise FileExistsError(duplicados)
        job = Job(items, origen, req.modo)
        job.forzar = req.permitir_duplicados
        self.jobs[job.id] = job
        while len(self.jobs) > 10:
            viejo = next(iter(self.jobs))
            if self.jobs[viejo].estado not in FINALES:
                break
            self.jobs.popitem(last=False)
        job.tarea = asyncio.create_task(self._procesar(job))  # type: ignore[attr-defined]
        return job, duplicados

    def obtener(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def pausar(self, job: Job, motivo: str = "Pausado manualmente") -> None:
        if job.estado in FINALES:
            return
        job.continuar.clear()
        job.estado, job.motivo = "pausado", motivo
        job.despertar.set()

    def reanudar(self, job: Job) -> None:
        if job.estado in FINALES:
            return
        for it in job.items:
            if it["estado"] == "pendiente":
                it["intentos"] = 0
        job.motivo = None
        job.estado = "procesando" if self._turno.locked() else "en_cola"
        job.continuar.set()
        job.despertar.set()

    def cancelar(self, job: Job) -> None:
        if job.estado in FINALES:
            return
        job.cancelado = True
        job.continuar.set()
        job.despertar.set()

    def resumen(self, job: Job, con_items: bool = True) -> dict[str, Any]:
        cuenta: dict[str, int] = {}
        for it in job.items:
            cuenta[it["estado"]] = cuenta.get(it["estado"], 0) + 1
        hechos = sum(cuenta.get(k, 0) for k in ("registrado", "probado", "error", "incierto"))
        datos: dict[str, Any] = {
            "id": job.id, "estado": job.estado, "motivo": job.motivo, "modo": job.modo,
            "origen": job.origen, "total": len(job.items), "hechos": hechos,
            "registrados": cuenta.get("registrado", 0), "probados": cuenta.get("probado", 0),
            "errores": cuenta.get("error", 0), "inciertos": cuenta.get("incierto", 0),
            "pendientes": cuenta.get("pendiente", 0) + cuenta.get("procesando", 0),
            "creado": datetime.fromtimestamp(job.creado, timezone.utc).isoformat(timespec="seconds"),
        }
        if con_items:
            datos["items"] = [{k: v for k, v in it.items() if k not in ("huella", "clave")}
                              for it in job.items]
        return datos

    def csv(self, job: Job) -> str:
        def celda(v: Any) -> str:
            s = "" if v is None else str(v)
            return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s

        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";", quoting=csv.QUOTE_ALL, lineterminator="\r\n")
        w.writerow(["Referencia", "DNI", "Nombres", "Apellidos", "Celular", "Origen", "Destino",
                    "Contenido", "Paquete", "Resultado", "N° de registro", "Observación"])
        for it in job.items:
            w.writerow([celda(x) for x in (
                it.get("referencia"), it["dni"], it["nombres"], it["apellidos"], it["celular"],
                job.origen, it["destino"], it["contenido"], it["paquete"], it["estado"],
                it["n_registro"], it["error"])])
        return "﻿" + buf.getvalue()

    # ---------------------------------------------------------- inspección
    async def inspeccionar(self, url: str | None = None, clic: str | None = None) -> dict[str, Any]:
        if not self.hub.online():
            raise ConnectionError("El teléfono worker no está conectado.")
        r = await self.hub.ejecutar_tarea(
            {"tipo": "inspeccionar", "url_registro": url or settings.registro_url, "clic": clic or ""},
            settings.registro_timeout_s)
        self.ultimo_formulario = {"ok": r.get("ok"), "error": r.get("error"),
                                  "datos": r.get("datos"), "recibido": int(time.time())}
        return self.ultimo_formulario

    # ---------------------------------------------------------- proceso
    async def _esperar(self, job: Job, seg: float, motivo: str, hasta_telefono: bool = False) -> None:
        job.despertar.clear()
        job.estado, job.motivo = "esperando", motivo
        limite = time.time() + seg
        while time.time() < limite and not job.cancelado and job.estado == "esperando":
            if hasta_telefono and self.hub.online():
                break
            try:
                await asyncio.wait_for(job.despertar.wait(), timeout=min(5, max(0.1, limite - time.time())))
                break
            except asyncio.TimeoutError:
                continue
        if job.estado == "esperando":
            job.estado, job.motivo = "procesando", None

    async def _procesar(self, job: Job) -> None:
        async with self._turno:
            if not job.cancelado and job.estado != "pausado":
                job.estado = "procesando"
            i = 0
            seguidos = 0
            while i < len(job.items):
                await job.continuar.wait()
                if job.cancelado:
                    break
                if job.estado not in ("procesando", "pausado"):
                    job.estado = "procesando"
                it = job.items[i]
                if it["estado"] != "pendiente":
                    i += 1
                    continue
                if not self.hub.online():
                    await self._esperar(job, 600, "Teléfono desconectado: esperando que vuelva…", True)
                    if not self.hub.online() and job.estado == "procesando":
                        self.pausar(job, "El teléfono no volvió en 10 min.")
                    continue
                reintentar = await self._uno(job, it)
                seguidos = seguidos + 1 if it["estado"] in ("error", "incierto") else 0
                if seguidos >= 3 and job.estado != "pausado":
                    self.pausar(job, "3 registros seguidos con problema: revisa la app y el formulario.")
                if not reintentar:
                    i += 1
                    if i < len(job.items) and not job.cancelado:
                        await asyncio.sleep(settings.registro_pausa_s)
            if job.cancelado:
                job.estado, job.motivo = "cancelado", None
                for it in job.items:
                    if it["estado"] in ("pendiente", "procesando"):
                        it["estado"], it["error"] = "error", it["error"] or "Cancelado"
            else:
                job.estado, job.motivo = "terminado", None
            job.terminado_en = time.time()

    async def _uno(self, job: Job, it: dict[str, Any]) -> bool:
        """Procesa un registro. Devuelve True si hay que repetir la misma posición."""
        confirmar = job.modo == "real" and settings.registro_real
        it["estado"] = "procesando"
        t0 = time.perf_counter()
        payload = {
            "tipo": "registro", "url_registro": settings.registro_url, "confirmar": confirmar,
            "origen": job.origen, "destino": it["destino"], "dni": it["dni"],
            "nombres": it["nombres"], "apellidos": it["apellidos"], "celular": it["celular"],
            "contenido": it["contenido"], "clave": it["clave"], "paquete": it["paquete"],
            "referencia": it.get("referencia"), "clic": settings.registro_clic,
            "huella": it["huella"], "forzar": job.forzar,
        }
        try:
            r = await self.hub.ejecutar_tarea(payload, settings.registro_timeout_s)
        except TareaNoEntregada:
            it["estado"], it["error"] = "error", "El teléfono no llegó a recibir la tarea (nada se envió): se puede reintentar."
            it["duracion_ms"] = int((time.perf_counter() - t0) * 1000)
            return False
        except asyncio.TimeoutError:
            # Sin respuesta: puede haberse enviado. Nunca se reintenta solo.
            it["estado"] = "incierto" if confirmar else "error"
            it["error"] = ("Sin respuesta del teléfono: verifica en Shalom Pro si se registró."
                           if confirmar else "El teléfono no respondió a tiempo.")
            if confirmar:
                self.huellas[it["huella"]] = it["item_id"]
            it["duracion_ms"] = int((time.perf_counter() - t0) * 1000)
            return False
        d = r.get("datos") or {}
        it["campos"] = d.get("campos")
        it["pantalla"] = d.get("pantalla")
        it["duracion_ms"] = int((time.perf_counter() - t0) * 1000)
        enviado = bool(d.get("enviado"))
        if r.get("ok"):
            if not confirmar:
                it["estado"], it["error"] = "probado", None
            elif d.get("n_registro"):
                it["estado"], it["n_registro"], it["error"] = "registrado", str(d["n_registro"])[:60], None
                self.huellas[it["huella"]] = it["item_id"]
            else:
                it["estado"] = "incierto"
                it["error"] = "Se envió pero no se leyó el N° de registro: verifica en Shalom Pro."
                self.huellas[it["huella"]] = it["item_id"]
            return False
        msg = str(r.get("error") or "Error desconocido")[:300]
        if enviado:
            it["estado"], it["error"] = "incierto", f"{msg} (se llegó a enviar: verifica en Shalom Pro)"
            self.huellas[it["huella"]] = it["item_id"]
            return False
        it["estado"], it["error"] = "error", msg
        if d.get("fase") == "duplicado":
            self.huellas[it["huella"]] = it["item_id"]
        if d.get("fase") == "sesion":
            self.pausar(job, "Shalom Pro pide iniciar sesión y no se pudo: revisa correo y contraseña.")
            it["estado"] = "pendiente"
            return True
        return False


def catalogo_agencias(q: str, limite: int) -> list[dict[str, Any]]:
    if not q.strip():
        return [{"id": i, "nombre": n} for i, n in AGENCIAS[:limite]]
    return buscar_agencias(q, limite)
