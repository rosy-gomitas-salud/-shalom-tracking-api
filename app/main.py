"""Endpoints FastAPI, CORS, manejo de errores y healthcheck."""

from __future__ import annotations

import asyncio
import re
import logging
import hashlib
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.openapi.docs import get_swagger_ui_html

from app.config import settings
from app.services.database import Database
from app.schemas import (
    DebugConexionResponse,
    ErrorResponse,
    RastreoRequest,
    RastreoResponse,
    LoteRequest,
    ResultadoWorker,
)
from app.services.lotes import GestorLotes, Lote
from app.services.claves import Clave, Llavero, nueva_clave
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
    app.state.database = Database(settings.database_url) if settings.database_url else None
    if app.state.database:
        await app.state.database.open()
    app.state.cliente = ShalomClient()
    app.state.lotes = GestorLotes(app.state.cliente)
    app.state.registros = GestorRegistros(app.state.cliente.worker)
    log.info("API iniciada (modo=%s)", settings.modo_conexion)
    yield
    await app.state.cliente.cerrar()
    if app.state.database:
        await app.state.database.close()


app = FastAPI(
    docs_url=None,
    redoc_url=None,
    title=settings.app_nombre,
    version=settings.version,
    description=(
        "API REST para rastrear envíos de Shalom Perú. Utiliza conexión HTTP y navegador automatizado como respaldo."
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
        valor = x_api_key or (authorization[7:].strip() if (authorization or "").lower().startswith("bearer ") else None)
        db = getattr(request.app.state, "database", None)
        if valor and db:
            registro = await db.authenticate_api_user(hashlib.sha256(valor.encode()).hexdigest())
            if registro:
                c = Clave(registro["username"], valor, set(registro["permissions"]), int(registro["rate_limit"]))
                if not c.puede(permiso):
                    raise HTTPException(status_code=403, detail=f"Esta llave no tiene permiso «{permiso}»")
                espera = llavero.limitar(c)
                if espera:
                    raise HTTPException(status_code=429, detail=f"Límite de {c.limite_min} consultas por minuto",
                                        headers={"Retry-After": str(espera)})
                request.state.cliente_api = c.nombre
                request.state.permisos_api = set(c.permisos)
                return
        if not llavero.activo:
            if db and await db.api_users_exist():
                raise HTTPException(status_code=401, detail="KEY inválida, vencida o desactivada")
            request.state.cliente_api = "maestra"
            request.state.permisos_api = {"admin"}
            return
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
        request.state.permisos_api = set(c.permisos)
    return _dep


verificar_api_key = requiere("admin")  # compatibilidad: endpoints de administración


async def verificar_worker(x_worker_key: str | None = Header(default=None)) -> None:
    if not settings.worker_key:
        raise HTTPException(status_code=503, detail="WORKER_KEY no está configurada en el servidor")
    if not secrets.compare_digest(x_worker_key or "", settings.worker_key):
        raise HTTPException(status_code=401, detail="Clave de worker inválida")


@app.middleware("http")
async def cabeceras_seguras(request: Request, call_next):
    inicio = asyncio.get_running_loop().time()
    resp = await call_next(request)
    db = getattr(request.app.state, "database", None)
    if db:
        await db.audit(getattr(request.state, "cliente_api", None), request.method, request.url.path,
                       resp.status_code, int((asyncio.get_running_loop().time() - inicio) * 1000))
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


@app.get("/docs", include_in_schema=False)
async def documentacion():
    pagina = get_swagger_ui_html(
        openapi_url=app.openapi_url,
        title="Shalom Tracking API · Documentación técnica",
        swagger_ui_parameters={
            "docExpansion": "none",
            "filter": True,
            "displayRequestDuration": True,
            "persistAuthorization": True,
            "defaultModelsExpandDepth": -1,
            "operationsSorter": "alpha",
            "tagsSorter": "alpha",
        },
    )
    html = pagina.body.decode("utf-8")
    estilos = """
    <style>
      :root { --rojo:#b5122b; --rojo-oscuro:#850d20; --tinta:#202938; --fondo:#f5f6f8; }
      html { background:var(--fondo); }
      body { margin:0; background:var(--fondo); color:var(--tinta); font-family:Inter,system-ui,-apple-system,Segoe UI,sans-serif; }
      .swagger-ui { max-width:1180px; margin:0 auto; padding:0 22px 48px; }
      .swagger-ui .topbar { background:linear-gradient(115deg,var(--rojo-oscuro),var(--rojo)); padding:17px 0; box-shadow:0 5px 18px #650d1c22; }
      .swagger-ui .topbar .wrapper { max-width:1180px; padding:0 22px; }
      .swagger-ui .topbar-wrapper { display:flex; align-items:center; }
      .swagger-ui .topbar-wrapper:after { content:"DOCUMENTACIÓN TÉCNICA · PERÚ"; color:#fff; font-size:12px; font-weight:700; letter-spacing:1.5px; margin-left:18px; opacity:.9; }
      .swagger-ui .topbar a { display:none; }
      .swagger-ui .info { margin:34px 0 26px; padding:28px 30px; background:#fff; border:1px solid #e7e8ec; border-left:6px solid var(--rojo); border-radius:16px; box-shadow:0 8px 28px #1822300a; }
      .swagger-ui .info .title { color:var(--tinta); font-size:30px; font-weight:800; }
      .swagger-ui .info .title small { background:var(--rojo)!important; color:#fff!important; border:0!important; border-radius:6px; }
      .swagger-ui .info p, .swagger-ui .info li { color:#596273; font-size:15px; }
      .swagger-ui .scheme-container { margin:18px 0 24px; padding:16px 20px; background:#fff; border:1px solid #e7e8ec; border-radius:12px; box-shadow:none; }
      .swagger-ui .opblock-tag { margin:24px 0 12px; padding:13px 16px; color:var(--tinta); background:#fff; border:1px solid #e5e7eb; border-left:5px solid var(--rojo); border-radius:10px; font-size:19px; font-weight:750; }
      .swagger-ui .opblock { margin:0 0 12px; border-radius:11px; overflow:hidden; box-shadow:0 3px 12px #1720330b; }
      .swagger-ui .opblock .opblock-summary { padding:9px 12px; }
      .swagger-ui .opblock .opblock-summary-method { min-width:86px; border-radius:7px; font-weight:800; }
      .swagger-ui .opblock.opblock-get { border-color:#c9d5e5; background:#f6f8fb; }
      .swagger-ui .opblock.opblock-get .opblock-summary-method { background:#526b8c; }
      .swagger-ui .opblock.opblock-post { border-color:#dcaab3; background:#fff7f8; }
      .swagger-ui .opblock.opblock-post .opblock-summary-method { background:var(--rojo); }
      .swagger-ui .opblock.opblock-put { border-color:#d9b98b; background:#fffaf2; }
      .swagger-ui .opblock.opblock-put .opblock-summary-method { background:#a66b1e; }
      .swagger-ui .opblock.opblock-delete { border-color:#dcaab3; background:#fff7f8; }
      .swagger-ui .opblock.opblock-delete .opblock-summary-method { background:var(--rojo-oscuro); }
      .swagger-ui .btn.execute { background:var(--rojo); border-color:var(--rojo); color:white; border-radius:7px; }
      .swagger-ui .btn.execute:hover { background:var(--rojo-oscuro); }
      .swagger-ui .btn.authorize { color:var(--rojo); border-color:var(--rojo); border-radius:7px; }
      .swagger-ui .btn.authorize svg { fill:var(--rojo); }
      .swagger-ui input, .swagger-ui select, .swagger-ui textarea { border-radius:7px; }
      .swagger-ui section.models { border:1px solid #e5e7eb; border-radius:10px; background:#fff; }
      @media(max-width:600px) {
        .swagger-ui { padding:0 12px 30px; }
        .swagger-ui .info { padding:20px 17px; margin-top:18px; }
        .swagger-ui .info .title { font-size:23px; }
        .swagger-ui .topbar-wrapper:after { font-size:9px; letter-spacing:.8px; margin-left:10px; }
        .swagger-ui .opblock .opblock-summary { padding:8px; }
        .swagger-ui .opblock .opblock-summary-method { min-width:66px; }
      }
    </style>
    """
    html = html.replace("</head>", estilos + "</head>")
    return HTMLResponse(html, headers={"Cache-Control":"no-store"})

@app.get("/", tags=["Sistema"])
async def raiz():
    return {"servicio": settings.app_nombre, "version": settings.version, "docs": "/docs",
            "panel": "/panel"}


@app.get("/panel", include_in_schema=False)
async def panel():
    return FileResponse(PANEL, media_type="text/html", headers={"Cache-Control": "no-store"})


@app.get("/documentacion", include_in_schema=False)
async def documentacion_clientes():
    """Guía pública para compartir con clientes; no expone funciones de administración."""
    return FileResponse(PANEL.with_name("docs.html"), media_type="text/html",
                        headers={"X-Frame-Options": "DENY"})


@app.get("/api/v1/estado", tags=["Diagnóstico"], dependencies=[Depends(verificar_api_key)])
async def estado(c: ShalomClient = Depends(cliente)):
    """Configuración efectiva (sin secretos), contadores y últimas 50 consultas."""
    return c.estado()


@app.get("/health", tags=["Sistema"])
async def health():
    return {"status": "ok"}


@app.get("/readyz", tags=["Sistema"])
async def readyz(request: Request):
    """Readiness: comprueba que la base de datos configurada responde."""
    db = getattr(request.app.state, "database", None)
    if not db:
        return JSONResponse(status_code=503, content={"status": "not_ready", "database": "DATABASE_URL no configurada"})
    try:
        await db.ping()
        return {"status": "ready", "database": "ok"}
    except Exception:
        return JSONResponse(status_code=503, content={"status": "not_ready", "database": "unavailable"})


@app.get("/api/v1/auditoria", tags=["Administración"], dependencies=[Depends(verificar_api_key)])
async def auditoria(request: Request, limite: int = Query(100, ge=1, le=500)):
    db = getattr(request.app.state, "database", None)
    if not db:
        raise HTTPException(status_code=503, detail="Persistencia no configurada")
    return {"eventos": await db.recent_audit(limite)}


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
async def ver_claves(request: Request):
    """Usuarios y licencias persistentes; las llaves se muestran enmascaradas."""
    db = getattr(request.app.state, "database", None)
    if not db:
        raise HTTPException(status_code=503, detail="Configura DATABASE_URL para administrar licencias")
    return {"usuarios": await db.list_api_users(), "claves_estaticas": llavero.estado(), "avisos": llavero.errores}


class NuevaClaveRequest(BaseModel):
    nombre_negocio: str = Field(..., min_length=2, max_length=80)
    limite_por_minuto: int = Field(default=60, ge=1, le=600)
    duracion: str = Field(default="1_mes")


class RenovarLicenciaRequest(BaseModel):
    duracion: str = Field(...)


class EstadoLicenciaRequest(BaseModel):
    activa: bool


DURACIONES_DIAS = {
    "1_dia": 1, "5_dias": 5, "1_mes": 30,
    "3_meses": 90, "6_meses": 180, "1_ano": 365,
}


@app.post("/api/v1/claves/nueva", tags=["Sistema"], dependencies=[Depends(verificar_api_key)])
async def generar_clave(datos: NuevaClaveRequest, request: Request):
    """Crea un usuario con KEY y licencia guardadas en PostgreSQL."""
    nombre = re.sub(r"[^a-zA-Z0-9_-]+", "-", datos.nombre_negocio.strip()).strip("-_").lower()
    if not nombre:
        raise HTTPException(status_code=422, detail="Escribe un nombre de usuario válido.")
    dias = DURACIONES_DIAS.get(datos.duracion)
    if not dias:
        raise HTTPException(status_code=422, detail="Duración no válida.")
    if not llavero.activo:
        raise HTTPException(status_code=503, detail="Configura API_KEY maestra en Render antes de crear usuarios, para conservar el acceso de administración.")
    db = getattr(request.app.state, "database", None)
    if not db:
        raise HTTPException(status_code=503, detail="Configura DATABASE_URL para guardar usuarios y licencias")
    clave = nueva_clave()
    usuario = await db.create_api_user(nombre, hashlib.sha256(clave.encode()).hexdigest(), dias,
                                       datos.limite_por_minuto)
    return {"key": clave, "usuario": usuario, "duracion_dias": dias}


@app.post("/api/v1/claves/{usuario_id}/renovar", tags=["Sistema"],
          dependencies=[Depends(verificar_api_key)])
async def renovar_licencia(usuario_id: int, datos: RenovarLicenciaRequest, request: Request):
    dias = DURACIONES_DIAS.get(datos.duracion)
    if not dias:
        raise HTTPException(status_code=422, detail="Duración no válida.")
    db = getattr(request.app.state, "database", None)
    if not db:
        raise HTTPException(status_code=503, detail="Persistencia no configurada")
    if not await db.update_api_user(usuario_id, days=dias):
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    return {"ok": True, "mensaje": "Licencia renovada", "duracion_dias": dias}


@app.patch("/api/v1/claves/{usuario_id}/estado", tags=["Sistema"],
           dependencies=[Depends(verificar_api_key)])
async def cambiar_estado_licencia(usuario_id: int, datos: EstadoLicenciaRequest, request: Request):
    db = getattr(request.app.state, "database", None)
    if not db:
        raise HTTPException(status_code=503, detail="Persistencia no configurada")
    if not await db.update_api_user(usuario_id, active=datos.activa):
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    return {"ok": True, "activa": datos.activa}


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


def lote_o_404(lote_id: str, request: Request, g: GestorLotes = Depends(gestor)) -> Lote:
    lote = g.obtener(lote_id)
    if lote is None:
        raise HTTPException(status_code=404, detail="Lote no encontrado (¿se reinició el servidor?)")
    permisos = getattr(request.state, "permisos_api", set())
    propietario = getattr(lote, "cliente_api", None)
    if "admin" not in permisos and propietario != getattr(request.state, "cliente_api", None):
        raise HTTPException(status_code=404, detail="Lote no encontrado para esta llave.")
    return lote


@app.post("/api/v1/lotes", tags=["Rastreo masivo"], dependencies=[Depends(requiere("rastreo"))])
async def crear_lote(datos: LoteRequest, request: Request, g: GestorLotes = Depends(gestor)):
    """Crea un lote y lo procesa en segundo plano, una orden a la vez."""
    if len(datos.items) > settings.lote_max_items:
        raise HTTPException(status_code=422, detail=f"Máximo {settings.lote_max_items} órdenes por lote")
    lote = g.crear([i.model_dump() for i in datos.items], repetir_h=datos.repetir_cada_horas)
    lote.cliente_api = getattr(request.state, "cliente_api", "maestra")
    return g.resumen(lote)


@app.get("/api/v1/lotes", tags=["Rastreo masivo"], dependencies=[Depends(requiere("rastreo"))])
async def listar_lotes(request: Request, g: GestorLotes = Depends(gestor)):
    permisos = getattr(request.state, "permisos_api", set())
    if "admin" in permisos:
        return g.listar()
    nombre = getattr(request.state, "cliente_api", "")
    return [g.resumen(l, con_items=False) for l in reversed(g.lotes.values()) if getattr(l, "cliente_api", None) == nombre]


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



@app.get("/api/v1/cliente/lotes", tags=["Portal de cliente"], dependencies=[Depends(requiere("rastreo"))])
async def cliente_lotes(request: Request, g: GestorLotes = Depends(gestor)):
    nombre = getattr(request.state, "cliente_api", "")
    permisos = getattr(request.state, "permisos_api", set())
    lotes = list(g.lotes.values())
    if "admin" not in permisos:
        lotes = [l for l in lotes if getattr(l, "cliente_api", None) == nombre]
    return {"negocio": nombre, "lotes": [g.resumen(l, con_items=True) for l in reversed(lotes)]}


@app.get("/portal-cliente", response_class=HTMLResponse, include_in_schema=False)
async def portal_cliente():
    return HTMLResponse("""<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Portal de cliente · Shalom API</title><style>
body{font:15px system-ui;background:#f3f6fb;color:#172238;margin:0;padding:22px}main{max-width:1000px;margin:auto}.card{background:white;border:1px solid #dce3ed;border-radius:14px;padding:18px;margin:14px 0}input,button{font:inherit;padding:11px;border:1px solid #cbd5e1;border-radius:8px}input{width:100%;box-sizing:border-box;margin:8px 0}button{cursor:pointer;background:#2359d5;color:white}.muted{color:#64748b;font-size:13px}.grid{display:flex;gap:10px;flex-wrap:wrap}.stat{background:#f5f7fb;padding:12px;border-radius:9px;min-width:120px}table{width:100%;border-collapse:collapse;font-size:13px}td,th{text-align:left;padding:9px;border-bottom:1px solid #e2e8f0}.error{color:#b42335}.good{color:#18734a}details{margin:12px 0;padding:12px;background:#f8fafc;border-radius:8px;overflow:auto}
</style></head><body><main><h1>Portal de seguimiento del negocio</h1><p class="muted">Inicia sesión con la llave API que recibiste junto con la documentación. Solo verás los lotes de tu negocio.</p>
<section class="card" id="login"><label>Llave API</label><input id="key" type="password" autocomplete="off" placeholder="Pega aquí tu llave"><button id="enter">Iniciar sesión</button><p id="msg" class="muted"></p></section>
<section id="dash" hidden><div class="card"><div style="display:flex;justify-content:space-between;gap:12px;align-items:center"><h2 id="business">Mis órdenes</h2><button id="out">Cerrar sesión</button></div><div class="grid" id="stats"></div><p id="status" class="muted"></p></div><div class="card"><h2>Órdenes y resultados</h2><div id="lots"></div></div></section></main>
<script>
const $=id=>document.getElementById(id);let key='',timer=null;
async function api(path){const r=await fetch(path,{headers:{'X-API-Key':key},cache:'no-store'});const d=await r.json();if(!r.ok)throw Error(d.error||d.detail||'No se pudo consultar.');return d}
function esc(v){return String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
async function load(){const d=await api('/api/v1/cliente/lotes'),lots=d.lotes||[];const sums=lots.reduce((a,l)=>{a.total+=l.total||0;a.ok+=l.listos||0;a.err+=l.errores||0;a.pending+=l.pendientes||0;return a},{total:0,ok:0,err:0,pending:0});$('business').textContent=d.negocio||'Mis órdenes';$('stats').innerHTML=[['Órdenes consultadas',sums.total],['Satisfechas',sums.ok],['Posibles errores',sums.err],['Pendientes',sums.pending]].map(x=>'<div class="stat"><b>'+x[1]+'</b><div>'+x[0]+'</div></div>').join('');$('lots').innerHTML=lots.length?lots.map(l=>'<details><summary>Lote '+esc(l.id)+' · '+esc(l.estado)+' · '+l.listos+' correctas · '+l.errores+' errores</summary><table><thead><tr><th>Orden</th><th>Estado</th><th>Resultado Shalom</th><th>Error</th></tr></thead><tbody>'+((l.items||[]).map(i=>'<tr><td>'+esc(i.numero_orden)+'</td><td>'+esc(i.estado)+'</td><td>'+esc(i.resultado?.estado_actual||'—')+'</td><td class="error">'+esc(i.error||'—')+'</td></tr>').join(''))+'</tbody></table></details>').join(''):'<p class="muted">Todavía no tienes órdenes consultadas.</p>';$('status').textContent='Actualizado: '+new Date().toLocaleString('es-PE')}
$('enter').onclick=async()=>{key=$('key').value.trim();try{await load();$('key').value='';$('login').hidden=true;$('dash').hidden=false;timer=setInterval(()=>{if(!document.hidden)load().catch(e=>$('status').textContent=e.message)},10000)}catch(e){key='';$('msg').textContent=e.message}};
$('out').onclick=()=>{key='';clearInterval(timer);$('dash').hidden=true;$('login').hidden=false;$('msg').textContent='Sesión cerrada.'};
</script></body></html>""", headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})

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
