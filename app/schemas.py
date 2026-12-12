"""Modelos Pydantic v2 de entrada y salida."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RastreoRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"example": {"numero_orden": "12345678", "codigo": "AB12"}}
    )

    numero_orden: str = Field(..., min_length=1, max_length=30, description="N° de orden Shalom")
    codigo: str = Field(..., min_length=1, max_length=30, description="Código de la orden")

    @field_validator("numero_orden", "codigo")
    @classmethod
    def limpiar(cls, v: str) -> str:
        v = v.strip().replace(" ", "")
        if not v.replace("-", "").isalnum():
            raise ValueError("solo se permiten letras, números y guiones")
        return v


class Movimiento(BaseModel):
    fecha: str | None = Field(None, description="Fecha/hora tal como la reporta Shalom")
    descripcion: str | None = Field(None, description="Estado o evento")
    lugar: str | None = Field(None, description="Agencia o ubicación del evento")


class RastreoResponse(BaseModel):
    ok: bool = True
    numero_orden: str
    codigo: str
    estado_actual: str | None = None
    agencia_origen: str | None = None
    agencia_destino: str | None = None
    fecha_actualizacion: str | None = None
    movimientos: list[Movimiento] = Field(default_factory=list)
    detalles: dict[str, Any] | None = Field(
        None, description="Contenido, monto, forma de pago y otros datos de la guía"
    )
    metodo: Literal["curl_cffi", "playwright", "worker"]
    desde_cache: bool = False
    consultado_en: datetime
    datos_crudos: Any | None = Field(
        None, description="Respuesta original (solo si INCLUIR_DATOS_CRUDOS=true)"
    )


class ErrorResponse(BaseModel):
    ok: bool = False
    error: str
    detalle: Any | None = None


class ObjetivoDebug(BaseModel):
    url: str
    status: int | None = None
    url_final: str | None = None
    tiempo_ms: int | None = None
    servidor: str | None = None
    content_type: str | None = None
    cookies: dict[str, str] = Field(default_factory=dict)
    retos_detectados: list[str] = Field(default_factory=list)
    recaptcha_sitekey: str | None = None
    csrf_encontrado: bool = False
    titulo: str | None = None
    fragmento_html: str | None = None
    error: str | None = None


class DebugConexionResponse(BaseModel):
    impersonate: str
    modo_conexion: str
    http_en_pausa: bool
    objetivos: list[ObjetivoDebug]
    prueba_api: dict[str, Any] | None = None
    navegador: dict[str, Any] | None = None


class ResultadoWorker(BaseModel):
    id: str = Field(..., max_length=64)
    tipo: str | None = Field(None, max_length=20)
    ok: bool
    datos: dict[str, Any] | None = None
    error: str | None = Field(None, max_length=2000)


class LoteRequest(BaseModel):
    items: list[RastreoRequest] = Field(..., min_length=1, description="Órdenes a rastrear")
    repetir_cada_horas: int = Field(
        0, ge=0, le=48,
        description="0 = una vez. N = cada N horas vuelve a consultar solo lo no entregado",
    )
