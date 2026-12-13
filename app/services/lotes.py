"""Rastreo masivo en el servidor.

Cada lote se procesa en segundo plano, una orden a la vez (el teléfono worker es uno
solo). El panel solo consulta el progreso, así que se puede cerrar y volver después.
Los lotes viven en memoria: se pierden si Render reinicia el servicio.
"""

from __future__ import annotations

import asyncio
import csv
import io
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any

from app.config import settings
from app.services.shalom_client import EnfriamientoShalom, EnvioNoEncontrado, ShalomClient, ShalomError

ESTADOS_FINALES = {"terminado", "cancelado"}
ESTADOS_ACTIVOS = {"en_cola", "procesando", "esperando", "programado", "pausado"}


class Lote:
    def __init__(self, items: list[dict[str, str]], repetir_h: int = 0):
        self.id = uuid.uuid4().hex[:10]
        self.cliente_api: str | None = None
        self.repetir_h = repetir_h          # 0 = una sola vez
        self.rondas = 0
        self.proxima: float | None = None   # próximo reintento / próxima ronda programada
        self.despertar = asyncio.Event()
        self.creado = time.time()
        self.terminado_en: float | None = None
        self.estado = "en_cola"  # en_cola | procesando | pausado | terminado | cancelado
        self.motivo_pausa: str | None = None
        self.continuar = asyncio.Event()
        self.continuar.set()
        self.cancelado = False
        self.items = [
            {"numero_orden": it["numero_orden"], "codigo": it["codigo"], "estado": "pendiente",
             "resultado": None, "error": None, "http": None, "duracion_ms": None, "intentos": 0,
             "cambio": None}
            for it in items
        ]
        self.tarea: asyncio.Task | None = None


def _compacto(r: dict[str, Any]) -> dict[str, Any]:
    det = r.get("detalles") or {}
    movs = r.get("movimientos") or []
    return {
        "estado_actual": r.get("estado_actual"),
        "agencia_origen": r.get("agencia_origen"),
        "agencia_destino": r.get("agencia_destino"),
        "fecha_actualizacion": r.get("fecha_actualizacion"),
        "movimientos": len(movs),
        "ultimo_movimiento": movs[-1].get("descripcion") if movs else None,
        "contenido": det.get("contenido"),
        "monto": det.get("monto"),
        "tipo_pago": det.get("tipo_pago"),
        "estado_pago": det.get("estado_pago"),
        "metodo": r.get("metodo"),
        "desde_cache": r.get("desde_cache"),
    }


