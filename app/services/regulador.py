"""Regulador de ritmo: consulta poco, con calma y se frena solo.

Hace tres cosas, todas para ser un buen usuario de la web de Shalom:
  1. Separa las consultas reales (mínimo N segundos entre una y otra).
  2. Aplica topes por hora y por día.
  3. Si Shalom rechaza una consulta (verificación de seguridad, 403/429), entra en
     enfriamiento con espera creciente (5 min, 10, 20… hasta 2 h) y no vuelve a
     consultar hasta que termine. Un éxito reinicia el contador.
No intenta ocultar la automatización ni saltarse ninguna verificación.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any

from app.config import settings


class Enfriamiento(Exception):
    """Se superó un tope o Shalom pidió calma: hay que esperar `espera_s` segundos."""

    def __init__(self, motivo: str, espera_s: int, tipo: str = "enfriamiento"):
        super().__init__(motivo)
        self.motivo = motivo
        self.espera_s = max(1, int(espera_s))
        self.tipo = tipo  # enfriamiento | tope_hora | tope_dia


class Regulador:
    def __init__(self) -> None:
        self._ultima = 0.0
        self._marcas: deque[float] = deque()  # instantes de consultas reales (24 h)
        self._fallos_seguidos = 0
        self._frenado_hasta = 0.0
        self._motivo_freno: str | None = None
        self._turno = asyncio.Lock()
        self.total_reales = 0
        self.total_rechazos = 0

    # ------------------------------------------------------------ consulta
    def _limpiar(self, ahora: float) -> None:
        while self._marcas and ahora - self._marcas[0] > 86400:
            self._marcas.popleft()

    def _en_ventana(self, ahora: float, seg: int) -> int:
        return sum(1 for m in self._marcas if ahora - m <= seg)

    def revisar(self) -> None:
        """Lanza Enfriamiento si ahora no conviene consultar."""
        ahora = time.time()
        self._limpiar(ahora)
        if ahora < self._frenado_hasta:
            raise Enfriamiento(self._motivo_freno or "Enfriamiento tras un rechazo de Shalom",
                               self._frenado_hasta - ahora)
        h = self._en_ventana(ahora, 3600)
        if settings.tope_hora and h >= settings.tope_hora:
            antiguo = min(m for m in self._marcas if ahora - m <= 3600)
            raise Enfriamiento(f"Tope de {settings.tope_hora} consultas por hora alcanzado",
                               3600 - (ahora - antiguo), "tope_hora")
        d = len(self._marcas)
        if settings.tope_dia and d >= settings.tope_dia:
            raise Enfriamiento(f"Tope de {settings.tope_dia} consultas por día alcanzado",
                               86400 - (ahora - self._marcas[0]), "tope_dia")

    async def turno(self) -> None:
        """Espera el hueco mínimo entre consultas reales y reserva el turno."""
        async with self._turno:
            self.revisar()
            espera = self._ultima + settings.intervalo_min_s - time.time()
            if espera > 0:
                await asyncio.sleep(espera)
                self.revisar()
            self._ultima = time.time()
            self._marcas.append(self._ultima)
            self.total_reales += 1

    # ------------------------------------------------------------ resultados
    def exito(self) -> None:
        self._fallos_seguidos = 0

    def rechazo(self, motivo: str) -> int:
        """Shalom rechazó la consulta: frena con espera creciente. Devuelve los segundos."""
        self.total_rechazos += 1
        self._fallos_seguidos += 1
        espera = min(settings.enfriamiento_base_s * (2 ** (self._fallos_seguidos - 1)),
                     settings.enfriamiento_max_s)
        self._frenado_hasta = time.time() + espera
        self._motivo_freno = f"Shalom rechazó la consulta ({motivo}). Se reanuda solo."
        return int(espera)

    def liberar(self) -> None:
        self._frenado_hasta = 0.0
        self._fallos_seguidos = 0
        self._motivo_freno = None

    def espera_actual(self) -> int:
        """Segundos hasta que se pueda consultar (0 = ya)."""
        try:
            self.revisar()
            return 0
        except Enfriamiento as e:
            return e.espera_s

    def estado(self) -> dict[str, Any]:
        ahora = time.time()
        self._limpiar(ahora)
        frenado = ahora < self._frenado_hasta
        return {
            "intervalo_min_s": settings.intervalo_min_s,
            "tope_hora": settings.tope_hora,
            "tope_dia": settings.tope_dia,
            "usadas_hora": self._en_ventana(ahora, 3600),
            "usadas_dia": len(self._marcas),
            "en_enfriamiento": frenado,
            "enfriamiento_restante_s": int(self._frenado_hasta - ahora) if frenado else 0,
            "motivo": self._motivo_freno if frenado else None,
            "rechazos_seguidos": self._fallos_seguidos,
            "total_reales": self.total_reales,
            "total_rechazos": self.total_rechazos,
            "espera_s": self.espera_actual(),
        }
