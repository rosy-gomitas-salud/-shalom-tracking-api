import secrets
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from app.config import settings
from app.schemas import Diagnostico, RastreoEntrada, RastreoSalida
from app.services.chrome_tracker import ChromeTracker, TrackerError

app = FastAPI(title='Shalom Chrome API Free', version='1.0.0', description='Integración independiente de rastreo mediante Google Chrome. No es una API oficial de Shalom.')
tracker = ChromeTracker()
key_header = APIKeyHeader(name='X-API-Key', auto_error=False)
origins = [s.strip() for s in settings.cors_origins.split(',') if s.strip() and s.strip() != '*']
if origins:
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False, allow_methods=['GET','POST'], allow_headers=['X-API-Key','Content-Type'])

async def authorize(key: str | None = Depends(key_header)):
    if not key or not secrets.compare_digest(key.encode(), settings.api_key.get_secret_value().encode()):
        raise HTTPException(status_code=401, detail={'codigo':'NO_AUTORIZADO','mensaje':'X-API-Key inválida o ausente.'})

@app.middleware('http')
async def privacy_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response

@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={'error':{'codigo':'ENTRADA_INVALIDA','mensaje':'Verifica el número de orden y el código.','campos':[{'campo':'.'.join(map(str,e['loc'])),'tipo':e['type']} for e in exc.errors()]}})

@app.exception_handler(TrackerError)
async def tracking_error(request: Request, exc: TrackerError):
    headers = {'Retry-After':str(exc.retry_after)} if exc.retry_after else None
    return JSONResponse(status_code=exc.status, content={'error':{'codigo':exc.code,'mensaje':exc.message}}, headers=headers)

@app.get('/')
async def root():
    return {'servicio':'Shalom Chrome API Free','documentacion':'/docs','salud':'/health','integracion':'independiente'}

@app.get('/health')
async def health():
    return {'status':'ok','motor':'Google Chrome','navegador_ocupado':tracker.lock.locked()}

@app.post('/api/v1/rastreo', response_model=RastreoSalida, dependencies=[Depends(authorize)])
async def rastreo(data: RastreoEntrada):
    return await tracker.track(data)

@app.get('/api/v1/debug-chrome', response_model=Diagnostico, dependencies=[Depends(authorize)])
async def debug_chrome():
    return await tracker.debug()


# Optional deployment smoke test. Does not submit an order or bypass restrictions.
import asyncio
import logging
import os

_smoke_task = None
_smoke_log = logging.getLogger("uvicorn.error")

async def _deployment_smoke_test():
    await asyncio.sleep(2)
    try:
        async with tracker.slot():
            async with tracker.browser_page() as (browser, page):
                await page.goto("about:blank")
                _smoke_log.info("SMOKE_CHROME_OK version=%s", browser.version)
    except TrackerError as exc:
        _smoke_log.warning("SMOKE_CHROME_FAILED code=%s", exc.code)
        return
    except Exception as exc:
        _smoke_log.warning("SMOKE_CHROME_FAILED type=%s", type(exc).__name__)
        return
    await asyncio.sleep(settings.request_interval_seconds + 1)
    try:
        result = await tracker.debug()
        _smoke_log.info("SMOKE_SHALOM_RESULT http=%s carga=%s", result.http_status, result.estado_carga)
    except TrackerError as exc:
        _smoke_log.warning("SMOKE_SHALOM_FAILED code=%s status=%s", exc.code, exc.status)
    except Exception as exc:
        _smoke_log.warning("SMOKE_SHALOM_FAILED type=%s", type(exc).__name__)

@app.on_event("startup")
async def _start_smoke_test():
    global _smoke_task
    if os.getenv("STARTUP_SMOKE_TEST", "false").lower() == "true":
        _smoke_task = asyncio.create_task(_deployment_smoke_test())

@app.on_event("shutdown")
async def _stop_smoke_test():
    if _smoke_task and not _smoke_task.done():
        _smoke_task.cancel()
        await asyncio.gather(_smoke_task, return_exceptions=True)
