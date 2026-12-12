"""Cola de tareas para el teléfono worker (app Android "Shalom Worker").

El teléfono hace long-polling a /api/v1/worker/tarea, ejecuta la búsqueda en un
navegador real (WebView Chromium con su sesión de Shalom Pro) y devuelve los datos
crudos a /api/v1/worker/resultado. El servidor los normaliza igual que los de Playwright.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from app.config import settings


class TareaNoEntregada(asyncio.TimeoutError):
    """La tarea nunca llegó al teléfono (seguía en cola): es seguro reintentarla."""


class WorkerHub:
    def __init__(self) -> None:
        self.cola: asyncio.Queue = asyncio.Queue()
        self.pendientes: dict[str, asyncio.Future] = {}
        self.ultimo_contacto = 0.0
        self.info: str | None = None
        self.completadas = 0
        self.fallidas = 0
        self.ultimo_error: str | None = None
        self.ultimo_error_hora: float | None = None
        self.ultimo_crudo: dict[str, Any] | None = None
        self.entregadas: dict[str, float] = {}

    def online(self) -> bool:
        return time.time() - self.ultimo_contacto < settings.worker_online_s

    async def ejecutar(self, numero: str, codigo: str, timeout_s: int) -> dict[str, Any]:
        """Encola una búsqueda y espera el resultado del teléfono."""
        tarea_id = uuid.uuid4().hex
        futuro = asyncio.get_running_loop().create_future()
        self.pendientes[tarea_id] = futuro
        await self.cola.put({
            "id": tarea_id,
            "numero": numero,
            "codigo": codigo,
            "timeout_s": timeout_s,
            "creado": int(time.time()),
        })
        return await self._esperar(tarea_id, futuro, timeout_s, gracia_s=120)

    async def _esperar(self, tarea_id: str, futuro: asyncio.Future, timeout_s: int, gracia_s: int) -> dict[str, Any]:
        """El plazo corre desde que el teléfono recibe la tarea; antes puede esperar turno
        detrás de otras (rastreos o registros). Si nunca la recibe: TareaNoEntregada."""
        creado = time.time()
        try:
            while True:
                try:
                    return await asyncio.wait_for(asyncio.shield(futuro), 3)
                except asyncio.TimeoutError:
                    pass
                recibida = self.entregadas.get(tarea_id)
                if recibida is None:
                    if time.time() - creado > timeout_s + 15 + gracia_s:
                        raise TareaNoEntregada()
                elif time.time() - recibida > timeout_s + 15:
                    raise asyncio.TimeoutError()
        finally:
            self.pendientes.pop(tarea_id, None)
            self.entregadas.pop(tarea_id, None)

    async def ejecutar_tarea(self, payload: dict[str, Any], timeout_s: int) -> dict[str, Any]:
        """Encola una tarea de cualquier tipo (registro, inspeccionar…) y espera al teléfono."""
        tarea_id = uuid.uuid4().hex
        futuro = asyncio.get_running_loop().create_future()
        self.pendientes[tarea_id] = futuro
        await self.cola.put({**payload, "id": tarea_id, "timeout_s": timeout_s,
                             "creado": int(time.time())})
        return await self._esperar(tarea_id, futuro, timeout_s, gracia_s=300)

    async def siguiente(self, espera_s: int, info: str | None) -> dict[str, Any] | None:
        """Long-polling: devuelve la próxima tarea vigente o None si no hay."""
        self.ultimo_contacto = time.time()
        if info:
            self.info = info[:200]
        limite = time.time() + espera_s
        try:
            while True:
                restante = limite - time.time()
                if restante <= 0:
                    return None
                try:
                    tarea = await asyncio.wait_for(self.cola.get(), restante)
                except asyncio.TimeoutError:
                    return None
                futuro = self.pendientes.get(tarea["id"])
                if futuro is not None and not futuro.done():
                    self.entregadas[tarea["id"]] = time.time()
                    return tarea
        finally:
            self.ultimo_contacto = time.time()

    def resultado(self, tarea_id: str, datos: dict[str, Any]) -> bool:
        self.ultimo_contacto = time.time()
        if datos.get("ok"):
            self.completadas += 1
        else:
            self.fallidas += 1
            self.ultimo_error = str(datos.get("error") or "error desconocido")[:300]
            self.ultimo_error_hora = time.time()
        d = datos.get("datos") or {}
        if datos.get("tipo") in ("registro", "inspeccionar"):
            futuro = self.pendientes.get(tarea_id)
            if futuro is not None and not futuro.done():
                futuro.set_result(datos)
                return True
            return False
        self.ultimo_crudo = {
            "recibido": int(time.time()),
            "ok": datos.get("ok"),
            "error": datos.get("error"),
            "url": d.get("url"),
            "status_busqueda": d.get("status"),
            "busqueda_vista": d.get("busqueda_vista"),
            "hook_nativo": d.get("hook_nativo"),
            "crudo_red": d.get("crudo"),
            "capturas": (d.get("capturas") or [])[:15],
            "texto_pagina": (d.get("texto") or "")[:6000],
        }
        futuro = self.pendientes.get(tarea_id)
        if futuro is not None and not futuro.done():
            futuro.set_result(datos)
            return True
        return False

    def estado(self) -> dict[str, Any]:
        return {
            "configurado": bool(settings.worker_key),
            "conectado": self.online(),
            "ultimo_contacto_s": int(time.time() - self.ultimo_contacto) if self.ultimo_contacto else None,
            "dispositivo": self.info,
            "en_cola": self.cola.qsize(),
            "completadas": self.completadas,
            "fallidas": self.fallidas,
            "ultimo_error": self.ultimo_error,
            "ultimo_error_hace_s": int(time.time() - self.ultimo_error_hora) if self.ultimo_error_hora else None,
        }