class GestorLotes:
    def __init__(self, cliente: ShalomClient):
        self.cliente = cliente
        self.lotes: "OrderedDict[str, Lote]" = OrderedDict()
        self._turno = asyncio.Lock()  # un lote a la vez

    # ------------------------------------------------------------ API
    def crear(self, items: list[dict[str, str]], repetir_h: int = 0) -> Lote:
        vistos, unicos = set(), []
        for it in items:
            clave = f"{it['numero_orden']}|{it['codigo']}".upper()
            if clave not in vistos:
                vistos.add(clave)
                unicos.append(it)
        lote = Lote(unicos, repetir_h=max(0, min(repetir_h, 48)))
        self.lotes[lote.id] = lote
        self._recortar()
        lote.tarea = asyncio.create_task(self._procesar(lote))
        return lote

    def obtener(self, lote_id: str) -> Lote | None:
        return self.lotes.get(lote_id)

    def pausar(self, lote: Lote, motivo: str = "Pausado manualmente") -> None:
        if lote.estado in ESTADOS_FINALES:
            return
        lote.continuar.clear()
        lote.estado = "pausado"
        lote.motivo_pausa = motivo
        lote.proxima = None
        lote.despertar.set()

    def reanudar(self, lote: Lote) -> None:
        if lote.estado in ESTADOS_FINALES:
            return
        for it in lote.items:
            if it["estado"] == "pendiente":
                it["error"] = None
        for it in lote.items:
            if it["estado"] == "pendiente":
                it["intentos"] = 0
        lote.motivo_pausa = None
        lote.estado = "procesando" if self._turno.locked() else "en_cola"
        lote.continuar.set()
        lote.despertar.set()

    def cancelar(self, lote: Lote) -> None:
        if lote.estado in ESTADOS_FINALES:
            return
        lote.cancelado = True
        lote.continuar.set()
        lote.despertar.set()

    def resumen(self, lote: Lote, con_items: bool = True) -> dict[str, Any]:
        cuenta = {"pendiente": 0, "consultando": 0, "listo": 0, "error": 0}
        for it in lote.items:
            cuenta[it["estado"]] = cuenta.get(it["estado"], 0) + 1
        hechos = [it["duracion_ms"] for it in lote.items
                  if it["duracion_ms"] and not (it["resultado"] or {}).get("desde_cache")]
        promedio = sum(hechos) / len(hechos) if hechos else None
        restantes = cuenta["pendiente"] + cuenta["consultando"]
        datos = {
            "id": lote.id,
            "estado": lote.estado,
            "motivo_pausa": lote.motivo_pausa,
            "repetir_h": lote.repetir_h,
            "rondas": lote.rondas,
            "proxima_en_s": max(0, int(lote.proxima - time.time())) if lote.proxima else None,
            "creado": datetime.fromtimestamp(lote.creado, timezone.utc).isoformat(timespec="seconds"),
            "total": len(lote.items),
            "listos": cuenta["listo"],
            "errores": cuenta["error"],
            "pendientes": restantes,
            "segundos_restantes_estimados": int(restantes * (promedio / 1000))
            if promedio and lote.estado in ("procesando", "en_cola", "esperando") else None,
        }
        if con_items:
            datos["items"] = lote.items
        return datos

    def listar(self) -> list[dict[str, Any]]:
        return [self.resumen(l, con_items=False) for l in reversed(self.lotes.values())]

    def csv(self, lote: Lote) -> str:
        def celda(v: Any) -> str:
            s = "" if v is None else str(v)
            if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
                s = "'" + s  # evita fórmulas al abrir en Excel
            return s

        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";", quoting=csv.QUOTE_ALL, lineterminator="\r\n")
        w.writerow(["Orden", "Código", "Proceso", "Estado Shalom", "Origen", "Destino",
                    "Actualización", "Último movimiento", "Contenido", "Monto", "Forma de pago",
                    "Estado de pago", "Cambio", "Observación"])
        for it in lote.items:
            r = it["resultado"] or {}
            w.writerow([celda(x) for x in (
                it["numero_orden"], it["codigo"], it["estado"], r.get("estado_actual"),
                r.get("agencia_origen"), r.get("agencia_destino"), r.get("fecha_actualizacion"),
                r.get("ultimo_movimiento"), r.get("contenido"), r.get("monto"), r.get("tipo_pago"),
                r.get("estado_pago"), it.get("cambio"), it["error"],
            )])
        return "﻿" + buf.getvalue()

    # ------------------------------------------------------------ interno
    def _recortar(self) -> None:
        while len(self.lotes) > settings.lote_max_guardados:
            viejo_id = next(iter(self.lotes))
            if self.lotes[viejo_id].estado not in ESTADOS_FINALES:
                break
            self.lotes.popitem(last=False)

    async def _esperar(self, lote: Lote, segundos: float, estado: str, motivo: str,
                       hasta_telefono: bool = False) -> None:
        """Espera sin bloquear a nadie; se interrumpe al pausar, cancelar o reanudar."""
        lote.despertar.clear()
        lote.estado = estado
        lote.motivo_pausa = motivo
        lote.proxima = time.time() + segundos
        while time.time() < lote.proxima and not lote.cancelado and lote.estado == estado:
            if hasta_telefono and self.cliente.worker.online():
                break
            try:
                await asyncio.wait_for(lote.despertar.wait(), timeout=min(5, max(0.1, lote.proxima - time.time())))
                break
            except asyncio.TimeoutError:
                continue
        if lote.estado == estado:
            lote.estado = "procesando"
            lote.motivo_pausa = None
        lote.proxima = None

    async def _procesar(self, lote: Lote) -> None:
        while True:
            async with self._turno:
                await self._ronda(lote)
            if lote.cancelado or not self._hay_siguiente_ronda(lote):
                break
            await self._esperar(lote, lote.repetir_h * 3600, "programado",
                                f"Seguimiento: se vuelven a consultar los envíos no entregados "
                                f"cada {lote.repetir_h} h")
            if lote.cancelado:
                break
            await lote.continuar.wait()
            for it in lote.items:
                if it["estado"] == "listo" and "entregado" not in str(
                        (it["resultado"] or {}).get("estado_actual") or "").lower():
                    it["estado"] = "pendiente"
                    it["intentos"] = 0
        if lote.cancelado:
            lote.estado = "cancelado"
            lote.motivo_pausa = None
            for it in lote.items:
                if it["estado"] in ("pendiente", "consultando"):
                    it["estado"] = "error"
                    it["error"] = it["error"] or "Cancelado"
        else:
            lote.estado = "terminado"
            lote.motivo_pausa = None
        lote.terminado_en = time.time()

    def _hay_siguiente_ronda(self, lote: Lote) -> bool:
        if not lote.repetir_h or lote.rondas >= settings.lote_max_rondas:
            return False
        return any(
            it["estado"] == "listo"
            and "entregado" not in str((it["resultado"] or {}).get("estado_actual") or "").lower()
            for it in lote.items
        )

    async def _ronda(self, lote: Lote) -> None:
        lote.rondas += 1
        if not lote.cancelado and lote.estado != "pausado":
            lote.estado = "procesando"
        i = 0
        while i < len(lote.items):
            await lote.continuar.wait()
            if lote.cancelado:
                return
            if lote.estado not in ("procesando", "pausado"):
                lote.estado = "procesando"
            it = lote.items[i]
            if it["estado"] in ("listo", "error"):
                i += 1
                continue
            it["estado"] = "consultando"
            t0 = time.perf_counter()
            reintentar = False
            anterior = (it["resultado"] or {}).get("estado_actual")
            try:
                r = await self.cliente.rastrear(it["numero_orden"], it["codigo"], forzar=lote.rondas > 1)
                nuevo = _compacto(r)
                it.update(estado="listo", resultado=nuevo, error=None, http=200, intentos=0)
                if anterior and nuevo.get("estado_actual") and anterior != nuevo["estado_actual"]:
                    it["cambio"] = f"{anterior} → {nuevo['estado_actual']}"
            except EnvioNoEncontrado as e:
                it.update(estado="error", error=e.mensaje, http=e.status_code)
            except EnfriamientoShalom as e:
                # Tope o enfriamiento: se espera solo y se reintenta la misma orden
                it.update(estado="pendiente", error=e.mensaje, http=429)
                it["duracion_ms"] = None
                minutos = max(1, e.espera_s // 60)
                if e.tipo == "tope_dia" or e.espera_s > settings.lote_espera_max_s:
                    self.pausar(lote, f"{e.mensaje}. Reanuda manualmente más tarde.")
                else:
                    await self._esperar(lote, e.espera_s, "esperando",
                                        f"{e.mensaje}. Sigue solo en ~{minutos} min.")
                reintentar = True
            except ShalomError as e:
                it["intentos"] += 1
                if e.status_code == 503 and it["intentos"] <= 3:
                    it.update(estado="pendiente", error=e.mensaje, http=503)
                    await self._esperar(lote, settings.lote_espera_telefono_s, "esperando",
                                        f"{e.mensaje} Esperando al teléfono…", hasta_telefono=True)
                    reintentar = True
                elif e.status_code in (503, 504) and it["intentos"] <= 2:
                    it.update(estado="pendiente", error=e.mensaje, http=e.status_code)
                    await self._esperar(lote, 60, "esperando", f"{e.mensaje} Reintento en 1 min.")
                    reintentar = True
                elif e.status_code in (503, 504):
                    it.update(estado="pendiente", error=e.mensaje, http=e.status_code)
                    self.pausar(lote, f"Orden {it['numero_orden']}: {e.mensaje}")
                    reintentar = True
                else:
                    it.update(estado="error", error=e.mensaje, http=e.status_code)
            except Exception as e:  # noqa: BLE001
                it.update(estado="error", error=f"{type(e).__name__}: {e}"[:300], http=500)
            if not reintentar:
                it["duracion_ms"] = int((time.perf_counter() - t0) * 1000)
                i += 1
            # el ritmo entre consultas reales lo marca el regulador del cliente
