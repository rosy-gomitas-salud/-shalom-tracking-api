"""Endpoints FastAPI, CORS, manejo de errores y healthcheck."""

from __future__ import annotations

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
    ResultadoWorker,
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


async def verificar_api_key(x_api_key: str | None = Header(default=None)) -> None:
    if settings.api_key and x_api_key != settings.api_key:
        raise HTTPException(status_code=401, detail="X-API-Key inválida o ausente")


async def verificar_worker(x_worker_key: str | None = Header(default=None)) -> None:
    if not settings.worker_key:
        raise HTTPException(status_code=503, detail="WORKER_KEY no está configurada en el servidor")
    if not secrets.compare_digest(x_worker_key or "", settings.worker_key):
        raise HTTPException(status_code=401, detail="Clave de worker inválida")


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
    dependencies=[Depends(verificar_api_key)],
)
async def rastreo(datos: RastreoRequest, c: ShalomClient = Depends(cliente)):
    resultado = await c.rastrear(datos.numero_orden, datos.codigo)
    return RastreoResponse(**resultado)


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
