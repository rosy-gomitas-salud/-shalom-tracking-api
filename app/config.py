"""Configuración general. Todo se lee de variables de entorno; no hay API keys de pago."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _str(nombre: str, defecto: str) -> str:
    valor = os.getenv(nombre)
    return defecto if valor is None or valor.strip() == "" else valor.strip()


def _bool(nombre: str, defecto: bool) -> bool:
    valor = os.getenv(nombre)
    if valor is None or valor.strip() == "":
        return defecto
    return valor.strip().lower() in {"1", "true", "yes", "si", "sí", "on"}


def _int(nombre: str, defecto: int) -> int:
    try:
        return int(os.getenv(nombre, str(defecto)))
    except ValueError:
        return defecto


def _lista(nombre: str, defecto: str) -> list[str]:
    return [x.strip() for x in _str(nombre, defecto).split(",") if x.strip()]


@dataclass(frozen=True)
class Settings:
    app_nombre: str = "Shalom Tracking API"
    version: str = "1.0.0"

    database_url: str = _str("DATABASE_URL", "")

    # --- URLs de Shalom (ajústalas con lo que veas en DevTools) ---
    base_url: str = _str("SHALOM_BASE_URL", "https://shalom.com.pe")
    tracking_page_url: str = _str("SHALOM_TRACKING_URL", "https://shalom.com.pe/rastrea")
    login_url: str = _str("SHALOM_LOGIN_URL", "https://shalom.com.pe/rastrea/login")
    api_buscar_url: str = _str(
        "SHALOM_API_BUSCAR_URL", "https://shalom.com.pe/api/v1/web/rastrea/buscar"
    )
    session_url: str = _str("SHALOM_SESSION_URL", "https://shalom.com.pe/api/local/session")
    # Fragmentos de URL que se esperan en la red del navegador
    api_buscar_fragmento: str = _str("SHALOM_API_BUSCAR_FRAGMENTO", "/rastrea/buscar")
    api_login_fragmento: str = _str("SHALOM_API_LOGIN_FRAGMENTO", "/pro/login")

    # --- Credenciales propias de Shalom Pro (opcionales, gratuitas) ---
    shalom_email: str = _str("SHALOM_EMAIL", "")
    shalom_password: str = _str("SHALOM_PASSWORD", "")

    # --- Teléfono worker (app Android) ---
    worker_key: str = _str("WORKER_KEY", "")
    worker_timeout_s: int = _int("WORKER_TIMEOUT_S", 75)
    worker_online_s: int = _int("WORKER_ONLINE_S", 60)
    # Chromium dentro de Render (muy lento en el plan gratuito). En modo auto solo
    # se usa si NAVEGADOR_SERVIDOR=true.
    navegador_servidor: bool = _bool("NAVEGADOR_SERVIDOR", False)

    # --- Ritmo con Shalom (consultar poco y con calma) ---
    intervalo_min_s: int = _int("INTERVALO_MIN_S", 20)       # hueco entre consultas reales
    tope_hora: int = _int("TOPE_HORA", 60)                    # 0 = sin tope
    tope_dia: int = _int("TOPE_DIA", 400)                     # 0 = sin tope
    enfriamiento_base_s: int = _int("ENFRIAMIENTO_BASE_S", 300)
    enfriamiento_max_s: int = _int("ENFRIAMIENTO_MAX_S", 7200)
    # Caché según estado: lo entregado no cambia; lo demás cambia poco
    cache_entregado_s: int = _int("CACHE_ENTREGADO_S", 86400)
    cache_ttl_min_s: int = _int("CACHE_TTL_MIN_S", 1800)

    # --- Registro automático de envíos (Shalom Pro) ---
    # Llave 1: sin REGISTRO_REAL=true en Render, todo registro se queda en "prueba"
    # (la app llena el formulario y NO pulsa el botón final).
    registro_real: bool = _bool("REGISTRO_REAL", False)
    registro_url: str = _str("SHALOM_REGISTRO_URL", "https://pro.shalom.pe/registroindividual")
    registro_clic: str = _str("SHALOM_REGISTRO_CLIC", "")
    registro_pausa_s: int = _int("REGISTRO_PAUSA_S", 15)
    registro_timeout_s: int = _int("REGISTRO_TIMEOUT_S", 120)
    registro_max_items: int = _int("REGISTRO_MAX_ITEMS", 100)

    # --- Rastreo masivo ---
    lote_max_items: int = _int("LOTE_MAX_ITEMS", 200)
    lote_pausa_s: float = float(_str("LOTE_PAUSA_S", "2"))
    lote_max_guardados: int = _int("LOTE_MAX_GUARDADOS", 10)
    lote_max_rondas: int = _int("LOTE_MAX_RONDAS", 12)
    lote_espera_max_s: int = _int("LOTE_ESPERA_MAX_S", 7200)      # más que esto: pausa manual
    lote_espera_telefono_s: int = _int("LOTE_ESPERA_TELEFONO_S", 600)

    # --- Estrategia de conexión: auto | http | worker | navegador ---
    modo_conexion: str = _str("MODO_CONEXION", "auto").lower()
    # Si el método HTTP falla por reto/captcha, se salta durante N segundos
    pausa_http_segundos: int = _int("PAUSA_HTTP_SEGUNDOS", 600)

    # --- curl_cffi ---
    impersonate: str = _str("CURL_IMPERSONATE", "chrome")
    http_timeout: int = _int("HTTP_TIMEOUT", 20)

    # --- Playwright ---
    browser_timeout_ms: int = _int("BROWSER_TIMEOUT_MS", 45000)
    # Tiempo máximo total de una consulta con navegador (Render Free = 0.1 CPU)
    browser_total_timeout_s: int = _int("BROWSER_TOTAL_TIMEOUT_S", 90)
    bloquear_css: bool = _bool("BLOQUEAR_CSS", True)
    # Navegador: "chrome" = Google Chrome real instalado en la imagen Docker
    browser_channel: str = _str("BROWSER_CHANNEL", "chrome")
    # Vacío = se genera según la versión real de Chrome (sin "HeadlessChrome")
    user_agent: str = os.getenv("BROWSER_USER_AGENT", "").strip()
    sel_numero: str = _str(
        "SEL_NUMERO",
        'input[name*="numero" i], input[id*="numero" i], input[placeholder*="orden" i], '
        'input[placeholder*="número" i], input[placeholder*="numero" i]',
    )
    sel_codigo: str = _str(
        "SEL_CODIGO",
        'input[name*="codigo" i], input[id*="codigo" i], input[placeholder*="código" i], '
        'input[placeholder*="codigo" i]',
    )
    sel_boton_buscar: str = _str(
        "SEL_BOTON_BUSCAR",
        'button:has-text("Buscar"), button:has-text("Rastrear"), button:has-text("Consultar"), '
        'button[type="submit"]',
    )
    sel_email: str = _str(
        "SEL_EMAIL",
        'input[type="email"], input[name*="email" i], input[name*="correo" i], '
        'input[name*="usuario" i]',
    )
    sel_password: str = _str("SEL_PASSWORD", 'input[type="password"]')
    sel_boton_login: str = _str(
        "SEL_BOTON_LOGIN",
        'button:has-text("Ingresar"), button:has-text("Iniciar"), button[type="submit"]',
    )

    # --- Caché ---
    cache_ttl_segundos: int = _int("CACHE_TTL_SEGUNDOS", 1800)
    cache_max: int = _int("CACHE_MAX", 500)

    # --- API propia ---
    api_keys: str = _str("API_KEYS", "")  # llaves por aplicación: nombre:clave:permisos[:limite]
    api_key: str = _str("API_KEY", "")  # opcional: protege tu API con tu propia clave
    cors_origins: list[str] = field(default_factory=lambda: _lista("CORS_ORIGINS", "*"))
    incluir_datos_crudos: bool = _bool("INCLUIR_DATOS_CRUDOS", False)
    log_level: str = _str("LOG_LEVEL", "INFO").upper()


settings = Settings()
