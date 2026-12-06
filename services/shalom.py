from typing import Any
from urllib.parse import urlsplit
import httpx

class ShalomClientError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        self.message = message
        self.status_code = status_code
        super().__init__(message)

async def consultar_guia_shalom(orden: str, codigo: str, config: Any) -> dict[str, Any]:
    url = config.SHALOM_API_URL
    if not url:
        raise ShalomClientError("Falta configurar un endpoint de rastreo autorizado.", 503)
    try:
        parsed = urlsplit(url)
        valid = parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password
    except ValueError:
        valid = False
    if not valid:
        raise ShalomClientError("La URL autorizada debe usar HTTPS.", 503)
    headers = {"Accept": "application/json"}
    if config.SHALOM_API_TOKEN:
        headers["Authorization"] = f"Bearer {config.SHALOM_API_TOKEN.get_secret_value()}"
    # Contrato de ejemplo: ajustar al proveedor autorizado según su documentación.
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False) as session:
            response = await session.post(url, json={"numero": orden, "codigo": codigo}, headers=headers)
    except httpx.TimeoutException as exc:
        raise ShalomClientError("Tiempo de espera agotado.", 504) from exc
    except httpx.HTTPError as exc:
        raise ShalomClientError("No se pudo conectar con el servicio autorizado.", 502) from exc
    if response.status_code in (401, 403):
        raise ShalomClientError("El proveedor requiere autorización o verificación. Consulta detenida.", 403)
    if response.status_code == 429:
        raise ShalomClientError("Límite de consultas del proveedor. Intenta más tarde.", 429)
    if response.status_code in (400, 404, 422):
        raise ShalomClientError("Orden o código no aceptados por el proveedor.", response.status_code)
    if response.status_code != 200:
        raise ShalomClientError("Respuesta inesperada del proveedor.", 502)
    try:
        data = response.json()
    except ValueError as exc:
        raise ShalomClientError("El proveedor no devolvió JSON válido.", 502) from exc
    # No inferir que cualquier JSON significa un envío encontrado.
    if not isinstance(data, dict) or not isinstance(data.get("estado_encontrado"), bool) or not isinstance(data.get("datos_envio"), dict):
        raise ShalomClientError("El formato de respuesta no coincide con el contrato configurado.", 502)
    return {"orden": orden, "codigo": codigo, "estado_encontrado": data["estado_encontrado"], "datos_envio": data["datos_envio"]}
