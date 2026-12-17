"""Cliente de rastreo Shalom 100 % gratuito.

Estrategia híbrida:
  1. curl_cffi (impersonando Chrome: TLS/JA3 + HTTP/2 reales) con cookies y tokens CSRF.
  2. Si Shalom exige JavaScript, reCAPTCHA o devuelve datos cifrados, se abre Playwright
     (Chromium headless bajo demanda, con stealth y recursos pesados bloqueados). La propia
     web genera el token y descifra la respuesta; se capturan los datos ya descifrados
     mediante un hook de JSON.parse y, como último recurso, se lee el texto renderizado.
     El navegador se cierra siempre al terminar.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter, deque
import random
import re
import time
from datetime import datetime, timezone
from typing import Any, Iterator
from urllib.parse import unquote

from cachetools import TTLCache
from curl_cffi.requests import AsyncSession

from app.config import settings
from app.services.regulador import Enfriamiento, Regulador
from app.services.worker import WorkerHub

log = logging.getLogger("shalom")


# --------------------------------------------------------------------------- errores
class ShalomError(Exception):
    status_code = 502

    def __init__(self, mensaje: str, detalle: Any = None, status_code: int | None = None):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.detalle = detalle
        if status_code is not None:
            self.status_code = status_code


class EnvioNoEncontrado(ShalomError):
    status_code = 404


class BloqueoDetectado(ShalomError):
    status_code = 503


class EnfriamientoShalom(ShalomError):
    """Consulta aplazada para no saturar a Shalom (tope o enfriamiento)."""

    status_code = 429

    def __init__(self, mensaje: str, espera_s: int, tipo: str = "enfriamiento"):
        super().__init__(mensaje, detalle={"espera_s": espera_s, "tipo": tipo})
        self.espera_s = espera_s
        self.tipo = tipo


class _NecesitaNavegador(Exception):
    """Señal interna: el método HTTP no basta y hay que usar Playwright."""


# --------------------------------------------------------------------------- utilidades
RETOS = {
    "cloudflare": ("cf-challenge", "challenges.cloudflare.com", "cf_chl_", "just a moment"),
    "turnstile": ("cf-turnstile", "turnstile"),
    "recaptcha": ("g-recaptcha", "grecaptcha", "recaptcha/api.js", "recaptcha/enterprise"),
    "hcaptcha": ("hcaptcha.com", "h-captcha"),
    "ddos-guard": ("ddos-guard",),
    "sucuri": ("sucuri",),
    "incapsula": ("incapsula", "_incap_"),
    "requiere_javascript": ("enable javascript", "habilita javascript", "<noscript>"),
}
RETOS_DUROS = {"cloudflare", "turnstile", "ddos-guard", "sucuri", "incapsula"}

FRASES_NO_ENCONTRADO = (
    "no se encontr", "no existe", "no encontrad", "sin resultados",
    "datos incorrectos", "orden inválida", "orden invalida", "código incorrecto",
    "codigo incorrecto",
)
FRASES_SEGURIDAD = ("verificación de seguridad", "verificacion de seguridad", "recaptcha", "captcha",
                    "validar tu conexion", "validar tu conexión")

DOMINIOS_BLOQUEADOS = (
    "google-analytics.com", "googletagmanager.com", "doubleclick.net", "facebook.net",
    "facebook.com", "hotjar.com", "clarity.ms", "tiktok.com", "googleadservices.com",
)

CHROMIUM_ARGS = [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--no-zygote",
    "--disable-extensions",
    "--disable-background-networking",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-default-apps",
    "--disable-sync",
    "--mute-audio",
    "--no-first-run",
    "--renderer-process-limit=1",
    "--disable-features=site-per-process,IsolateOrigins,TranslateUI",
    "--disable-blink-features=AutomationControlled",
    "--js-flags=--max-old-space-size=192",
]

# Captura los objetos que la web descifra (JSON.parse) o recibe en claro (Response.json)
HOOK_JS = r"""
(() => {
  if (window.__shalomHook) return;
  window.__shalomHook = true;
  window.__shalomCapturas = [];
  const KW = /estado|origen|destino|movimiento|historial|seguimiento|tracking|token/i;
  const guardar = (obj, texto) => {
    try {
      if (!obj || typeof obj !== 'object') return;
      if (Object.prototype.hasOwnProperty.call(obj, 'encrypted')) return;
      const t = texto || JSON.stringify(obj);
      if (t.length > 800000 || !KW.test(t)) return;
      if (window.__shalomCapturas.length < 40) window.__shalomCapturas.push(obj);
    } catch (e) {}
  };
  const parseOriginal = JSON.parse;
  JSON.parse = function (texto, reviver) {
    const out = parseOriginal.call(this, texto, reviver);
    if (typeof texto === 'string') guardar(out, texto);
    return out;
  };
  try {
    const jsonOriginal = Response.prototype.json;
    Response.prototype.json = async function () {
      const out = await jsonOriginal.call(this);
      guardar(out);
      return out;
    };
  } catch (e) {}
})();
"""

STEALTH_MANUAL_JS = r"""
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['es-PE', 'es', 'en']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
window.chrome = window.chrome || {runtime: {}};
"""

TOKEN_JS = r"""
() => {
  const jwt = /^ey[\w-]+\.[\w-]+\.[\w-]+$/;
  for (const st of [localStorage, sessionStorage]) {
    for (let i = 0; i < st.length; i++) {
      const v = st.getItem(st.key(i)) || '';
      if (jwt.test(v)) return v;
      try {
        const o = JSON.parse(v);
        for (const k of ['token', 'access_token', 'accessToken']) {
          if (o && typeof o[k] === 'string' && o[k].length > 20) return o[k];
        }
      } catch (e) {}
    }
  }
  return null;
}
"""

FORMATOS_FECHA = (
    "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y %I:%M %p", "%d/%m/%Y",
    "%d/%m/%y %H:%M:%S", "%d/%m/%y %H:%M", "%d/%m/%y",
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
    "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d-%m-%Y",
)
FECHA_RE = re.compile(
    r"(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}(?:\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:[ap]\.?\s?m\.?)?)?"
    r"|\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?)",
    re.IGNORECASE,
)

CLAVES_ESTADO = {"estado_actual", "estado", "status", "situacion", "estado_envio", "estado_nombre"}
CLAVES_ORIGEN = {"agencia_origen", "origen", "origen_nombre", "ter_origen", "sucursal_origen",
                 "agencia_salida", "nombre_origen"}
CLAVES_DESTINO = {"agencia_destino", "destino", "destino_nombre", "ter_destino",
                  "sucursal_destino", "agencia_llegada", "nombre_destino"}
CLAVES_FECHA = {"fecha_actualizacion", "ultima_actualizacion", "updated_at", "fecha_estado",
                "fecha_hora", "fecha"}
CLAVES_MOVS = {"movimientos", "historial", "seguimiento", "tracking", "eventos", "estados",
               "trazabilidad", "detalle", "detalles", "timeline"}
CLAVES_MOV_FECHA = ("fecha_hora", "fecha", "created_at", "fecha_registro", "date", "hora")
CLAVES_MOV_DESC = ("descripcion", "estado", "evento", "detalle", "status", "nombre", "mensaje")
CLAVES_MOV_LUGAR = ("agencia", "lugar", "ubicacion", "sucursal", "local", "terminal", "ciudad")
CLAVES_TEXTO = ("nombre", "name", "descripcion", "direccion", "value", "label", "titulo")


def detectar_retos(html: str) -> list[str]:
    bajo = (html or "").lower()
    return [nombre for nombre, marcas in RETOS.items() if any(m in bajo for m in marcas)]


def extraer_sitekey(html: str) -> str | None:
    m = re.search(r"(?:render=|data-sitekey=[\"']|sitekey[\"']?\s*[:=]\s*[\"'])(6L[\w-]{38})", html or "")
    return m.group(1) if m else None


def extraer_csrf(html: str, cookies: dict[str, str]) -> str | None:
    for patron in (
        r'<meta[^>]+name=["\']csrf-token["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']csrf-token',
        r'name=["\']_token["\'][^>]+value=["\']([^"\']+)',
    ):
        m = re.search(patron, html or "", re.IGNORECASE)
        if m:
            return m.group(1)
    for nombre in ("XSRF-TOKEN", "csrftoken", "csrf_token"):
        if cookies.get(nombre):
            return unquote(cookies[nombre])
    return None


def cookies_a_dict(sesion: AsyncSession) -> dict[str, str]:
    salida: dict[str, str] = {}
    try:
        for c in sesion.cookies.jar:
            salida[c.name] = c.value or ""
    except Exception:
        try:
            salida.update({k: str(v) for k, v in sesion.cookies.items()})
        except Exception:
            pass
    return salida


def _enmascarar(valor: str) -> str:
    return valor if len(valor) <= 12 else f"{valor[:12]}…({len(valor)} chars)"


def parse_fecha(texto: str | None) -> datetime | None:
    if not texto:
        return None
    t = re.sub(r"\s+", " ", str(texto).strip()).replace("a. m.", "AM").replace("p. m.", "PM")
    try:
        return datetime.fromisoformat(t.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        pass
    for fmt in FORMATOS_FECHA:
        try:
            return datetime.strptime(t, fmt)
        except ValueError:
            continue
    m = FECHA_RE.search(t)
    if m and m.group(1) != t:
        return parse_fecha(m.group(1))
    return None


def _texto(valor: Any) -> str | None:
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (str, int, float)):
        s = str(valor).strip()
        return s or None
    if isinstance(valor, dict):
        for k in CLAVES_TEXTO:
            for clave, v in valor.items():
                if clave.lower() == k:
                    t = _texto(v)
                    if t:
                        return t
    return None


def _recorrer(obj: Any, max_prof: int = 7) -> Iterator[tuple[str, Any]]:
    """Recorre dicts/listas en anchura y devuelve pares (clave, valor)."""
    cola: list[tuple[Any, int]] = [(obj, 0)]
    while cola:
        actual, prof = cola.pop(0)
        if prof > max_prof:
            continue
        if isinstance(actual, dict):
            for k, v in actual.items():
                yield str(k), v
                if isinstance(v, (dict, list)):
                    cola.append((v, prof + 1))
        elif isinstance(actual, list):
            for v in actual[:200]:
                if isinstance(v, (dict, list)):
                    cola.append((v, prof + 1))


def _buscar_valor(obj: Any, claves: set[str]) -> str | None:
    for k, v in _recorrer(obj):
        if k.lower() in claves:
            t = _texto(v)
            if t:
                return t
    return None


def _campo(d: dict, claves: tuple[str, ...]) -> str | None:
    bajo = {k.lower(): v for k, v in d.items()}
    for k in claves:
        if k in bajo:
            t = _texto(bajo[k])
            if t:
                return t
    return None


def _buscar_lista(obj: Any) -> list[dict]:
    candidata: list[dict] = []
    for k, v in _recorrer(obj):
        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            if k.lower() in CLAVES_MOVS:
                return v
            if not candidata and any(_campo(x, CLAVES_MOV_FECHA) for x in v) and any(
                _campo(x, CLAVES_MOV_DESC) for x in v
            ):
                candidata = v
    return candidata


def _movimientos(lista: list[dict]) -> list[dict]:
    movs = []
    for item in lista:
        mov = {
            "fecha": _campo(item, CLAVES_MOV_FECHA),
            "descripcion": _campo(item, CLAVES_MOV_DESC),
            "lugar": _campo(item, CLAVES_MOV_LUGAR),
        }
        if any(mov.values()):
            movs.append(mov)
    return ordenar_movimientos(movs)


def ordenar_movimientos(movs: list[dict]) -> list[dict]:
    if movs and all(parse_fecha(m.get("fecha")) for m in movs):
        return sorted(movs, key=lambda m: parse_fecha(m["fecha"]))
    return movs


def normalizar(payload: Any) -> dict[str, Any]:
    movs = _movimientos(_buscar_lista(payload))
    datos = {
        "estado_actual": _buscar_valor(payload, CLAVES_ESTADO),
        "agencia_origen": _buscar_valor(payload, CLAVES_ORIGEN),
        "agencia_destino": _buscar_valor(payload, CLAVES_DESTINO),
        "fecha_actualizacion": _buscar_valor(payload, CLAVES_FECHA),
        "movimientos": movs,
    }
    if movs:
        ultimo = movs[-1]
        datos["estado_actual"] = datos["estado_actual"] or ultimo.get("descripcion")
        datos["fecha_actualizacion"] = ultimo.get("fecha") or datos["fecha_actualizacion"]
    return datos


ETAPAS_SHALOM = (
    ("registrado", "Registrado"),
    ("origen", "En agencia de origen"),
    ("transito", "En tránsito"),
    ("destino", "En agencia de destino"),
    ("reparto", "En reparto"),
    ("entregado", "Entregado"),
)
CLAVES_ETAPA_LUGAR = ("agencia", "nombre", "lugar", "ubicacion", "sucursal", "terminal",
                      "local", "ciudad", "direccion", "agencia_nombre")
CAMPOS_GUIA = ("contenido", "monto", "montoAdicional", "tipo_pago", "estado_pago",
               "fecha_emision", "fecha_traslado", "tiempo_llegada", "aereo", "reparto",
               "entregado", "traslado_punto_pro")


def _data(obj: Any) -> dict | None:
    if isinstance(obj, dict) and isinstance(obj.get("data"), dict):
        return obj["data"]
    return None


def normalizar_shalom(candidatos: list[Any]) -> dict[str, Any] | None:
    """Formato real de shalom.com.pe/rastrea: bloque 'guía' + bloque de etapas."""
    guia = etapas = None
    msg_etapas = None
    for c in candidatos:
        d = _data(c)
        if not d:
            continue
        if "numero_orden" in d and guia is None:
            guia = d
        if any(k in d for k in ("transito", "registrado", "entregado")) and "origen" in d:
            etapas, msg_etapas = d, c.get("message")
    if etapas is None:
        return None

    movs = []
    for clave, nombre in ETAPAS_SHALOM:
        e = etapas.get(clave)
        if isinstance(e, dict) and e.get("fecha"):
            movs.append({
                "fecha": str(e["fecha"]),
                "descripcion": nombre,
                "lugar": _campo(e, CLAVES_ETAPA_LUGAR),
            })
    movs = ordenar_movimientos(movs)
    # La app nativa marca como "registrado" todo estado que no reconoce. Si el título
    # leído dice otra cosa, no se inventa esa etapa: se entrega el título tal cual.
    if (msg_etapas is not None and [m["descripcion"] for m in movs] == ["Registrado"]
            and "registr" not in str(msg_etapas).lower()):
        movs = []

    entregado = isinstance(etapas.get("entregado"), dict) and etapas["entregado"].get("fecha")
    estado = "Entregado" if entregado else (msg_etapas or (movs[-1]["descripcion"] if movs else None))

    def agencia(clave: str) -> str | None:
        e = etapas.get(clave)
        lugar = _campo(e, CLAVES_ETAPA_LUGAR) if isinstance(e, dict) else None
        if lugar:
            return lugar
        fuentes = [guia] if guia else []
        return _buscar_valor(fuentes, CLAVES_ORIGEN if clave == "origen" else CLAVES_DESTINO)

    detalles = {k: guia.get(k) for k in CAMPOS_GUIA if guia and k in guia} if guia else {}
    for k in ("demora", "solicitante_tipo", "tiene_cambio_destino", "tiene_devolucion_mercaderia", "mudanza"):
        if k in etapas and etapas[k] not in (None, ""):
            detalles[k] = etapas[k]
    transito = etapas.get("transito")
    if isinstance(transito, dict) and transito.get("carguero"):
        detalles["carguero"] = transito.get("carguero")

    return {
        "estado_actual": estado,
        "agencia_origen": agencia("origen"),
        "agencia_destino": agencia("destino"),
        "fecha_actualizacion": movs[-1]["fecha"] if movs else None,
        "movimientos": movs,
        "detalles": detalles or None,
    }


def puntaje(datos: dict[str, Any]) -> int:
    base = sum(1 for k in ("estado_actual", "agencia_origen", "agencia_destino") if datos.get(k))
    return base + 2 * len(datos.get("movimientos") or [])


def mensaje_de(payload: Any) -> str:
    if isinstance(payload, dict):
        partes = [str(payload.get(k)) for k in ("message", "mensaje", "error", "msg") if payload.get(k)]
        return " ".join(partes)
    return ""


def revisar_errores(payload: Any, http_status: int | None = None) -> None:
    """Lanza la excepción adecuada si la respuesta de Shalom indica error."""
    msg = mensaje_de(payload).lower()
    if any(f in msg for f in FRASES_SEGURIDAD):
        raise BloqueoDetectado(
            "Shalom rechazó la verificación de seguridad (reCAPTCHA o sesión).",
            detalle={"http_status": http_status, "mensaje": mensaje_de(payload)},
        )
    if any(f in msg for f in FRASES_NO_ENCONTRADO):
        raise EnvioNoEncontrado(
            "Shalom no encontró un envío con ese número de orden y código.",
            detalle={"mensaje": mensaje_de(payload)},
        )


def parse_texto(texto: str) -> dict[str, Any]:
    """Último recurso: interpreta el texto visible de la página de resultados."""
    lineas = [ln.strip() for ln in (texto or "").splitlines() if ln.strip()]

    def tras(etiqueta: str) -> str | None:
        patron = re.compile(rf"^{etiqueta}\s*[:\-]?\s*(.*)$", re.IGNORECASE)
        for i, ln in enumerate(lineas):
            m = patron.match(ln)
            if m:
                valor = m.group(1).strip() or (lineas[i + 1] if i + 1 < len(lineas) else "")
                return valor or None
        return None

    movs = []
    for i, ln in enumerate(lineas):
        m = FECHA_RE.search(ln)
        if not m:
            continue
        resto = (ln[: m.start()] + " " + ln[m.end():]).strip(" -|:\t")
        if not resto and i + 1 < len(lineas) and not FECHA_RE.search(lineas[i + 1]):
            resto = lineas[i + 1]
        if resto:
            movs.append({"fecha": m.group(1).strip(), "descripcion": resto, "lugar": None})
    movs = ordenar_movimientos(movs)
    datos = {
        "estado_actual": tras(r"estado(?:\s+actual)?"),
        "agencia_origen": tras(r"(?:agencia\s+(?:de\s+)?)?origen"),
        "agencia_destino": tras(r"(?:agencia\s+(?:de\s+)?)?destino"),
        "fecha_actualizacion": movs[-1]["fecha"] if movs else None,
        "movimientos": movs,
    }
    if movs and not datos["estado_actual"]:
        datos["estado_actual"] = movs[-1]["descripcion"]
    return datos


# --------------------------------------------------------------------------- cliente
class ShalomClient:
    def __init__(self) -> None:
        self._cache: TTLCache = TTLCache(maxsize=settings.cache_max, ttl=max(settings.cache_entregado_s, settings.cache_ttl_segundos))
        self._locks: dict[str, asyncio.Lock] = {}
        self._browser_sem = asyncio.Semaphore(1)  # un solo Chromium a la vez (512 MB)
        self._http_pausa_hasta = 0.0
        self._bearer: str | None = None
        self._bearer_expira = 0.0
        self._ultimo_stealth = "sin aplicar"
        self._navegador_info = "sin abrir"
        self._inicio = time.time()
        self.worker = WorkerHub()
        self.regulador = Regulador()
        self._eventos: deque = deque(maxlen=50)
        self._contadores: Counter = Counter()

    # ---------------- API pública
    async def rastrear(self, numero: str, codigo: str, forzar: bool = False) -> dict[str, Any]:
        """forzar=True ignora la caché (rondas de seguimiento); sigue sujeto al regulador."""
        t0 = time.perf_counter()
        try:
            resultado = await self._rastrear_con_cache(numero, codigo, forzar)
        except ShalomError as e:
            self._registrar(numero, t0, False, tipo=type(e).__name__,
                            status=e.status_code, mensaje=e.mensaje)
            raise
        except Exception as e:
            self._registrar(numero, t0, False, tipo=type(e).__name__, status=500, mensaje=str(e)[:200])
            raise
        self._registrar(numero, t0, True, metodo=resultado.get("metodo"),
                        desde_cache=resultado.get("desde_cache"),
                        mensaje=resultado.get("estado_actual"))
        return resultado

    def _registrar(self, numero: str, t0: float, ok: bool, **extra: Any) -> None:
        self._contadores["total"] += 1
        self._contadores["ok" if ok else "error"] += 1
        clave = extra.get("metodo") if ok else extra.get("tipo")
        if ok and extra.get("desde_cache"):
            clave = "cache"
        self._contadores[f"{'ok' if ok else 'error'}:{clave}"] += 1
        self._eventos.appendleft({
            "hora": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "orden": ("•••" + numero[-3:]) if len(numero) > 3 else numero,
            "ok": ok,
            "duracion_ms": int((time.perf_counter() - t0) * 1000),
            **{k: v for k, v in extra.items() if v is not None},
        })

    def estado(self) -> dict[str, Any]:
        return {
            "version": settings.version,
            "uptime_s": int(time.time() - self._inicio),
            "modo_conexion": settings.modo_conexion,
            "http_en_pausa": self.http_en_pausa(),
            "http_pausa_restante_s": max(0, int(self._http_pausa_hasta - time.time())),
            "navegador": self._navegador_info if self._navegador_info != "sin abrir"
            else f"{settings.browser_channel or 'chromium'} (aún no abierto)",
            "sesion_pro_configurada": bool(settings.shalom_email and settings.shalom_password),
            "sesion_pro_activa": bool(self._bearer and time.time() < self._bearer_expira),
            "api_key_activa": bool(settings.api_key),
            "navegador_servidor": settings.navegador_servidor,
            "worker": self.worker.estado(),
            "cache": {"entradas": len(self._cache), "ttl_s": settings.cache_ttl_segundos,
                      "ttl_entregado_s": settings.cache_entregado_s},
            "ritmo": self.regulador.estado(),
            "limites": {"timeout_total_navegador_s": settings.browser_total_timeout_s,
                        "timeout_paso_navegador_ms": settings.browser_timeout_ms,
                        "timeout_http_s": settings.http_timeout,
                        "bloquear_css": settings.bloquear_css},
            "urls": {"pagina": settings.tracking_page_url, "busqueda": settings.api_buscar_url,
                     "login": settings.login_url},
            "contadores": dict(self._contadores),
            "eventos": list(self._eventos),
        }

    @staticmethod
    def _ttl_para(resultado: dict[str, Any]) -> int:
        """Lo entregado no cambia: se guarda 24 h. El resto, 30 min."""
        estado = str(resultado.get("estado_actual") or "").lower()
        if "entregado" in estado:
            return settings.cache_entregado_s
        return max(settings.cache_ttl_min_s, settings.cache_ttl_segundos)

    def _de_cache(self, clave: str) -> dict[str, Any] | None:
        item = self._cache.get(clave)
        if item is None:
            return None
        expira, resultado = item
        if time.time() >= expira:
            self._cache.pop(clave, None)
            return None
        return {**resultado, "desde_cache": True}

    async def _rastrear_con_cache(self, numero: str, codigo: str, forzar: bool = False) -> dict[str, Any]:
        clave = f"{numero}|{codigo}".upper()
        hit = None if forzar else self._de_cache(clave)
        if hit:
            return hit
        lock = self._locks.setdefault(clave, asyncio.Lock())
        try:
            async with lock:
                hit = None if forzar else self._de_cache(clave)
                if hit:
                    return hit
                resultado = await self._rastrear_sin_cache(numero, codigo)
                self._cache[clave] = (time.time() + self._ttl_para(resultado), resultado)
                return {**resultado, "desde_cache": False}
        finally:
            if not lock.locked():
                self._locks.pop(clave, None)

    def http_en_pausa(self) -> bool:
        return time.time() < self._http_pausa_hasta

    async def cerrar(self) -> None:
        self._cache.clear()
        self._locks.clear()

    # ---------------- orquestación
    async def _rastrear_sin_cache(self, numero: str, codigo: str) -> dict[str, Any]:
        modo = settings.modo_conexion
        intentos: list[str] = []

        # Con teléfono worker configurado no se hacen intentos HTTP directos: Shalom los
        # rechaza siempre (exige el token del navegador) y solo sumarían peticiones inútiles.
        usar_http = modo == "http" or (modo == "auto" and not settings.worker_key)
        if usar_http and not (modo == "auto" and self.http_en_pausa()):
            await self._turno()
            try:
                payload = await self._via_http(numero, codigo)
                datos = normalizar(payload)
                if puntaje(datos) > 0:
                    self.regulador.exito()
                    return self._armar(numero, codigo, datos, "curl_cffi", payload)
                raise _NecesitaNavegador("respuesta HTTP sin datos reconocibles")
            except _NecesitaNavegador as e:
                intentos.append(f"curl_cffi: {e}")
                self._http_pausa_hasta = time.time() + settings.pausa_http_segundos
                log.info("HTTP insuficiente (%s); se usará navegador", e)
        elif modo == "auto" and usar_http:
            intentos.append("curl_cffi: en pausa por bloqueo reciente")

        if modo == "http":
            raise BloqueoDetectado(
                "El método HTTP no pudo obtener datos y MODO_CONEXION=http.", detalle=intentos
            )

        if modo in ("auto", "worker"):
            if self.worker.online():
                await self._turno()
                return await self._rastrear_worker(numero, codigo, intentos)
            intentos.append("worker: teléfono desconectado")
            if modo == "worker" or not settings.navegador_servidor:
                raise BloqueoDetectado(
                    "El teléfono worker no está conectado. Abre la app Shalom Worker "
                    "en el teléfono dedicado.",
                    detalle=intentos,
                )
        await self._turno()
        return await self._rastrear_navegador(numero, codigo, intentos)

    async def _turno(self) -> None:
        """Respeta el ritmo y los topes; si toca esperar mucho, aplaza con 429."""
        try:
            self.regulador.revisar()
            await self.regulador.turno()
        except Enfriamiento as e:
            raise EnfriamientoShalom(e.motivo, e.espera_s, e.tipo) from e

    async def _rastrear_worker(self, numero: str, codigo: str, intentos: list[str]) -> dict:
        try:
            r = await self.worker.ejecutar(numero, codigo, settings.worker_timeout_s)
        except asyncio.TimeoutError as e:
            raise ShalomError(
                f"El teléfono no respondió en {settings.worker_timeout_s} s.",
                detalle={"intentos": intentos}, status_code=504,
            ) from e
        if not r.get("ok"):
            raise ShalomError(
                f"El teléfono reportó un error: {r.get('error')}",
                detalle={"intentos": intentos}, status_code=502,
            )
        d = r.get("datos") or {}
        try:
            resultado = self._procesar(
                numero, codigo, d.get("capturas") or [], d.get("crudo"), d.get("status"),
                d.get("texto") or "", intentos, "worker",
            )
        except BloqueoDetectado as e:
            espera = self.regulador.rechazo(e.mensaje[:80])
            raise EnfriamientoShalom(
                f"Shalom pidió calma ({e.mensaje}). Se consulta de nuevo en {max(1, espera // 60)} min.",
                espera, "rechazo",
            ) from e
        except EnvioNoEncontrado:
            self.regulador.exito()  # Shalom respondió con normalidad
            raise
        self.regulador.exito()
        return resultado

    def _armar(self, numero: str, codigo: str, datos: dict, metodo: str, crudo: Any) -> dict:
        return {
            "ok": True,
            "numero_orden": numero,
            "codigo": codigo,
            **datos,
            "metodo": metodo,
            "consultado_en": datetime.now(timezone.utc),
            "datos_crudos": crudo if settings.incluir_datos_crudos else None,
        }

    # ---------------- método 1: curl_cffi
    def _headers_nav(self) -> dict[str, str]:
        return {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "es-PE,es;q=0.9,en;q=0.8",
        }

    async def _via_http(self, numero: str, codigo: str) -> Any:
        async with AsyncSession(impersonate=settings.impersonate, timeout=settings.http_timeout) as s:
            try:
                r = await s.get(settings.tracking_page_url, headers=self._headers_nav())
            except Exception as e:
                raise _NecesitaNavegador(f"no se pudo abrir la página: {e}") from e
            retos = detectar_retos(r.text)
            if r.status_code in (403, 429, 503) or RETOS_DUROS.intersection(retos):
                raise _NecesitaNavegador(f"HTTP {r.status_code}, retos={retos}")

            cookies = cookies_a_dict(s)
            headers = {
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "es-PE,es;q=0.9",
                "Content-Type": "application/json",
                "Origin": settings.base_url,
                "Referer": settings.tracking_page_url,
                "X-Requested-With": "XMLHttpRequest",
            }
            csrf = extraer_csrf(r.text, cookies)
            if csrf:
                headers["X-CSRF-TOKEN"] = csrf
                headers["X-XSRF-TOKEN"] = csrf
            if self._bearer and time.time() < self._bearer_expira:
                headers["Authorization"] = f"Bearer {self._bearer}"

            if settings.session_url:
                try:
                    rs = await s.get(settings.session_url, headers=headers)
                    if rs.status_code == 200:
                        js = rs.json()
                        token = js.get("csrf") if isinstance(js, dict) else None
                        if token:
                            headers["X-Proxy-Token"] = str(token)
                except Exception as e:
                    log.debug("session_url no disponible: %s", e)

            cuerpo = {"numero": numero, "codigo": codigo, "ose_id": "", "recaptcha_token": ""}
            try:
                r2 = await s.post(settings.api_buscar_url, json=cuerpo, headers=headers)
            except Exception as e:
                raise _NecesitaNavegador(f"error en POST de búsqueda: {e}") from e

            try:
                data = r2.json()
            except Exception:
                raise _NecesitaNavegador(f"HTTP {r2.status_code}: respuesta no JSON")

            if isinstance(data, dict) and data.get("encrypted"):
                raise _NecesitaNavegador("respuesta cifrada; la descifra el JS de la web")
            try:
                revisar_errores(data, r2.status_code)
            except BloqueoDetectado as e:
                raise _NecesitaNavegador(e.mensaje) from e
            if r2.status_code in (401, 403, 419, 429):
                raise _NecesitaNavegador(f"HTTP {r2.status_code}")
            if r2.status_code >= 400 and not isinstance(data, dict):
                raise _NecesitaNavegador(f"HTTP {r2.status_code}")
            return data

    # ---------------- método 2: Playwright
    async def _rastrear_navegador(self, numero: str, codigo: str, intentos: list[str]) -> dict:
        try:
            capturas, crudo, status, texto = await asyncio.wait_for(
                self._via_browser(numero, codigo), timeout=settings.browser_total_timeout_s
            )
        except asyncio.TimeoutError as e:
            raise ShalomError(
                f"El navegador superó {settings.browser_total_timeout_s} s sin terminar. "
                "Render Free solo da 0.1 CPU y Chromium va muy lento.",
                detalle={"intentos": intentos},
                status_code=504,
            ) from e
        return self._procesar(numero, codigo, capturas, crudo, status, texto, intentos, "playwright")

    def _procesar(self, numero: str, codigo: str, capturas: list, crudo: Any,
                  status: int | None, texto: str, intentos: list[str], metodo: str) -> dict:
        candidatos: list[Any] = [c for c in capturas if isinstance(c, (dict, list))]
        if crudo is not None and not (isinstance(crudo, dict) and crudo.get("encrypted")):
            candidatos.append(crudo)
            revisar_errores(crudo, status)
        for c in candidatos:
            revisar_errores(c, status)

        especifico = normalizar_shalom(candidatos)
        if especifico and especifico["movimientos"]:
            return self._armar(numero, codigo, especifico, metodo, candidatos)

        mejor, mejor_payload, mejor_puntaje = None, None, 0
        for c in candidatos:
            d = normalizar(c)
            p = puntaje(d)
            if p > mejor_puntaje:
                mejor, mejor_payload, mejor_puntaje = d, c, p
        if mejor:
            return self._armar(numero, codigo, mejor, metodo, mejor_payload)

        bajo = (texto or "").lower()
        if any(f in bajo for f in FRASES_SEGURIDAD) and status and status >= 400:
            raise BloqueoDetectado(
                "Shalom rechazó la verificación reCAPTCHA del navegador automatizado.",
                detalle={"http_status": status, "intentos": intentos},
            )
        if any(f in bajo for f in FRASES_NO_ENCONTRADO):
            raise EnvioNoEncontrado("Shalom no encontró un envío con esos datos.")

        datos = parse_texto(texto)
        if puntaje(datos) > 0:
            return self._armar(numero, codigo, datos, metodo, {"texto": texto[:5000]})

        raise ShalomError(
            "No se pudieron extraer datos del rastreo.",
            detalle={
                "http_status_busqueda": status,
                "intentos": intentos,
                "texto_pagina": (texto or "")[:800],
            },
        )

    async def _via_browser(self, numero: str, codigo: str) -> tuple[list, Any, int | None, str]:
        try:
            from playwright.async_api import TimeoutError as PWTimeout
            from playwright.async_api import async_playwright
        except ImportError as e:
            raise BloqueoDetectado("Playwright no está instalado en el servidor.") from e

        async with self._browser_sem:
            async with async_playwright() as p:
                browser = await self._lanzar(p)
                try:
                    context, page = await self._nuevo_contexto(browser)

                    if settings.shalom_email and settings.shalom_password:
                        await self._login(page, PWTimeout)

                    await page.goto(
                        settings.tracking_page_url,
                        wait_until="domcontentloaded",
                        timeout=settings.browser_timeout_ms,
                    )
                    await self._esperar_recaptcha(page)

                    campo_num = page.locator(settings.sel_numero).first
                    campo_cod = page.locator(settings.sel_codigo).first
                    try:
                        await campo_num.wait_for(state="visible", timeout=15000)
                    except PWTimeout as e:
                        texto = await page.inner_text("body")
                        raise BloqueoDetectado(
                            "No se encontró el formulario de rastreo (¿requiere sesión o cambió la web?).",
                            detalle={"url": page.url, "texto_pagina": texto[:600],
                                     "retos": detectar_retos(await page.content())},
                        ) from e
                    await campo_num.click()
                    await campo_num.type(numero, delay=random.randint(40, 90))
                    await campo_cod.click()
                    await campo_cod.type(codigo, delay=random.randint(40, 90))

                    status, crudo = None, None
                    try:
                        async with page.expect_response(
                            lambda r: settings.api_buscar_fragmento in r.url
                            and r.request.method == "POST",
                            timeout=settings.browser_timeout_ms,
                        ) as info:
                            await self._enviar(page, settings.sel_boton_buscar, campo_cod)
                        resp = await info.value
                        status = resp.status
                        try:
                            crudo = await resp.json()
                        except Exception:
                            crudo = None
                    except PWTimeout:
                        log.warning("No se observó la petición de búsqueda; se leerá la página")

                    await page.wait_for_timeout(2000)  # deja que la web descifre y pinte
                    capturas = await page.evaluate("window.__shalomCapturas || []")
                    texto = await page.inner_text("body")
                    return capturas, crudo, status, texto
                finally:
                    await browser.close()

    async def _lanzar(self, p):
        """Abre Google Chrome real (channel=chrome). Si no está, intenta el Chromium de Playwright."""
        errores = []
        canales = [settings.browser_channel] if settings.browser_channel else []
        canales.append("")  # respaldo: Chromium de Playwright, si estuviera instalado
        for canal in canales:
            try:
                kwargs = {"headless": True, "args": CHROMIUM_ARGS}
                if canal:
                    kwargs["channel"] = canal
                browser = await p.chromium.launch(**kwargs)
                nombre = "Google Chrome" if canal == "chrome" else (canal or "Chromium")
                self._navegador_info = f"{nombre} {browser.version}"
                return browser
            except Exception as e:
                errores.append(f"{canal or 'chromium'}: {str(e).splitlines()[0][:200]}")
        raise BloqueoDetectado("No se pudo abrir el navegador en el servidor.", detalle=errores)

    @staticmethod
    def _user_agent(browser) -> str:
        if settings.user_agent:
            return settings.user_agent
        mayor = (browser.version or "131").split(".")[0]
        return (f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                f"Chrome/{mayor}.0.0.0 Safari/537.36")

    async def _nuevo_contexto(self, browser):
        context = await browser.new_context(
            user_agent=self._user_agent(browser),
            locale="es-PE",
            timezone_id="America/Lima",
            viewport={"width": 1280, "height": 800},
            java_script_enabled=True,
        )
        await context.add_init_script(HOOK_JS)
        await context.route("**/*", self._filtrar_recursos)
        page = await context.new_page()
        self._ultimo_stealth = await self._aplicar_stealth(context, page)
        page.set_default_timeout(settings.browser_timeout_ms)
        return context, page

    @staticmethod
    async def _filtrar_recursos(route) -> None:
        req = route.request
        tipos = {"image", "media", "font"}
        if settings.bloquear_css:
            tipos.add("stylesheet")
        if req.resource_type in tipos or any(d in req.url for d in DOMINIOS_BLOQUEADOS):
            await route.abort()
        else:
            await route.continue_()

    @staticmethod
    async def _aplicar_stealth(context, page) -> str:
        try:
            from playwright_stealth import Stealth  # playwright-stealth >= 2.0

            await Stealth().apply_stealth_async(context)
            return "playwright-stealth v2"
        except ImportError:
            pass
        except Exception as e:
            log.debug("Stealth v2 falló: %s", e)
        try:
            from playwright_stealth import stealth_async  # playwright-stealth 1.x

            await stealth_async(page)
            return "playwright-stealth v1"
        except Exception:
            await context.add_init_script(STEALTH_MANUAL_JS)
            return "stealth manual"

    @staticmethod
    async def _esperar_recaptcha(page) -> None:
        try:
            await page.wait_for_function(
                "() => !!(window.grecaptcha && (window.grecaptcha.execute || "
                "(window.grecaptcha.enterprise && window.grecaptcha.enterprise.execute)))",
                timeout=6000,
            )
        except Exception:
            pass
        # interacción ligera: reCAPTCHA v3 puntúa mejor con actividad humana
        for _ in range(4):
            await page.mouse.move(random.randint(100, 1100), random.randint(100, 700), steps=8)
            await page.wait_for_timeout(random.randint(150, 400))
        await page.mouse.wheel(0, random.randint(150, 400))
        await page.wait_for_timeout(800)

    @staticmethod
    async def _enviar(page, selector_boton: str, campo_fallback) -> None:
        boton = page.locator(selector_boton).first
        if await boton.count() > 0:
            await boton.click()
        else:
            await campo_fallback.press("Enter")

    async def _login(self, page, PWTimeout) -> bool:
        if self._bearer and time.time() < self._bearer_expira:
            return True
        await page.goto(settings.login_url, wait_until="domcontentloaded",
                        timeout=settings.browser_timeout_ms)
        await self._esperar_recaptcha(page)
        email = page.locator(settings.sel_email).first
        password = page.locator(settings.sel_password).first
        if await email.count() == 0 or await password.count() == 0:
            log.warning("Formulario de login no encontrado en %s", page.url)
            return False
        await email.click()
        await email.type(settings.shalom_email, delay=random.randint(30, 70))
        await password.click()
        await password.type(settings.shalom_password, delay=random.randint(30, 70))
        ok = False
        try:
            async with page.expect_response(
                lambda r: settings.api_login_fragmento in r.url and r.request.method == "POST",
                timeout=25000,
            ) as info:
                await self._enviar(page, settings.sel_boton_login, password)
            resp = await info.value
            ok = resp.status < 400
            try:
                js = await resp.json()
                if isinstance(js, dict) and isinstance(js.get("token"), str):
                    self._bearer = js["token"]
            except Exception:
                pass
        except PWTimeout:
            log.warning("No se observó la respuesta de login")
        await page.wait_for_timeout(1500)
        if not self._bearer:
            self._bearer = await page.evaluate(TOKEN_JS)
        if self._bearer:
            self._bearer_expira = time.time() + 25 * 60  # Shalom da 30 min
        log.info("Login Shalom Pro: %s", "correcto" if ok else "no confirmado")
        return ok

    # ---------------- diagnóstico
    async def debug_conexion(self, navegador: bool = False, probar_api: bool = False) -> dict:
        objetivos = []
        prueba_api = None
        async with AsyncSession(impersonate=settings.impersonate, timeout=settings.http_timeout) as s:
            for url in dict.fromkeys([settings.base_url, settings.tracking_page_url]):
                t0 = time.perf_counter()
                try:
                    r = await s.get(url, headers=self._headers_nav(), allow_redirects=True)
                    html = r.text or ""
                    cookies = cookies_a_dict(s)
                    titulo = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
                    objetivos.append({
                        "url": url,
                        "status": r.status_code,
                        "url_final": str(r.url),
                        "tiempo_ms": int((time.perf_counter() - t0) * 1000),
                        "servidor": r.headers.get("server"),
                        "content_type": r.headers.get("content-type"),
                        "cookies": {k: _enmascarar(v) for k, v in cookies.items()},
                        "retos_detectados": detectar_retos(html),
                        "recaptcha_sitekey": extraer_sitekey(html),
                        "csrf_encontrado": bool(extraer_csrf(html, cookies)),
                        "titulo": titulo.group(1).strip()[:200] if titulo else None,
                        "fragmento_html": html[:1500],
                    })
                except Exception as e:
                    objetivos.append({"url": url, "error": f"{type(e).__name__}: {e}",
                                      "tiempo_ms": int((time.perf_counter() - t0) * 1000)})

            if probar_api:
                try:
                    r = await s.post(
                        settings.api_buscar_url,
                        json={"numero": "0", "codigo": "0", "ose_id": "", "recaptcha_token": ""},
                        headers={"Accept": "application/json", "Content-Type": "application/json",
                                 "Origin": settings.base_url, "Referer": settings.tracking_page_url},
                    )
                    prueba_api = {"url": settings.api_buscar_url, "status": r.status_code,
                                  "respuesta": (r.text or "")[:800]}
                except Exception as e:
                    prueba_api = {"url": settings.api_buscar_url, "error": str(e)}

        resultado = {
            "impersonate": settings.impersonate,
            "modo_conexion": settings.modo_conexion,
            "http_en_pausa": self.http_en_pausa(),
            "objetivos": objetivos,
            "prueba_api": prueba_api,
            "navegador": None,
        }
        if navegador:
            try:
                resultado["navegador"] = await asyncio.wait_for(
                    self._debug_navegador(), timeout=settings.browser_total_timeout_s
                )
            except asyncio.TimeoutError:
                resultado["navegador"] = {
                    "error": f"Chromium no terminó en {settings.browser_total_timeout_s} s "
                    "(Render Free = 0.1 CPU)"
                }
        return resultado

    async def _debug_navegador(self) -> dict:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            return {"error": "Playwright no instalado"}
        t0 = time.perf_counter()
        async with self._browser_sem:
            try:
                async with async_playwright() as p:
                    browser = await self._lanzar(p)
                    try:
                        context, page = await self._nuevo_contexto(browser)
                        stealth = self._ultimo_stealth
                        resp = await page.goto(settings.tracking_page_url,
                                               wait_until="domcontentloaded",
                                               timeout=settings.browser_timeout_ms)
                        await self._esperar_recaptcha(page)
                        html = await page.content()
                        cookies = await context.cookies()
                        return {
                            "status": resp.status if resp else None,
                            "url_final": page.url,
                            "titulo": await page.title(),
                            "navegador": self._navegador_info,
                            "stealth": stealth,
                            "webdriver": await page.evaluate("navigator.webdriver"),
                            "grecaptcha_cargado": await page.evaluate("typeof window.grecaptcha !== 'undefined'"),
                            "formulario_numero": await page.locator(settings.sel_numero).count(),
                            "formulario_codigo": await page.locator(settings.sel_codigo).count(),
                            "cookies": {c["name"]: _enmascarar(c["value"]) for c in cookies},
                            "retos_detectados": detectar_retos(html),
                            "tiempo_ms": int((time.perf_counter() - t0) * 1000),
                        }
                    finally:
                        await browser.close()
            except Exception as e:
                return {"error": f"{type(e).__name__}: {e}",
                        "tiempo_ms": int((time.perf_counter() - t0) * 1000)}
