"""Endpoints FastAPI, CORS, manejo de errores y healthcheck."""

from __future__ import annotations

import asyncio
import re
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from app.config import settings
from app.schemas import (
    DebugConexionResponse,
    ErrorResponse,
    RastreoRequest,
    RastreoResponse,
    LoteRequest,
    ResultadoWorker,
)
from app.services.lotes import GestorLotes, Lote
from app.services.claves import Llavero, nueva_clave
from app.services.registro import (
    CONTENIDOS,
    GestorRegistros,
    Job,
    LoteRegistroRequest,
    OrigenRequest,
    catalogo_agencias,
)
from app.services.shalom_client import ShalomClient, ShalomError

logging.basicConfig(
    level=getattr(logging, settings.log_level, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("app")
PANEL = Path(__file__).parent / "static" / "panel.html"


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.cliente = ShalomClient()
    app.state.lotes = GestorLotes(app.state.cliente)
    app.state.registros = GestorRegistros(app.state.cliente.worker)
    log.info("API iniciada (modo=%s)", settings.modo_conexion)
    yield
    await app.state.cliente.cerrar()


app = FastAPI(
    title=settings.app_nombre,
    version=settings.version,
    description=(
        "API gratuita para rastrear envíos de Shalom Perú. Usa curl_cffi como método "
        "principal y Playwright headless como respaldo. Sin servicios de pago."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def cliente(request: Request) -> ShalomClient:
    return request.app.state.cliente


llavero = Llavero(settings.api_key, settings.api_keys)


def requiere(permiso: str):
    """Dependencia: exige una llave con ese permiso (X-API-Key o Authorization: Bearer).
    Sin ninguna llave configurada, la API queda abierta como antes."""
    async def _dep(request: Request, x_api_key: str | None = Header(default=None),
                   authorization: str | None = Header(default=None)) -> None:
        if not llavero.activo:
            return
        valor = x_api_key or (authorization[7:].strip() if (authorization or "").lower().startswith("bearer ") else None)
        c = llavero.autenticar(valor)
        if c is None:
            raise HTTPException(status_code=401, detail="X-API-Key inválida o ausente")
        if not c.puede(permiso):
            raise HTTPException(status_code=403, detail=f"Esta llave no tiene permiso «{permiso}»")
        espera = llavero.limitar(c)
        if espera:
            raise HTTPException(status_code=429, detail=f"Límite de {c.limite_min} consultas por minuto",
                                headers={"Retry-After": str(espera)})
        request.state.cliente_api = c.nombre
    return _dep


verificar_api_key = requiere("admin")  # compatibilidad: endpoints de administración


async def verificar_worker(x_worker_key: str | None = Header(default=None)) -> None:
    if not settings.worker_key:
        raise HTTPException(status_code=503, detail="WORKER_KEY no está configurada en el servidor")
    if not secrets.compare_digest(x_worker_key or "", settings.worker_key):
        raise HTTPException(status_code=401, detail="Clave de worker inválida")


@app.middleware("http")
async def cabeceras_seguras(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.url.path == "/panel":
        resp.headers.setdefault("X-Frame-Options", "DENY")
    return resp


@app.exception_handler(ShalomError)
async def manejar_shalom(_: Request, exc: ShalomError):
    return JSONResponse(
        status_code=exc.status_code,
        content=ErrorResponse(error=exc.mensaje, detalle=exc.detalle).model_dump(),
    )


@app.exception_handler(HTTPException)
async def manejar_http(_: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code, content=ErrorResponse(error=str(exc.detail)).model_dump()
    )


@app.exception_handler(Exception)
async def manejar_general(_: Request, exc: Exception):
    log.exception("Error no controlado")
    return JSONResponse(
        status_code=500,
        content=ErrorResponse(error="Error interno", detalle=type(exc).__name__).model_dump(),
    )


@app.get("/", tags=["Sistema"])
async def raiz():
    return {"servicio": settings.app_nombre, "version": settings.version, "docs": "/docs",
            "panel": "/panel"}


@app.get("/panel", include_in_schema=False)
async def panel():
    return FileResponse(PANEL, media_type="text/html", headers={"Cache-Control": "no-store"})


@app.get("/api/v1/estado", tags=["Diagnóstico"], dependencies=[Depends(verificar_api_key)])
async def estado(c: ShalomClient = Depends(cliente)):
    """Configuración efectiva (sin secretos), contadores y últimas 50 consultas."""
    return c.estado()


@app.get("/health", tags=["Sistema"])
async def health():
    return {"status": "ok"}


@app.post(
    "/api/v1/rastreo",
    response_model=RastreoResponse,
    responses={404: {"model": ErrorResponse}, 502: {"model": ErrorResponse},
               503: {"model": ErrorResponse}},
    tags=["Rastreo"],
    dependencies=[Depends(requiere("rastreo"))],
)
async def rastreo(datos: RastreoRequest, c: ShalomClient = Depends(cliente)):
    resultado = await c.rastrear(datos.numero_orden, datos.codigo)
    return RastreoResponse(**resultado)


@app.get(
    "/api/v1/rastreo",
    response_model=RastreoResponse,
    responses={404: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
    tags=["Rastreo"],
    dependencies=[Depends(requiere("rastreo"))],
)
async def rastreo_get(numero_orden: str = Query(..., min_length=1, max_length=30),
                      codigo: str = Query(..., min_length=1, max_length=30),
                      c: ShalomClient = Depends(cliente)):
    """Igual que el POST, pensado para integraciones simples (Shopify Flow, Zapier, Make…)."""
    datos = RastreoRequest(numero_orden=numero_orden, codigo=codigo)
    return RastreoResponse(**await c.rastrear(datos.numero_orden, datos.codigo))


@app.get("/api/v1/claves", tags=["Sistema"], dependencies=[Depends(verificar_api_key)])
async def ver_claves():
    """Llaves configuradas (enmascaradas) con su uso. Se definen en la variable API_KEYS de Render."""
    return {"activo": llavero.activo, "claves": llavero.estado(), "avisos": llavero.errores}


@app.get("/api/v1/claves/nueva", tags=["Sistema"], dependencies=[Depends(verificar_api_key)])
async def generar_clave():
    """Genera un secreto aleatorio para pegarlo en API_KEYS (no queda guardado en el servidor)."""
    return {"clave": nueva_clave(),
            "ejemplo_API_KEYS": "shopify:<clave>:rastreo:60;tienda2:<clave>:rastreo,registro:30"}


@app.get(
    "/api/v1/debug-conexion",
    response_model=DebugConexionResponse,
    tags=["Diagnóstico"],
    dependencies=[Depends(verificar_api_key)],
)
async def debug_conexion(
    navegador: bool = Query(False, description="Abrir también Chromium (más lento, ~20 s)"),
    probar_api: bool = Query(False, description="Hacer un POST de prueba al endpoint de búsqueda"),
    c: ShalomClient = Depends(cliente),
):
    return await c.debug_conexion(navegador=navegador, probar_api=probar_api)


@app.delete("/api/v1/cache", tags=["Sistema"], dependencies=[Depends(verificar_api_key)])
async def limpiar_cache(c: ShalomClient = Depends(cliente)):
    await c.cerrar()
    return {"ok": True, "mensaje": "Caché vaciada"}


@app.get("/api/v1/worker/tarea", tags=["Worker"], dependencies=[Depends(verificar_worker)])
async def worker_tarea(
    espera: int = Query(25, ge=0, le=50, description="Segundos de long-polling"),
    x_worker_info: str | None = Header(default=None),
    c: ShalomClient = Depends(cliente),
):
    """El teléfono pide la próxima búsqueda. 204 si no hay tareas."""
    tarea = await c.worker.siguiente(espera, x_worker_info)
    if tarea is None:
        return Response(status_code=204)
    return tarea


@app.post("/api/v1/worker/resultado", tags=["Worker"], dependencies=[Depends(verificar_worker)])
async def worker_resultado(r: ResultadoWorker, c: ShalomClient = Depends(cliente)):
    """El teléfono entrega los datos crudos capturados en el navegador."""
    aceptado = c.worker.resultado(r.id, r.model_dump())
    return {"ok": True, "aceptado": aceptado}


@app.get("/api/v1/worker/ultimo-crudo", tags=["Worker"], dependencies=[Depends(verificar_api_key)])
async def worker_ultimo_crudo(c: ShalomClient = Depends(cliente)):
    """Datos sin procesar de la última búsqueda del teléfono (para ajustar el normalizador)."""
    if not c.worker.ultimo_crudo:
        raise HTTPException(status_code=404, detail="Aún no hay datos del teléfono desde el último reinicio")
    return c.worker.ultimo_crudo


# ---------------------------------------------------------------- rastreo masivo
def gestor(request: Request) -> GestorLotes:
    return request.app.state.lotes


def lote_o_404(lote_id: str, g: GestorLotes = Depends(gestor)) -> Lote:
    lote = g.obtener(lote_id)
    if lote is None:
        raise HTTPException(status_code=404, detail="Lote no encontrado (¿se reinició el servidor?)")
    return lote


@app.post("/api/v1/lotes", tags=["Rastreo masivo"], dependencies=[Depends(requiere("rastreo"))])
async def crear_lote(datos: LoteRequest, g: GestorLotes = Depends(gestor)):
    """Crea un lote y lo procesa en segundo plano, una orden a la vez."""
    if len(datos.items) > settings.lote_max_items:
        raise HTTPException(status_code=422, detail=f"Máximo {settings.lote_max_items} órdenes por lote")
    lote = g.crear([i.model_dump() for i in datos.items], repetir_h=datos.repetir_cada_horas)
    return g.resumen(lote)


@app.get("/api/v1/lotes", tags=["Rastreo masivo"], dependencies=[Depends(requiere("rastreo"))])
async def listar_lotes(g: GestorLotes = Depends(gestor)):
    return g.listar()


@app.get("/api/v1/lotes/{lote_id}", tags=["Rastreo masivo"], dependencies=[Depends(requiere("rastreo"))])
async def ver_lote(lote: Lote = Depends(lote_o_404), g: GestorLotes = Depends(gestor)):
    return g.resumen(lote)


@app.post("/api/v1/lotes/{lote_id}/{accion}", tags=["Rastreo masivo"],
          dependencies=[Depends(requiere("rastreo"))])
async def accion_lote(accion: str, lote: Lote = Depends(lote_o_404), g: GestorLotes = Depends(gestor)):
    """accion: pausar | reanudar | cancelar"""
    if accion == "pausar":
        g.pausar(lote)
    elif accion == "reanudar":
        g.reanudar(lote)
    elif accion == "cancelar":
        g.cancelar(lote)
    else:
        raise HTTPException(status_code=404, detail="Acción no válida")
    return g.resumen(lote)


@app.get("/api/v1/lotes/{lote_id}/csv", tags=["Rastreo masivo"], dependencies=[Depends(requiere("rastreo"))])
async def csv_lote(lote: Lote = Depends(lote_o_404), g: GestorLotes = Depends(gestor)):
    return Response(
        content=g.csv(lote).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="rastreo-masivo-{lote.id}.csv"'},
    )


# ---------------------------------------------------------------- registro de envíos
def gestor_reg(request: Request) -> GestorRegistros:
    return request.app.state.registros


def job_o_404(job_id: str, g: GestorRegistros = Depends(gestor_reg)) -> Job:
    job = g.obtener(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Registro no encontrado (¿se reinició el servidor?)")
    return job


@app.get("/api/v1/agencias", tags=["Registro"], dependencies=[Depends(requiere("registro"))])
async def agencias(buscar: str = "", limite: int = Query(20, ge=1, le=700)):
    return {"agencias": catalogo_agencias(buscar, limite)}


@app.get("/api/v1/contenidos", tags=["Registro"], dependencies=[Depends(requiere("registro"))])
async def contenidos():
    return {"contenidos": CONTENIDOS}


@app.get("/api/v1/registro/config", tags=["Registro"], dependencies=[Depends(requiere("registro"))])
async def registro_config(g: GestorRegistros = Depends(gestor_reg)):
    return {"registro_real_habilitado": settings.registro_real, "url_registro": settings.registro_url, "clic": settings.registro_clic, "requiere_api_key_para_real": not bool(settings.api_key),
            "pausa_s": settings.registro_pausa_s, "max_items": settings.registro_max_items,
            **g.ver_origen()}


@app.post("/api/v1/origen", tags=["Registro"], dependencies=[Depends(requiere("registro"))])
async def fijar_origen(datos: OrigenRequest, g: GestorRegistros = Depends(gestor_reg)):
    try:
        g.fijar_origen(datos.origen)
    except ValueError:
        raise HTTPException(status_code=422, detail="Esa agencia no está en el catálogo (GET /api/v1/agencias?buscar=…).")
    return g.ver_origen()


@app.post("/api/v1/registros/validar", tags=["Registro"], dependencies=[Depends(requiere("registro"))])
async def validar_registros(datos: LoteRegistroRequest, g: GestorRegistros = Depends(gestor_reg)):
    return {"problemas": g.validar(datos.registros)}


@app.post("/api/v1/registros", tags=["Registro"], dependencies=[Depends(requiere("registro"))])
async def crear_registros(datos: LoteRegistroRequest, g: GestorRegistros = Depends(gestor_reg)):
    if len(datos.registros) > settings.registro_max_items:
        raise HTTPException(status_code=422, detail=f"Máximo {settings.registro_max_items} registros por lote")
    problemas = g.validar(datos.registros)
    if problemas:
        return JSONResponse(status_code=422, content=ErrorResponse(
            error="Hay datos que no están en el catálogo de Shalom.", detalle=problemas).model_dump())
    try:
        job, duplicados = g.crear(datos)
    except PermissionError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except FileExistsError as e:
        return JSONResponse(status_code=409, content=ErrorResponse(
            error="Todos esos envíos ya se registraron hoy.", detalle=e.args[0]).model_dump())
    return {**g.resumen(job), "duplicados": duplicados}


@app.get("/api/v1/registros", tags=["Registro"], dependencies=[Depends(requiere("registro"))])
async def listar_registros(g: GestorRegistros = Depends(gestor_reg)):
    return [g.resumen(j, con_items=False) for j in reversed(g.jobs.values())]


@app.get("/api/v1/registros/inspeccionar", tags=["Registro"], dependencies=[Depends(verificar_api_key)])
async def inspeccionar_formulario(url: str | None = Query(None, max_length=300), clic: str | None = Query(None, max_length=200), g: GestorRegistros = Depends(gestor_reg)):
    if url and not re.match(r"^https://([a-z0-9-]+\.)*shalom\.(pe|com\.pe)(/|$)", url):
        raise HTTPException(status_code=422, detail="Solo se permiten direcciones de shalom.pe o shalom.com.pe")
    """El teléfono abre el formulario de registro y devuelve sus campos (para mapearlos)."""
    try:
        return await g.inspeccionar(url, clic)
    except ConnectionError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="El teléfono no respondió a tiempo.")


@app.get("/api/v1/registros/{job_id}", tags=["Registro"], dependencies=[Depends(requiere("registro"))])
async def ver_registro(job: Job = Depends(job_o_404), g: GestorRegistros = Depends(gestor_reg)):
    return g.resumen(job)


@app.post("/api/v1/registros/{job_id}/{accion}", tags=["Registro"], dependencies=[Depends(requiere("registro"))])
async def accion_registro(accion: str, job: Job = Depends(job_o_404), g: GestorRegistros = Depends(gestor_reg)):
    if accion == "pausar":
        g.pausar(job)
    elif accion == "reanudar":
        g.reanudar(job)
    elif accion == "cancelar":
        g.cancelar(job)
    else:
        raise HTTPException(status_code=404, detail="Acción no válida")
    return g.resumen(job)


@app.get("/api/v1/registros/{job_id}/csv", tags=["Registro"], dependencies=[Depends(requiere("registro"))])
async def csv_registro(job: Job = Depends(job_o_404), g: GestorRegistros = Depends(gestor_reg)):
    return Response(
        content=g.csv(job).encode("utf-8"), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="registros-{job.id}.csv"'})
