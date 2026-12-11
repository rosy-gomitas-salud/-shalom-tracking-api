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
from app.services.shalom_client import EnvioNoEncontrado, ShalomClient, ShalomError

ESTADOS_FINALES = {"terminado", "cancelado"}


class Lote:
    def __init__(self, items: list[dict[str, str]]):
        self.id = uuid.uuid4().hex[:10]
        self.creado = time.time()
        self.terminado_en: float | None = None
        self.estado = "en_cola"  # en_cola | procesando | pausado | terminado | cancelado
        self.motivo_pausa: str | None = None
        self.continuar = asyncio.Event()
        self.continuar.set()
        self.cancelado = False
        self.items = [
            {"numero_orden": it["numero_orden"], "codigo": it["codigo"], "estado": "pendiente",
             "resultado": None, "error": None, "http": None, "duracion_ms": None}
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
    def crear(self, items: list[dict[str, str]]) -> Lote:
        vistos, unicos = set(), []
        for it in items:
            clave = f"{it['numero_orden']}|{it['codigo']}".upper()
            if clave not in vistos:
                vistos.add(clave)
                unicos.append(it)
        lote = Lote(unicos)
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

    def reanudar(self, lote: Lote) -> None:
        if lote.estado in ESTADOS_FINALES:
            return
        for it in lote.items:
            if it["estado"] == "pendiente":
                it["error"] = None
        lote.motivo_pausa = None
        lote.estado = "procesando" if self._turno.locked() else "en_cola"
        lote.continuar.set()

    def cancelar(self, lote: Lote) -> None:
        if lote.estado in ESTADOS_FINALES:
            return
        lote.cancelado = True
        lote.continuar.set()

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
            "creado": datetime.fromtimestamp(lote.creado, timezone.utc).isoformat(timespec="seconds"),
            "total": len(lote.items),
            "listos": cuenta["listo"],
            "errores": cuenta["error"],
            "pendientes": restantes,
            "segundos_restantes_estimados": int(restantes * (promedio / 1000 + settings.lote_pausa_s))
            if promedio and lote.estado not in ESTADOS_FINALES else None,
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
                    "Estado de pago", "Observación"])
        for it in lote.items:
            r = it["resultado"] or {}
            w.writerow([celda(x) for x in (
                it["numero_orden"], it["codigo"], it["estado"], r.get("estado_actual"),
                r.get("agencia_origen"), r.get("agencia_destino"), r.get("fecha_actualizacion"),
                r.get("ultimo_movimiento"), r.get("contenido"), r.get("monto"), r.get("tipo_pago"),
                r.get("estado_pago"), it["error"],
            )])
        return "﻿" + buf.getvalue()

    # ------------------------------------------------------------ interno
    def _recortar(self) -> None:
        while len(self.lotes) > settings.lote_max_guardados:
            viejo_id = next(iter(self.lotes))
            if self.lotes[viejo_id].estado not in ESTADOS_FINALES:
                break
            self.lotes.popitem(last=False)

    async def _procesar(self, lote: Lote) -> None:
        async with self._turno:
            if not lote.cancelado and lote.estado != "pausado":
                lote.estado = "procesando"
            i = 0
            while i < len(lote.items):
                await lote.continuar.wait()
                if lote.cancelado:
                    break
                if lote.estado != "procesando":
                    lote.estado = "procesando"
                it = lote.items[i]
                if it["estado"] in ("listo", "error"):
                    i += 1
                    continue
                it["estado"] = "consultando"
                t0 = time.perf_counter()
                reintentar = False
                try:
                    r = await self.cliente.rastrear(it["numero_orden"], it["codigo"])
                    it.update(estado="listo", resultado=_compacto(r), error=None, http=200)
                except EnvioNoEncontrado as e:
                    it.update(estado="error", error=e.mensaje, http=e.status_code)
                except ShalomError as e:
                    if e.status_code in (503, 504):
                        # Teléfono desconectado, bloqueo o tiempo agotado: pausar y reintentar
                        it.update(estado="pendiente", error=e.mensaje, http=e.status_code)
                        self.pausar(lote, f"Orden {it['numero_orden']}: {e.mensaje}")
                        reintentar = True
                    else:
                        it.update(estado="error", error=e.mensaje, http=e.status_code)
                except Exception as e:  # noqa: BLE001
                    it.update(estado="error", error=f"{type(e).__name__}: {e}"[:300], http=500)
                it["duracion_ms"] = int((time.perf_counter() - t0) * 1000)
                if reintentar:
                    continue
                i += 1
                if not (it.get("resultado") or {}).get("desde_cache") and i < len(lote.items):
                    await asyncio.sleep(settings.lote_pausa_s)

            if lote.cancelado:
                lote.estado = "cancelado"
                lote.motivo_pausa = None
                for it in lote.items:
                    if it["estado"] in ("pendiente", "consultando"):
                        it["estado"] = "error"
                        it["error"] = it["error"] or "Cancelado"
            else:
                lote.estado = "terminado"
            lote.terminado_en = time.time()
