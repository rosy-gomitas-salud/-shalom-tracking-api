import asyncio
import os
import tempfile
import hashlib
import json
import re
import time
import unicodedata
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from cachetools import TTLCache
from playwright.async_api import async_playwright, Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout

from app.config import settings
from app.schemas import Diagnostico, Movimiento, RastreoEntrada, RastreoSalida

class TrackerError(Exception):
    def __init__(self, status: int, code: str, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.retry_after = status, code, message, retry_after

ORDER_SELECTORS = ('input[placeholder*="orden" i]:not([placeholder*="código" i]):not([placeholder*="codigo" i])', 'input[name="numero_orden"]', 'input[name="orden"]', 'input[id="numero_orden"]', 'input[placeholder*="número" i]', 'input[placeholder*="n.º" i]')
CODE_SELECTORS = ('input[placeholder*="código" i]', 'input[placeholder*="codigo" i]', 'input[name="codigo"]', 'input[name="codigo_orden"]', 'input[id="codigo"]')
BUTTON_SELECTORS = ('button:has-text("Buscar")', 'button:has-text("Rastrear")', 'button:has-text("Consultar")', 'button:has-text("Rastrea")', 'input[type="submit"]', 'button[type="submit"]')
ALLOWED_HOSTS = {'shalom.pe', 'www.shalom.pe', 'shalom.com.pe', 'www.shalom.com.pe', 'rastrea.shalom.pe'}
JSON_MAX_BYTES = 256_000
LIMA = ZoneInfo('America/Lima')

def normalized(value):
    return re.sub(r'[^a-z0-9]+', '', unicodedata.normalize('NFKD', str(value)).encode('ascii', 'ignore').decode().lower())

def allowed_url(url):
    parsed = urlsplit(url)
    return parsed.scheme == 'https' and parsed.hostname in ALLOWED_HOSTS and parsed.port in (None, 443)

def safe_url(url):
    parsed = urlsplit(url)
    return f'{parsed.scheme}://{parsed.netloc}{parsed.path}'

def pick(obj, *names):
    if not isinstance(obj, dict):
        return None
    index = {normalized(k): v for k, v in obj.items()}
    for name in names:
        value = index.get(normalized(name))
        if value is not None and value != '':
            return value
    return None

def clean(value):
    if isinstance(value, dict):
        value = pick(value, 'nombre', 'descripcion', 'agencia', 'estado')
    if not isinstance(value, str):
        return None
    return ' '.join(value.split())[:240] or None

def parse_date(value):
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return dt if dt.tzinfo else dt.replace(tzinfo=LIMA)
    except ValueError:
        pass
    for fmt in ('%d/%m/%Y %H:%M:%S', '%d/%m/%Y %H:%M', '%d/%m/%Y', '%d-%m-%Y %H:%M', '%d-%m-%Y'):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=LIMA)
        except ValueError:
            continue
    return None

def build_result(order, state, origin, destination, updated, movements, source):
    if not state:
        return None
    ordered = bool(movements) and all(m.fecha_hora is not None for m in movements)
    if ordered:
        movements = sorted(movements, key=lambda m: m.fecha_hora)
    return RastreoSalida(numero_orden=order, estado_actual=state,
        agencia_origen=origin, agencia_destino=destination,
        fecha_actualizacion=updated, movimientos=movements,
        consultado_en=datetime.now(timezone.utc), fuente=source,
        movimientos_ordenados=ordered,
        datos_completos=bool(origin and destination and updated and movements and ordered))

def parse_json(payload, order):
    # Accept only records explicitly matching the requested order.
    queue = [payload]
    for _ in range(150):
        if not queue:
            break
        node = queue.pop(0)
        if isinstance(node, list):
            queue.extend(node[:50])
            continue
        if not isinstance(node, dict):
            continue
        queue.extend(v for v in node.values() if isinstance(v, (dict, list)))
        number = pick(node, 'numero_orden', 'nro_orden', 'num_orden', 'orden', 'numeroOrden', 'order_number')
        if not isinstance(number, (str, int)) or str(number) != order:
            continue
        state = clean(pick(node, 'estado_actual', 'estado_verificado', 'estado_envio', 'estado', 'status'))
        origin = clean(pick(node, 'agencia_origen', 'origen'))
        destination = clean(pick(node, 'agencia_destino', 'destino'))
        if not state or not (origin or destination):
            continue
        updated = parse_date(pick(node, 'fecha_actualizacion', 'ultima_actualizacion', 'updated_at'))
        history = pick(node, 'movimientos', 'historial', 'seguimiento', 'tracking_history')
        movements = []
        if isinstance(history, list):
            for row in history[:200]:
                event = clean(pick(row, 'estado', 'descripcion', 'evento', 'movimiento', 'status'))
                date = clean(pick(row, 'fecha_hora', 'fecha', 'created_at', 'timestamp'))
                if event:
                    movements.append(Movimiento(estado=event, agencia=clean(pick(row, 'agencia', 'ubicacion', 'sede')), fecha_hora=parse_date(date), fecha_original=date))
        return build_result(order, state, origin, destination, updated, movements, 'chrome_json')
    return None

