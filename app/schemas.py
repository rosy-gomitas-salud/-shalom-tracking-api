from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

class RastreoEntrada(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    numero_orden: str = Field(min_length=1, max_length=20, pattern=r'^[0-9]+$')
    codigo: str = Field(min_length=1, max_length=32, pattern=r'^[a-zA-Z0-9]+$')

    @field_validator('codigo')
    @classmethod
    def mayusculas(cls, valor: str) -> str:
        return valor.upper()

class Movimiento(BaseModel):
    estado: str
    agencia: str | None = None
    fecha_hora: datetime | None = None
    fecha_original: str | None = None

class RastreoSalida(BaseModel):
    numero_orden: str
    estado_actual: str
    agencia_origen: str | None = None
    agencia_destino: str | None = None
    fecha_actualizacion: datetime | None = None
    movimientos: list[Movimiento] = Field(default_factory=list)
    consultado_en: datetime
    fuente: Literal['chrome_json', 'chrome_html']
    desde_cache: bool = False
    datos_completos: bool = False
    movimientos_ordenados: bool = False

class Diagnostico(BaseModel):
    navegador: str
    version: str
    titulo: str
    url: str
    http_status: int | None
    estado_carga: str
    selector_orden: str | None = None
    selector_codigo: str | None = None
    selector_boton: str | None = None
    bloqueo: bool = False
    inputs_detectados: list[dict[str, str]] = Field(default_factory=list)
