import hashlib
import hmac
import json
from typing import Any, Optional
from fastapi import FastAPI, HTTPException, Query, Security, Depends, Response
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, SecretStr, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from cachetools import TTLCache
from services.shalom import consultar_guia_shalom, ShalomClientError
from services.captcha import CaptchaSolverError

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    API_SECRET_KEY: Optional[SecretStr] = None
    SHALOM_API_URL: Optional[str] = None
    SHALOM_API_TOKEN: Optional[SecretStr] = None

settings = Settings()
app = FastAPI(title="API Rastreo Shalom", version="1.0.1")
cache_envios = TTLCache(maxsize=1000, ttl=900)
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

async def verificar_api_key(api_key: Optional[str] = Security(api_key_header)):
    secret = settings.API_SECRET_KEY.get_secret_value() if settings.API_SECRET_KEY else ""
    if not secret:
        raise HTTPException(503, "API_SECRET_KEY no configurada")
    if not api_key or not hmac.compare_digest(api_key.encode(), secret.encode()):
        raise HTTPException(401, "API Key inválida o ausente")

class RastreoResponse(BaseModel):
    fuente: str
    orden: str
    codigo: str
    estado_encontrado: bool
    datos_envio: dict[str, Any]

class RastreoRequest(BaseModel):
    orden: str = Field(min_length=4, max_length=100)
    codigo: str = Field(min_length=2, max_length=100)
    forzar_actualizacion: bool = False

    @field_validator("orden", "codigo", mode="before")
    @classmethod
    def normalizar(cls, value):
        return value.strip() if isinstance(value, str) else value

@app.get("/health")
async def health_check():
    return {"status": "ok"}

@app.get("/ready", dependencies=[Depends(verificar_api_key)])
async def readiness(response: Response):
    ready = bool(settings.SHALOM_API_URL)
    response.status_code = 200 if ready else 503
    return {"configurado": ready, "conexion_real_verificada": False}

async def ejecutar_rastreo(req: RastreoRequest) -> RastreoResponse:
    cache_key = hashlib.sha256(json.dumps([req.orden, req.codigo]).encode()).hexdigest()
    if not req.forzar_actualizacion:
        cached = cache_envios.get(cache_key)
        if cached is not None:
            return RastreoResponse(fuente="cache", **cached)
    try:
        resultado = await consultar_guia_shalom(req.orden, req.codigo, settings)
    except (CaptchaSolverError, ShalomClientError) as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    cache_envios[cache_key] = resultado
    return RastreoResponse(fuente="en_vivo", **resultado)

@app.get("/api/v1/rastreo", response_model=RastreoResponse, dependencies=[Depends(verificar_api_key)])
async def rastrear_paquete(response: Response, orden: str = Query(..., min_length=4, max_length=100), codigo: str = Query(..., min_length=2, max_length=100), forzar_actualizacion: bool = Query(False)):
    response.headers["Cache-Control"] = "no-store"
    if len(orden.strip()) < 4 or len(codigo.strip()) < 2:
        raise HTTPException(422, "Orden o código inválidos")
    return await ejecutar_rastreo(RastreoRequest(orden=orden, codigo=codigo, forzar_actualizacion=forzar_actualizacion))

@app.post("/api/v1/rastreo", response_model=RastreoResponse, dependencies=[Depends(verificar_api_key)])
async def rastrear_paquete_post(req: RastreoRequest, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await ejecutar_rastreo(req)


@app.get("/")
@app.head("/", include_in_schema=False)
def home():
    return {
        "estado": "en línea",
        "servicio": "API Rastreo Shalom",
        "docs": "/docs"
    }


class ConsultaShalom(BaseModel):
    numero_orden: str = Field(min_length=4, max_length=100)
    codigo: str = Field(min_length=2, max_length=100)
    forzar_actualizacion: bool = False

    @field_validator("numero_orden", "codigo", mode="before")
    @classmethod
    def normalizar(cls, value):
        return value.strip() if isinstance(value, str) else value


@app.post("/rastrear", response_model=RastreoResponse, dependencies=[Depends(verificar_api_key)])
async def rastrear_envio(datos: ConsultaShalom, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await ejecutar_rastreo(RastreoRequest(
        orden=datos.numero_orden,
        codigo=datos.codigo,
        forzar_actualizacion=datos.forzar_actualizacion
    ))