def parse_html(body, tables, order):
    labels = {'estado': ('Estado actual', 'Estado verificado', 'Estado del envío', 'Estado del envio', 'Estado'),
              'origen': ('Agencia de origen', 'Agencia origen', 'Origen'),
              'destino': ('Agencia de destino', 'Agencia destino', 'Destino'),
              'fecha': ('Fecha de actualización', 'Fecha de actualizacion', 'Última actualización', 'Ultima actualizacion')}
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    all_labels = {normalized(label) for group in labels.values() for label in group}
    values = {}
    for key, choices in labels.items():
        for label in choices:
            for i, line in enumerate(lines):
                if normalized(line.rstrip(':')) == normalized(label) and i + 1 < len(lines):
                    candidate = lines[i+1]
                else:
                    match = re.match(r'^' + re.escape(label) + r'\s*:\s*(.+)$', line, re.I)
                    candidate = match.group(1) if match else None
                if candidate and normalized(candidate.rstrip(':')) not in all_labels:
                    values[key] = clean(candidate)
                    break
            if key in values:
                break
    if not values.get('estado') or not (values.get('origen') or values.get('destino')):
        return None
    if not re.search(r'(?<!\d)' + re.escape(order) + r'(?!\d)', body):
        return None
    movements = []
    for table in tables:
        if not table:
            continue
        headers = [normalized(cell) for cell in table[0]]
        event_idx = next((i for i, h in enumerate(headers) if h in {'estado','evento','movimiento','descripcion'}), None)
        date_idx = next((i for i, h in enumerate(headers) if h in {'fecha','fechahora','fechayhora'}), None)
        agency_idx = next((i for i, h in enumerate(headers) if h in {'agencia','ubicacion','sede'}), None)
        if event_idx is None or date_idx is None:
            continue
        for row in table[1:201]:
            if len(row) <= max(event_idx, date_idx):
                continue
            event, date = clean(row[event_idx]), clean(row[date_idx])
            if event:
                agency = clean(row[agency_idx]) if agency_idx is not None and len(row) > agency_idx else None
                movements.append(Movimiento(estado=event, agencia=agency, fecha_hora=parse_date(date), fecha_original=date))
    return build_result(order, values.get('estado'), values.get('origen'), values.get('destino'), parse_date(values.get('fecha')), movements, 'chrome_html')

