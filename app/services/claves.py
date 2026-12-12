"""Llaves de API por aplicación (Shopify, otra web, etc.).

Formato de la variable API_KEYS en Render (entradas separadas por «;»):
    nombre:CLAVE:permisos[:limite_por_minuto]
Ejemplo:
    shopify:Kx9...:rastreo:60;tienda2:Yq3...:rastreo,registro:30

Permisos: rastreo (consultar envíos), registro (registrar envíos), admin (todo).
La variable API_KEY clásica sigue valiendo como llave maestra (todos los permisos, sin límite).
"""

from __future__ import annotations

import secrets
import time
from collections import deque
from dataclasses import dataclass, field

PERMISOS = {"rastreo", "registro", "admin"}


@dataclass
class Clave:
    nombre: str
    secreto: str
    permisos: set[str]
    limite_min: int = 0          # 0 = sin límite
    usos: int = 0
    rechazos: int = 0
    ultimo_uso: float | None = None
    ventana: deque = field(default_factory=deque)

    def puede(self, permiso: str) -> bool:
        return "admin" in self.permisos or permiso in self.permisos

    def publica(self) -> dict:
        s = self.secreto
        return {
            "nombre": self.nombre,
            "clave": (s[:3] + "…" + s[-2:]) if len(s) >= 8 else "…",
            "permisos": sorted(self.permisos),
            "limite_por_minuto": self.limite_min or None,
            "usos": self.usos,
            "rechazos": self.rechazos,
            "ultimo_uso_hace_s": int(time.time() - self.ultimo_uso) if self.ultimo_uso else None,
        }


class Llavero:
    def __init__(self, maestra: str = "", definicion: str = ""):
        self.claves: list[Clave] = []
        self.errores: list[str] = []
        if maestra:
            self.claves.append(Clave("maestra", maestra, {"admin"}))
        for trozo in (definicion or "").split(";"):
            trozo = trozo.strip()
            if not trozo:
                continue
            p = [x.strip() for x in trozo.split(":")]
            if len(p) < 3 or not p[0] or len(p[1]) < 12:
                self.errores.append(f"Entrada inválida «{p[0] if p else trozo}»: usa nombre:clave(≥12):permisos[:limite]")
                continue
            permisos = {x.strip().lower() for x in p[2].split(",") if x.strip()}
            malos = permisos - PERMISOS
            if malos or not permisos:
                self.errores.append(f"«{p[0]}»: permisos no válidos {sorted(malos) or '(vacío)'}")
                continue
            try:
                limite = int(p[3]) if len(p) > 3 and p[3] else 60
            except ValueError:
                limite = 60
            self.claves.append(Clave(p[0], p[1], permisos, max(0, limite)))

    @property
    def activo(self) -> bool:
        return bool(self.claves)

    def autenticar(self, valor: str | None) -> Clave | None:
        """Compara contra todas en tiempo constante (sin cortar en la primera)."""
        valor = valor or ""
        hallada = None
        for c in self.claves:
            if secrets.compare_digest(valor.encode(), c.secreto.encode()):
                hallada = c
        return hallada

    @staticmethod
    def limitar(c: Clave) -> int:
        """0 si puede pasar; si no, segundos de espera."""
        ahora = time.time()
        c.ultimo_uso = ahora
        if not c.limite_min:
            c.usos += 1
            return 0
        while c.ventana and ahora - c.ventana[0] > 60:
            c.ventana.popleft()
        if len(c.ventana) >= c.limite_min:
            c.rechazos += 1
            return max(1, int(60 - (ahora - c.ventana[0])) + 1)
        c.ventana.append(ahora)
        c.usos += 1
        return 0

    def estado(self) -> list[dict]:
        return [c.publica() for c in self.claves]


def nueva_clave() -> str:
    return secrets.token_urlsafe(24)