class ChromeTracker:
    def __init__(self):
        self.lock = asyncio.Semaphore(1)
        self.cache = TTLCache(maxsize=settings.cache_max_entries, ttl=settings.cache_ttl_seconds)
        self.next_request = 0.0
        self.blocked_until = 0.0

    def blocked(self):
        self.blocked_until = time.monotonic() + settings.challenge_cooldown_seconds
        return TrackerError(503, 'SHALOM_BLOQUEADO', 'Shalom restringió el acceso o requiere una verificación humana. Utiliza su portal oficial.', settings.challenge_cooldown_seconds)

    @asynccontextmanager
    async def slot(self):
        try:
            await asyncio.wait_for(self.lock.acquire(), timeout=settings.queue_timeout_seconds)
        except TimeoutError as exc:
            raise TrackerError(429, 'NAVEGADOR_OCUPADO', 'Hay otra consulta en curso.', 5) from exc
        try:
            yield
        finally:
            self.next_request = time.monotonic() + settings.request_interval_seconds
            self.lock.release()

    def check_cooldown(self):
        remaining = self.blocked_until - time.monotonic()
        if remaining > 0:
            raise TrackerError(503, 'PAUSA_SHALOM', 'Acceso a Shalom temporalmente pausado tras una restricción.', max(1, int(remaining)))
        remaining = self.next_request - time.monotonic()
        if remaining > 0:
            raise TrackerError(429, 'ESPERA_ENTRE_CONSULTAS', 'Espera antes de consultar nuevamente.', max(1, int(remaining + 1)))

    @asynccontextmanager
    async def browser_page(self):
        browser = None
        context = None
        runtime = tempfile.TemporaryDirectory(prefix='chrome-runtime-')
        for folder in ('config', 'cache', 'data', 'run'):
            os.mkdir(os.path.join(runtime.name, folder), mode=0o700)
        browser_env = {**os.environ, 'HOME': '/home/appuser', 'XDG_CONFIG_HOME': os.path.join(runtime.name, 'config'), 'XDG_CACHE_HOME': os.path.join(runtime.name, 'cache'), 'XDG_DATA_HOME': os.path.join(runtime.name, 'data'), 'XDG_RUNTIME_DIR': os.path.join(runtime.name, 'run')}
        try:
            async with async_playwright() as p:
                try:
                    browser = await p.chromium.launch(channel='chrome', headless=True, args=['--headless=new', '--disable-dev-shm-usage', '--disable-gpu', '--disable-extensions'], chromium_sandbox=settings.chrome_sandbox, env=browser_env, timeout=settings.navigation_timeout_ms)
                    context = await browser.new_context(locale='es-PE', timezone_id='America/Lima', viewport={'width': 1024, 'height': 768}, accept_downloads=False, service_workers='block')
                    if settings.block_heavy_resources:
                        async def route_handler(route):
                            if route.request.resource_type in {'image', 'font', 'media'}:
                                await route.abort()
                            else:
                                await route.continue_()
                        await context.route('**/*', route_handler)
                    page = await context.new_page()
                    page.set_default_timeout(5000)
                    yield browser, page
                finally:
                    try:
                        if context:
                            await context.close()
                    finally:
                        if browser:
                            await browser.close()
        except PlaywrightTimeout as exc:
            raise TrackerError(504, 'CHROME_TIMEOUT', 'Chrome o Shalom tardó demasiado en responder.') from exc
        except PlaywrightError as exc:
            import logging
            detail = str(exc).lower()
            markers = ('no usable sandbox', 'failed to move to new namespace', 'operation not permitted', 'sandbox', 'executable doesn\'t exist', 'permission denied', 'error while loading shared libraries', 'out of memory', 'target closed', 'target page, context or browser has been closed', 'sigkill', 'sigtrap')
            logging.getLogger('uvicorn.error').warning('CHROME_DIAGNOSTIC %s', ', '.join(m for m in markers if m in detail) or 'unclassified playwright failure')
            if browser is None:
                for line in str(exc).splitlines():
                    if '[err]' in line or 'FATAL:' in line or 'ERROR:' in line:
                        logging.getLogger('uvicorn.error').warning('CHROME_STARTUP_STDERR %s', line[:500])
            raise TrackerError(502, 'CHROME_ERROR', 'No fue posible ejecutar o comunicar Chrome. Revisa los logs de infraestructura y la configuración del sandbox.') from exc
        finally:
            runtime.cleanup()

    async def navigate(self, page):
        if not allowed_url(settings.shalom_url):
            raise TrackerError(500, 'URL_INVALIDA', 'La URL de Shalom no está autorizada.')
        response = await page.goto(settings.shalom_url, wait_until='domcontentloaded', timeout=settings.navigation_timeout_ms)
        status = response.status if response else None
        await self.check_page(page, status)
        return status

    async def check_page(self, page, status=None):
        if status in (401, 403, 429):
            raise self.blocked()
        if status is not None and status >= 400:
            raise TrackerError(502, 'SHALOM_HTTP', f'Shalom devolvió HTTP {status}.')
        if not allowed_url(page.url):
            raise TrackerError(502, 'REDIRECCION_NO_AUTORIZADA', 'La página redirigió fuera del dominio esperado.')
        title = (await page.title()).lower()
        body = (await page.locator('body').inner_text(timeout=5000)).lower()
        markers = ('just a moment', 'checking your browser', 'verify you are human', 'verifica que eres humano', 'verifique que es humano', 'access denied', 'request blocked', 'attention required', 'complete the security check')
        if any(marker in title or marker in body[:12000] for marker in markers):
            raise self.blocked()
        captcha = page.locator('iframe[title*="challenge" i], iframe[title*="captcha" i], #challenge-form, .cf-turnstile, .g-recaptcha, .h-captcha')
        for i in range(min(await captcha.count(), 10)):
            if await captcha.nth(i).is_visible():
                raise self.blocked()

    async def first_visible(self, page, selectors):
        for selector in selectors:
            locator = page.locator(selector)
            for i in range(min(await locator.count(), 10)):
                if await locator.nth(i).is_visible():
                    return locator.nth(i), selector
        return None, None

    async def form(self, page):
        for _ in range(12):
            order, order_selector = await self.first_visible(page, ORDER_SELECTORS)
            code, code_selector = await self.first_visible(page, CODE_SELECTORS)
            button, button_selector = await self.first_visible(page, BUTTON_SELECTORS)
            if order is not None and code is not None and button is not None:
                return order, code, button, order_selector, code_selector, button_selector
            await asyncio.sleep(.5)
        await self.check_page(page)
        return order, code, button, order_selector, code_selector, button_selector

    async def debug(self):
        async with self.slot():
            self.check_cooldown()
            async with self.browser_page() as (browser, page):
                status = await self.navigate(page)
                _, _, _, order, code, button = await self.form(page)
                fields = await page.locator('input').evaluate_all("els => els.slice(0,30).map(e => ({type:e.type||'',name:e.name||'',id:e.id||'',placeholder:e.placeholder||''}))")
                return Diagnostico(navegador='Google Chrome', version=browser.version, titulo=await page.title(), url=safe_url(page.url), http_status=status, estado_carga='formulario_detectado' if all((order,code,button)) else 'formulario_no_detectado', selector_orden=order, selector_codigo=code, selector_boton=button, inputs_detectados=fields)

    async def track(self, data: RastreoEntrada):
        key = hashlib.sha256(f'{data.numero_orden}:{data.codigo}'.encode()).hexdigest()
        cached = self.cache.get(key)
        if cached is not None:
            return cached.model_copy(update={'desde_cache': True}, deep=True)
        async with self.slot():
            cached = self.cache.get(key)
            if cached is not None:
                return cached.model_copy(update={'desde_cache': True}, deep=True)
            self.check_cooldown()
            async with self.browser_page() as (_, page):
                await self.navigate(page)
                order, code, button, *_ = await self.form(page)
                if any(x is None for x in (order, code, button)):
                    raise TrackerError(502, 'FORMULARIO_NO_DETECTADO', 'El formulario cambió o no está disponible. Consulta /api/v1/debug-chrome.')
                initial_body = await page.locator('body').inner_text()
                await order.fill(data.numero_orden)
                await code.fill(data.codigo)
                responses = asyncio.Queue(maxsize=24)
                restriction = asyncio.Event()

                def on_response(response):
                    if not allowed_url(response.url) or response.request.resource_type not in {'xhr','fetch','document'}:
                        return
                    if response.status in (401,403,429):
                        restriction.set()
                    if response.request.resource_type in {'xhr','fetch'} and 200 <= response.status < 300 and 'json' in response.headers.get('content-type','').lower() and not responses.full():
                        responses.put_nowait(response)

                page.on('response', on_response)
                try:
                    await button.click(timeout=5000)
                    deadline = time.monotonic() + settings.result_timeout_seconds
                    while time.monotonic() < deadline:
                        if restriction.is_set():
                            raise self.blocked()
                        await self.check_page(page)
                        while not responses.empty():
                            response = responses.get_nowait()
                            try:
                                length = response.headers.get('content-length','')
                                if not length.isdigit() or int(length) > JSON_MAX_BYTES or response.headers.get('content-encoding','').lower() not in ('','identity'):
                                    continue
                                raw = await asyncio.wait_for(response.body(), timeout=2)
                                if len(raw) > JSON_MAX_BYTES:
                                    continue
                                result = parse_json(json.loads(raw), data.numero_orden)
                            except (ValueError, PlaywrightError, TimeoutError, UnicodeError):
                                continue
                            if result:
                                self.cache[key] = result
                                return result
                        body = await page.locator('body').inner_text()
                        if body != initial_body:
                            low = body.lower()
                            if any(x in low and x not in initial_body.lower() for x in ('orden no encontrada','no se encontró el envío','no se encontro el envio','código incorrecto','codigo incorrecto','no se encontraron resultados')):
                                raise TrackerError(404, 'ENVIO_NO_ENCONTRADO', 'Shalom no encontró el envío con estos datos.')
                            tables = await page.locator('table').evaluate_all("els => els.slice(0,8).map(t => Array.from(t.rows).slice(0,201).map(r => Array.from(r.cells).slice(0,16).map(c => c.innerText)))")
                            result = parse_html(body, tables, data.numero_orden)
                            if result:
                                self.cache[key] = result
                                return result
                        await asyncio.sleep(.5)
                    raise TrackerError(502, 'RESULTADO_NO_VERIFICADO', 'No se pudo identificar un resultado de rastreo con el formato esperado. No se inventaron datos.')
                finally:
                    page.remove_listener('response', on_response)
