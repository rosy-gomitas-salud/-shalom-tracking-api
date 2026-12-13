import os
import hashlib
import hmac
import threading
import secrets
import time
import uuid
import base64
from typing import Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

app = FastAPI(title="Shalom Tracking API", version="2.0")

API_KEYS = [k.strip() for k in os.getenv("API_KEYS", "").split(",") if k.strip()]
WORKER_KEY = os.getenv("WORKER_KEY", "").strip()

MAX_ENVIOS_POR_PEDIDO = 200
TIEMPO_EN_PROCESO = 120
VIDA_DE_TRABAJOS = 24 * 3600

ITEMS: Dict[str, dict] = {}
JOBS: Dict[str, dict] = {}
QUEUE_LOCK = threading.RLock()
LAST_WORKER_CONTACT = 0.0


def _igual(a: Optional[str], b: str) -> bool:
    return bool(a) and bool(b) and secrets.compare_digest(a.encode(), b.encode())


def _client_key_info(key: Optional[str]):
    if not key or not WORKER_KEY or len(key) > 512:
        return None
    try:
        prefix, business64, nonce, signature = key.split(".")
        if prefix != "shl_live" or len(nonce) != 24:
            return None
        business = base64.urlsafe_b64decode(business64 + "=" * (-len(business64) % 4)).decode().strip()
        if not business or len(business) > 120:
            return None
        payload = ".".join((prefix, business64, nonce))
        expected = hmac.new(WORKER_KEY.encode(), ("business-api-key:" + payload).encode(), hashlib.sha256).hexdigest()
        if not _igual(signature, expected):
            return None
        return {"business": business, "client_id": hashlib.sha256(key.encode()).hexdigest()}
    except (ValueError, UnicodeDecodeError, TypeError):
        return None


def _client_identity(key: Optional[str]):
    if not key:
        return None
    if any(_igual(key, allowed) for allowed in API_KEYS):
        return hashlib.sha256(key.encode()).hexdigest()
    info = _client_key_info(key)
    return info["client_id"] if info else None


class CreateBusinessKey(BaseModel):
    nombre_negocio: str = Field(..., min_length=2, max_length=120)


PANEL_TTL = 180 * 86400
PANEL_COOKIE = "__Host-shalom-panel"


def _panel_signature(payload: str, key: str) -> str:
    return hmac.new(key.encode(), ("panel-session:" + payload).encode(), hashlib.sha256).hexdigest()


def _panel_token(key: str) -> str:
    identity = _client_identity(key)
    if not identity or not WORKER_KEY:
        raise HTTPException(503, "Sesiones de cliente no configuradas")
    payload = "p2." + identity + "." + secrets.token_hex(16) + "." + str(int(time.time()) + PANEL_TTL)
    signature = hmac.new(WORKER_KEY.encode(), ("panel-session-v2:" + payload).encode(), hashlib.sha256).hexdigest()
    return payload + "." + signature


def _panel_client(token: Optional[str]) -> Optional[str]:
    if not token or len(token) > 512:
        return None
    try:
        prefix, identity, nonce, expires, signature = token.split(".")
        if prefix != "p2" or len(identity) != 64 or len(nonce) != 32 or int(expires) <= time.time():
            return None
        payload = ".".join((prefix, identity, nonce, expires))
        expected = hmac.new(WORKER_KEY.encode(), ("panel-session-v2:" + payload).encode(), hashlib.sha256).hexdigest()
        return identity if _igual(signature, expected) else None
    except (ValueError, TypeError):
        return None


def _valid_panel(token: Optional[str]) -> bool:
    return bool(_panel_client(token))


def auth_cliente(request: Request, x_api_key: Optional[str] = Header(None)):
    identity = _client_identity(x_api_key)
    if identity:
        return identity
    client = _panel_client(request.cookies.get(PANEL_COOKIE))
    if client:
        if request.method not in ("GET", "HEAD") and request.headers.get("origin") not in ("https://shalom-tracking-api-free.onrender.com", "https://shalom-tracking-api.onrender.com"):
            raise HTTPException(403, "Origen de solicitud no autorizado")
        return client
    raise HTTPException(status_code=401, detail="API key inválida")


@app.post("/clientes/llaves", include_in_schema=False)
def crear_llave_negocio(datos: CreateBusinessKey, x_worker_key: Optional[str] = Header(None)):
    if not _igual(x_worker_key, WORKER_KEY):
        raise HTTPException(401, "Solo el administrador puede crear llaves.")
    nombre = " ".join(datos.nombre_negocio.split())
    business64 = base64.urlsafe_b64encode(nombre.encode()).decode().rstrip("=")
    nonce = secrets.token_hex(12)
    payload = ".".join(("shl_live", business64, nonce))
    signature = hmac.new(WORKER_KEY.encode(), ("business-api-key:" + payload).encode(), hashlib.sha256).hexdigest()
    key = payload + "." + signature
    return {"ok": True, "nombre_negocio": nombre, "api_key": key, "portal": "/cliente", "documentacion": "/docs", "aviso": "Copia y entrega esta llave una sola vez."}


@app.post("/panel/sesion", include_in_schema=False)
def panel_login(response: Response, x_api_key: Optional[str] = Header(None)):
    if not _client_identity(x_api_key):
        raise HTTPException(401, "Clave de API incorrecta")
    response.set_cookie(PANEL_COOKIE, _panel_token(x_api_key), max_age=PANEL_TTL, secure=True, httponly=True, samesite="strict", path="/")
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "dias": 180}


@app.get("/panel/sesion", include_in_schema=False)
def panel_session(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"ok": _valid_panel(request.cookies.get(PANEL_COOKIE))}


@app.delete("/panel/sesion", include_in_schema=False)
def panel_logout(request: Request, response: Response):
    if request.headers.get("origin") != "https://shalom-tracking-api.onrender.com":
        raise HTTPException(403, "Origen de solicitud no autorizado")
    response.delete_cookie(PANEL_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True}


def auth_worker(x_worker_key: Optional[str] = Header(None)):
    if not (_igual(x_worker_key, WORKER_KEY) or _valid_device(x_worker_key)):
        raise HTTPException(status_code=401, detail="Worker key inválida")
    return hashlib.sha256(x_worker_key.encode()).hexdigest()


def _limpiar():
    limite = time.time() - VIDA_DE_TRABAJOS
    viejos = [j for j, v in JOBS.items() if v["creado"] < limite]
    for j in viejos:
        for i in JOBS[j]["items"]:
            ITEMS.pop(i, None)
        JOBS.pop(j, None)


class Envio(BaseModel):
    numero_orden: str = Field(..., min_length=1, max_length=20)
    codigo_orden: str = Field(..., min_length=1, max_length=20)


class Pedido(BaseModel):
    envios: List[Envio]


class Resultado(BaseModel):
    id: str
    ok: bool
    resultado: Optional[dict] = None
    error: Optional[str] = None


@app.get("/")
def raiz():
    return {"servicio": "Shalom Tracking API", "docs": "/docs", "panel": "/panel"}


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/rastrear")
def rastrear(p: Pedido, cliente: str = Depends(auth_cliente)):
    if not p.envios:
        raise HTTPException(400, "Lista vacía")
    if len(p.envios) > MAX_ENVIOS_POR_PEDIDO:
        raise HTTPException(400, f"Máximo {MAX_ENVIOS_POR_PEDIDO} envíos por pedido")
    envios = [(e.numero_orden.strip(), e.codigo_orden.strip()) for e in p.envios]
    if any(not n or not code for n, code in envios):
        raise HTTPException(400, "Número y código de orden obligatorios")
    with QUEUE_LOCK:
        _limpiar()
        job_id = uuid.uuid4().hex[:12]
        ids = []
        for n, code in envios:
            iid = uuid.uuid4().hex[:12]
            ITEMS[iid] = {
                "id": iid, "job_id": job_id, "numero_orden": n, "codigo_orden": code,
                "estado": "pendiente", "resultado": None, "error": None,
                "tomado": 0, "worker": None, "actualizado": time.time(),
            }
            ids.append(iid)
        JOBS[job_id] = {"creado": time.time(), "items": ids, "cliente": cliente}
    return {"job_id": job_id, "total": len(ids)}


@app.get("/resultados/{job_id}")
def resultados(job_id: str, cliente: str = Depends(auth_cliente)):
    with QUEUE_LOCK:
        _limpiar()
        job = JOBS.get(job_id)
        if not job or job["cliente"] != cliente:
            raise HTTPException(404, "Pedido no encontrado (puede haber expirado)")
        items = [ITEMS[i] for i in job["items"] if i in ITEMS]
        cuenta = {"pendiente": 0, "en_proceso": 0, "listo": 0, "error": 0}
        for it in items:
            cuenta[it["estado"]] += 1
        return {
            "job_id": job_id,
            "terminado": cuenta["pendiente"] + cuenta["en_proceso"] == 0,
            "resumen": cuenta,
            "envios": [
                {k: it[k] for k in ("numero_orden", "codigo_orden", "estado", "resultado", "error", "actualizado")}
                for it in items
            ],
        }



@app.get("/clientes/ordenes")
def cliente_ordenes(cliente: str = Depends(auth_cliente)):
    with QUEUE_LOCK:
        _limpiar()
        jobs = []
        for job_id, job in JOBS.items():
            if job.get("cliente") != cliente:
                continue
            items = [ITEMS[i] for i in job["items"] if i in ITEMS]
            counts = {"pendiente": 0, "en_proceso": 0, "listo": 0, "error": 0}
            for item in items:
                counts[item["estado"]] += 1
            jobs.append({"job_id": job_id, "creado": job["creado"], "total": len(items), "resumen": counts,
                         "terminado": counts["pendiente"] + counts["en_proceso"] == 0})
        jobs.sort(key=lambda x: x["creado"], reverse=True)
        return {"ordenes": jobs}


@app.get("/cliente", response_class=HTMLResponse, include_in_schema=False)
def portal_cliente():
    return HTMLResponse(r"""<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Portal de cliente</title><style>
body{font:15px system-ui;background:#f3f6fa;color:#17273c;margin:0;padding:24px}main{max-width:850px;margin:auto}.card{background:white;border:1px solid #dce4ed;border-radius:14px;padding:20px;margin:14px 0}input,button{font:inherit;padding:12px;border:1px solid #c9d4e1;border-radius:8px}input{width:100%;box-sizing:border-box;margin:8px 0}button{cursor:pointer;background:#142338;color:white}.muted{color:#64748b;font-size:13px}.stats{display:flex;gap:12px;flex-wrap:wrap}.stat{background:#f8fafc;padding:12px;border-radius:9px;min-width:100px}table{width:100%;border-collapse:collapse}td,th{text-align:left;padding:10px;border-bottom:1px solid #e2e8f0;font-size:13px}
</style></head><body><main><h1>Portal de seguimiento del negocio</h1><p class="muted">Inicia sesión con la llave API que te entregó el administrador. Consulta órdenes completadas y posibles errores.</p>
<section class="card" id="login"><label>Llave API del negocio</label><input id="key" type="password" autocomplete="off" placeholder="shl_live.…"><button id="enter">Iniciar sesión</button><p id="msg" class="muted"></p></section>
<section class="card" id="dashboard" hidden><button id="logout">Cerrar sesión</button><h2>Resumen de órdenes</h2><div class="stats" id="stats"></div><p id="status" class="muted"></p><table><thead><tr><th>Solicitud</th><th>Total</th><th>Completadas</th><th>Errores</th><th>Pendientes</th><th>Estado</th></tr></thead><tbody id="rows"></tbody></table><p class="muted">Documentación técnica: <a href="/docs">API Docs</a>.</p></section></main>
<script>
const $=id=>document.getElementById(id);let signed=false;
async function load(){const r=await fetch('/clientes/ordenes',{credentials:'same-origin',cache:'no-store'});if(!r.ok)throw Error('Sesión no válida.');const d=await r.json(),jobs=d.ordenes||[];const sum=jobs.reduce((a,j)=>{for(const k of ['listo','error','pendiente','en_proceso'])a[k]+=j.resumen[k]||0;return a},{listo:0,error:0,pendiente:0,en_proceso:0});$('stats').replaceChildren();for(const [label,k] of [['Completadas','listo'],['Posibles errores','error'],['Pendientes','pendiente'],['En proceso','en_proceso']]){const el=document.createElement('div');el.className='stat';el.textContent=label+': '+sum[k];$('stats').append(el)}$('rows').replaceChildren();for(const j of jobs){const tr=document.createElement('tr');for(const v of [j.job_id,j.total,j.resumen.listo,j.resumen.error,j.resumen.pendiente+j.resumen.en_proceso,j.terminado?'Finalizada':'En proceso']){const td=document.createElement('td');td.textContent=v;tr.append(td)}$('rows').append(tr)}$('status').textContent=jobs.length+' solicitudes registradas.';if(!jobs.length)$('status').textContent='Todavía no tienes solicitudes.'}
async function login(){const key=$('key').value.trim();if(!key)throw Error('Introduce tu llave API.');const r=await fetch('/panel/sesion',{method:'POST',headers:{'X-API-Key':key},credentials:'same-origin',cache:'no-store'});if(!r.ok)throw Error('Llave incorrecta.');$('key').value='';$('login').hidden=true;$('dashboard').hidden=false;signed=true;await load()}
$('enter').onclick=()=>login().catch(e=>$('msg').textContent=e.message);$('logout').onclick=async()=>{await fetch('/panel/sesion',{method:'DELETE',credentials:'same-origin'});signed=false;$('dashboard').hidden=true;$('login').hidden=false};setInterval(()=>{if(signed&&!document.hidden)load().catch(e=>$('status').textContent=e.message)},10000);
fetch('/panel/sesion',{credentials:'same-origin',cache:'no-store'}).then(r=>r.json()).then(d=>{if(d.ok){$('login').hidden=true;$('dashboard').hidden=false;signed=true;load().catch(e=>$('status').textContent=e.message)}}).catch(()=>{});
</script></body></html>""", headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff","Content-Security-Policy":"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"})


@app.get("/worker/pendientes")
def worker_pendientes(limite: int = Query(5, ge=1, le=20), worker: str = Depends(auth_worker)):
    global LAST_WORKER_CONTACT
    ahora = time.time()
    salida = []
    with QUEUE_LOCK:
        LAST_WORKER_CONTACT = ahora
        _limpiar()
        for it in ITEMS.values():
            if len(salida) >= limite:
                break
            trabado = it["estado"] == "en_proceso" and ahora - it["tomado"] > TIEMPO_EN_PROCESO
            if it["estado"] == "pendiente" or trabado:
                it.update(estado="en_proceso", tomado=ahora, worker=worker, actualizado=ahora)
                salida.append({k: it[k] for k in ("id", "numero_orden", "codigo_orden")})
    return {"envios": salida}


@app.post("/worker/resultado")
def worker_resultado(r: Resultado, worker: str = Depends(auth_worker)):
    global LAST_WORKER_CONTACT
    with QUEUE_LOCK:
        LAST_WORKER_CONTACT = time.time()
        it = ITEMS.get(r.id)
        if not it:
            raise HTTPException(404, "Envío no encontrado")
        if it["worker"] != worker:
            raise HTTPException(409, "Envío asignado a otro dispositivo")
        if it["estado"] in ("listo", "error"):
            return {"ok": True, "ya_registrado": True}
        if it["estado"] != "en_proceso":
            raise HTTPException(409, "Envío no asignado")
        if r.ok and not r.resultado:
            raise HTTPException(400, "Falta un resultado verificado")
        it.update(
            estado="listo" if r.ok else "error",
            resultado=r.resultado if r.ok else None,
            error=None if r.ok else (r.error or "Error desconocido"),
            actualizado=time.time(),
        )
    return {"ok": True}


@app.get("/estado/worker", dependencies=[Depends(auth_cliente)])
def estado_worker():
    with QUEUE_LOCK:
        segundos = max(0, int(time.time() - LAST_WORKER_CONTACT)) if LAST_WORKER_CONTACT else None
    return {"contacto_reciente": segundos is not None and segundos <= 30, "segundos_desde_contacto": segundos}


# Vinculacion de dispositivos: aprobacion con clave maestra y credencial propia.
PAIRINGS: Dict[str, dict] = {}
PAIR_LOCK = threading.Lock()
PAIR_TTL = 600
DEVICE_TTL = 180 * 86400


def _device_signature(payload: str) -> str:
    return hmac.new(WORKER_KEY.encode(), ("worker-device:" + payload).encode(), hashlib.sha256).hexdigest()


def _device_token() -> str:
    payload = "dev1." + secrets.token_hex(16) + "." + str(int(time.time()) + DEVICE_TTL)
    return payload + "." + _device_signature(payload)


def _valid_device(token: Optional[str]) -> bool:
    if not WORKER_KEY or not token or len(token) > 160:
        return False
    try:
        prefix, device, expires, signature = token.split(".")
        if prefix != "dev1" or len(device) != 32 or int(expires) <= time.time():
            return False
        return _igual(signature, _device_signature(".".join((prefix, device, expires))))
    except (ValueError, TypeError):
        return False


def _pair_cleanup():
    for code in list(PAIRINGS):
        if PAIRINGS[code]["expires"] <= time.time():
            del PAIRINGS[code]


def auth_pair_admin(x_worker_key: Optional[str] = Header(None)):
    if not _igual(x_worker_key, WORKER_KEY):
        raise HTTPException(401, "Clave maestra incorrecta")


class PairApprove(BaseModel):
    codigo: str = Field(..., min_length=12, max_length=12)


class PairClaim(PairApprove):
    secreto: str = Field(..., min_length=43, max_length=64)


@app.post("/vinculacion/iniciar")
def pair_start():
    if not WORKER_KEY:
        raise HTTPException(503, "Vinculacion no configurada")
    with PAIR_LOCK:
        _pair_cleanup()
        if len(PAIRINGS) >= 100:
            raise HTTPException(429, "Demasiadas vinculaciones pendientes")
        code = secrets.token_hex(6).upper()
        secret = secrets.token_urlsafe(32)
        PAIRINGS[code] = {"hash": hashlib.sha256(secret.encode()).hexdigest(), "expires": time.time() + PAIR_TTL, "approved": False}
        return {"codigo": code, "secreto": secret, "vence_en": PAIR_TTL}


@app.post("/vinculacion/aprobar", dependencies=[Depends(auth_pair_admin)])
def pair_approve(p: PairApprove):
    with PAIR_LOCK:
        _pair_cleanup()
        item = PAIRINGS.get(p.codigo.upper())
        if not item:
            raise HTTPException(404, "Codigo inexistente o vencido")
        item["approved"] = True
        return {"ok": True}


@app.post("/vinculacion/recoger")
def pair_claim(p: PairClaim):
    with PAIR_LOCK:
        _pair_cleanup()
        code = p.codigo.upper()
        item = PAIRINGS.get(code)
        if not item or not _igual(hashlib.sha256(p.secreto.encode()).hexdigest(), item["hash"]):
            raise HTTPException(404, "Vinculacion inexistente o vencida")
        if not item["approved"]:
            return {"estado": "pendiente"}
        token = _device_token()
        del PAIRINGS[code]
        return {"estado": "vinculado", "token": token, "vence_en": DEVICE_TTL}


@app.get("/worker/vinculacion", dependencies=[Depends(auth_worker)])
def worker_link_status():
    return {"ok": True}


from fastapi.responses import HTMLResponse


@app.get("/panel", response_class=HTMLResponse, include_in_schema=False)
def panel_rastreo():
    return HTMLResponse(r"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Centro de rastreo | Shalom</title>
<style>
:root{color-scheme:light;--navy:#142338;--red:#c62637;--ink:#17273c;--muted:#64748b;--line:#dce4ed;--bg:#f3f6fa;--green:#18734a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,sans-serif}header{background:var(--navy);color:white;border-bottom:4px solid var(--red)}.head{max-width:1120px;margin:auto;padding:22px 20px;display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}.brand{display:flex;align-items:center;gap:14px}.mark{width:44px;height:44px;border-radius:12px;background:var(--red);display:grid;place-items:center;font-size:22px;font-weight:800}h1{font-size:22px;margin:0;letter-spacing:-.5px}.sub{color:#cbd5e1;font-size:12px}.connection{font-size:13px;border:1px solid #506078;border-radius:99px;padding:8px 13px;display:flex;align-items:center;gap:8px}.dot{width:9px;height:9px;border-radius:50%;background:#eab308}.dot.online{background:#4ade80}.dot.offline{background:#f87171}main{max-width:1120px;margin:auto;padding:24px 20px 38px}.intro{margin:0 0 18px;color:var(--muted)}.layout{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.35fr);gap:18px;align-items:start}.card{background:white;border:1px solid var(--line);border-radius:16px;padding:20px;box-shadow:0 3px 12px #182c4510;margin-bottom:16px}h2{font-size:17px;margin:0 0 5px}p{margin:5px 0 14px}.muted,small{color:var(--muted);font-size:12px}label{display:block;font-size:13px;font-weight:650;margin:12px 0 5px}input,textarea{width:100%;font:inherit;color:var(--ink);border:1px solid #c9d4e1;border-radius:9px;padding:11px 12px;background:white;min-width:0}input:focus,textarea:focus,button:focus-visible{outline:3px solid #9abaf8;outline-offset:2px}textarea{resize:vertical}button{font:inherit;font-weight:650;min-height:44px;border:1px solid var(--line);border-radius:9px;padding:10px 14px;background:white;color:var(--ink);cursor:pointer}button.primary{background:var(--red);border-color:var(--red);color:white}button:disabled{opacity:.5;cursor:wait}.row{display:flex;gap:9px;align-items:end}.row>*{min-width:0}.grow{flex:1}.full{width:100%;margin-top:14px}.keyrow{display:flex;gap:8px}.keyrow input{flex:1}.keyrow button{font-size:13px}.notice{padding:10px 12px;border:1px solid var(--line);border-radius:9px;color:var(--muted);background:#f8fafc;font-size:13px;overflow-wrap:anywhere}.notice.error{color:#9f1239;background:#fff1f2;border-color:#fecdd3}.notice.good{color:#166534;background:#f0fdf4;border-color:#bbf7d0}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin:16px 0}.stat{background:#f8fafc;border:1px solid var(--line);border-radius:10px;padding:10px 8px}.stat strong{display:block;font-size:25px;line-height:1.15}.stat span{font-size:11px;color:var(--muted)}.stat.done strong{color:var(--green)}.stat.err strong{color:#b42335}.bar{height:7px;background:#e2e8f0;border-radius:99px;overflow:hidden;margin:8px 0 16px}.bar i{display:block;height:100%;width:0;background:var(--green);transition:width .2s}.tablewrap{overflow:auto}table{width:100%;border-collapse:collapse;text-align:left;font-size:13px}th,td{padding:10px 8px;border-bottom:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere}th{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.04em}td:first-child{font-weight:650}.pill{display:inline-block;padding:3px 8px;border-radius:6px;background:#edf2f7;font-size:11px;font-weight:650}.pill.listo{background:#dcfce7;color:#166534}.pill.error{background:#ffe4e6;color:#9f1239}.pill.en_proceso{background:#fef3c7;color:#92400e}.empty{text-align:center;color:var(--muted);padding:24px 8px}details{margin-top:17px;border-top:1px solid var(--line);padding-top:13px}summary{font-weight:650;cursor:pointer}footer{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;font-size:12px;color:var(--muted)}a{color:#244e83}@media(max-width:780px){.layout{grid-template-columns:1fr}.head{padding:16px}main{padding:16px 12px}.card{padding:16px}.stats{grid-template-columns:repeat(2,1fr)}h1{font-size:20px}}
</style>
</head>
<body>
<header><div class="head"><div class="brand"><div class="mark" aria-hidden="true">S</div><div><h1>Centro de rastreo y registro</h1><div class="sub">Shalom · Panel independiente de consultas</div></div></div><div class="connection"><span id="dot" class="dot"></span><span id="health">Comprobando servidor…</span></div></div></header>
<main>
<p class="intro">Envía consultas al dispositivo autorizado y revisa los resultados verificados desde Firefox.</p>
<div class="layout">
<section>
<div class="card">
<h2>Crear llave para un negocio</h2>
<p class="muted">Ingresa el nombre del negocio y la clave maestra para generar una llave privada.</p>
<form id="businessKeyForm"><label for="businessName">Nombre del negocio</label><input id="businessName" minlength="2" maxlength="120" required placeholder="Nombre comercial"><label for="masterKey">Clave maestra WORKER_KEY</label><input id="masterKey" type="password" required autocomplete="off"><button class="full" type="submit">Generar llave API</button></form>
<p id="businessKeyResult" class="notice">La llave aparecerá una sola vez. Entrégala junto con la documentación.</p><p><a href="/cliente">Portal del cliente</a> · <a href="/docs">Documentación API</a></p>
<h2>Acceso al sistema</h2>
<p class="muted">Introduce la clave de cliente una sola vez en tu dispositivo de confianza. La sesión dura hasta 180 días; la clave original no se guarda.</p>
<label for="key">Clave de API del cliente</label>
<div class="keyrow" id="loginRow"><input id="key" type="password" autocomplete="off" placeholder="Introduce tu clave"><button id="login" type="button">Ingresar</button></div><p class="notice" id="sessionNote" role="status">Comprobando sesión…</p><button id="clear" type="button" class="full" hidden>Cerrar sesión</button>
</div>
<div class="card">
<h2>Vincular dispositivo Firefox</h2>
<p class="muted">Genera un código desde el worker. Autoriza aquí únicamente tu propio dispositivo. La clave maestra no se envía a Firefox en el portal de Shalom.</p>
<form id="pairForm">
<label for="pairCode">Código temporal del dispositivo</label><input id="pairCode" maxlength="12" minlength="12" required autocomplete="off" placeholder="12 caracteres">
<label for="pairMaster">Clave maestra WORKER_KEY de Render</label><input id="pairMaster" type="password" required autocomplete="off" placeholder="Clave maestra">
<button id="pairApprove" type="submit" class="full">Autorizar dispositivo</button>
</form>
<p class="notice" id="pairMessage" role="status" aria-live="polite" style="margin-top:15px">El código vence después de 10 minutos.</p>
</div>
<div class="card" id="registroEnvios">
<h2>Registrar envíos</h2>
<p class="muted">Registro individual de un envío autorizado. El número oficial solo se muestra cuando el dispositivo confirma el registro.</p>
<form id="regOriginForm">
<label for="regOrigin">Agencia de origen del día</label>
<div class="row"><input class="grow" id="regOrigin" minlength="2" maxlength="120" required autocomplete="off" placeholder="Busca y selecciona una agencia" aria-controls="regOriginChoices"><button type="submit" id="regSaveOrigin">Guardar</button></div><div id="regOriginChoices" aria-live="polite"></div>
</form>
<p class="notice" id="regOriginNote" role="status">Selecciona la agencia de origen.</p>
<form id="regForm" autocomplete="off">
<label for="regDestino">Agencia de destino</label><input id="regDestino" minlength="2" maxlength="160" required autocomplete="off" placeholder="Busca y selecciona una agencia" aria-controls="regDestinoChoices"><div id="regDestinoChoices" aria-live="polite"></div>
<label for="regDni">DNI del destinatario</label><input id="regDni" inputmode="numeric" pattern="[0-9]{8}" maxlength="8" required placeholder="8 dígitos">
<label for="regNombres">Nombres</label><input id="regNombres" maxlength="80" required>
<label for="regApellidos">Apellidos</label><input id="regApellidos" maxlength="80" required>
<label for="regCelular">Celular</label><input id="regCelular" inputmode="tel" pattern="[0-9]{9}" maxlength="9" required placeholder="9 dígitos">
<label for="regContenido">Contenido del envío</label><select id="regContenido" required style="width:100%;font:inherit;color:var(--ink);border:1px solid #c9d4e1;border-radius:9px;padding:11px 12px;background:white"><option value="">Selecciona un contenido</option></select>
<label for="regPaquete">Tipo de paquete</label><input id="regPaquete" value="XXS" maxlength="20" required>
<label for="regClave">Clave de recojo</label><input id="regClave" type="password" inputmode="numeric" pattern="[0-9]{4}" maxlength="4" required>
<label for="regReferencia">Referencia del pedido (opcional)</label><input id="regReferencia" maxlength="60">
<button class="primary full" type="submit" id="regSend">Enviar solicitud de registro</button>
</form>
<p class="notice" id="regMessage" role="status" aria-live="polite">No se ha enviado una solicitud.</p>
<label for="regJob">Identificador de registro</label><div class="row"><input id="regJob" class="grow" maxlength="64" placeholder="Identificador de solicitud"><button type="button" id="regRefresh">Actualizar</button></div>
<p class="notice" id="regResult" role="status" aria-live="polite">Sin resultados.</p>
</div>
<div class="card">
<h2>Nueva consulta</h2>
<p class="muted">Solo envíos que estés autorizado a consultar. El dispositivo verifica cada resultado en el portal.</p>
<form id="single">
<label for="order">Número de orden</label><input id="order" maxlength="20" required autocomplete="off" placeholder="Número de orden">
<label for="code">Código de orden</label><input id="code" maxlength="20" required autocomplete="off" placeholder="Código de orden">
<button id="send" class="primary full" type="submit">Enviar consulta</button>
</form>
<p class="notice" id="message" role="status" aria-live="polite" style="margin-top:15px">Introduce tu clave y registra una consulta.</p>
</div>
<div class="card">
<h2>Consultas masivas</h2>
<p class="muted">Pega una lista de envíos autorizados, con una orden y su código por línea. Se registrarán en una sola solicitud y podrás revisar su progreso.</p>
<form id="batch">
<label for="lines">Lista de órdenes y códigos</label>
<textarea id="lines" rows="8" required autocomplete="off" spellcheck="false" placeholder="123456789-ABCD&#10;987654321-EFGH"></textarea>
<p id="batchCount" class="muted" role="status" aria-live="polite">0 de 200 órdenes</p>
<small>Formatos admitidos: ORDEN-CÓDIGO, ORDEN CÓDIGO, ORDEN,CÓDIGO o separados por tabulación.</small>
<div class="row" style="margin-top:14px"><button id="batchClear" type="button">Limpiar</button><button id="sendBatch" class="primary grow" type="submit">Consultar lista</button></div>
</form>
<p class="notice" id="batchMessage" role="status" aria-live="polite" style="margin-top:15px">Los resultados se mostrarán en Seguimiento de solicitudes.</p>
</div>
</section>
<section class="card">
<h2>Seguimiento de solicitudes</h2><p class="notice" id="workerStatus" role="status">Inicia sesión para consultar la actividad de Firefox.</p>
<p class="muted">Consulta el progreso de un trabajo. La disponibilidad del servidor no confirma que Firefox esté atendiendo pedidos.</p>
<label for="job">Identificador de solicitud</label><div class="row"><input class="grow" id="job" maxlength="64" placeholder="Identificador de solicitud"><button id="refresh" type="button">Actualizar</button></div><label style="display:flex;align-items:center;gap:8px;font-weight:500"><input type="checkbox" id="autoRefresh" checked style="width:auto;accent-color:#18734a"> Actualización automática cada 10 segundos</label>
<div class="stats"><div class="stat"><strong id="pending">0</strong><span>Pendientes</span></div><div class="stat"><strong id="processing">0</strong><span>En proceso</span></div><div class="stat done"><strong id="done">0</strong><span>Respondidos</span></div><div class="stat err"><strong id="errors">0</strong><span>Con error</span></div></div>
<div class="bar" role="progressbar" id="progress" aria-label="Progreso de solicitudes" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><i id="fill"></i></div>
<p id="resultNote" class="notice" role="status" aria-live="polite">Aún no se ha seleccionado una solicitud.</p>
<div class="tablewrap"><table><thead><tr><th>Orden</th><th>Consulta</th><th>Estado del envío / detalle</th></tr></thead><tbody id="results"><tr><td colspan="3" class="empty">Sin resultados para mostrar.</td></tr></tbody></table></div>
<button id="copyjob" class="full" type="button">Copiar identificador</button>
</section>
</div>
<footer><span>Panel independiente · Consultas verificadas manualmente · Datos temporales</span><a href="/docs">Documentación de la API</a></footer>
</main>
<script>
"use strict";
const $=id=>document.getElementById(id);
const labels={pendiente:"Pendiente",en_proceso:"En proceso",listo:"Respondido",error:"Error"};
function notice(id,message,kind){const el=$(id);el.textContent=message;el.className="notice"+(kind?" "+kind:"");}
let panelSignedIn=false, signingIn=null;
function showSession(ok){panelSignedIn=ok;$("loginRow").hidden=ok;$("loginRow").style.display=ok?"none":"flex";$("clear").hidden=!ok;notice("sessionNote",ok?"Sesión iniciada. No necesitas volver a escribir la clave durante su vigencia.":"Introduce tu clave para iniciar sesión por 180 días.",ok?"good":"");}
async function checkSession(){try{const r=await fetch("/panel/sesion",{cache:"no-store",credentials:"same-origin"});const d=await r.json();showSession(r.ok&&d.ok===true)}catch{showSession(false);notice("sessionNote","No se pudo comprobar la sesión.","error")}}
async function login(){if(panelSignedIn)return;if(signingIn)return signingIn;const key=$("key").value.trim();if(!key)throw Error("Introduce tu clave de API del cliente.");$("login").disabled=true;signingIn=(async()=>{try{const r=await fetch("/panel/sesion",{method:"POST",headers:{"X-API-Key":key},credentials:"same-origin",cache:"no-store"});if(!r.ok)throw Error("Clave de API incorrecta.");$("key").value="";await checkSession();if(!panelSignedIn)throw Error("El navegador no guardó la sesión.")}finally{$("login").disabled=false;signingIn=null}})();return signingIn}
$("login").addEventListener("click",()=>login().catch(e=>notice("sessionNote",e.message,"error")));
async function api(path,body){await login();const opts={headers:{},cache:"no-store",credentials:"same-origin"};if(body){opts.method="POST";opts.headers["Content-Type"]="application/json";opts.body=JSON.stringify(body)}const r=await fetch(path,opts);let d;try{d=await r.json()}catch{throw new Error("Respuesta no disponible (HTTP "+r.status+").")}if(!r.ok){if(r.status===401){showSession(false);throw new Error("Sesión vencida o no válida. Vuelve a ingresar.");}throw new Error(typeof d.detail==="string"?d.detail:"Error de solicitud (HTTP "+r.status+").")}return d}
async function health(){try{const r=await fetch("/health",{cache:"no-store"});if(!r.ok||!(await r.json()).ok)throw Error();$("health").textContent="Servidor en línea";$("dot").className="dot online"}catch{$("health").textContent="Servidor no disponible";$("dot").className="dot offline"}}
function resetResults(){["pending","processing","done","errors"].forEach(id=>$(id).textContent="0");$("fill").style.width="0%";$("progress").setAttribute("aria-valuenow","0");$("results").replaceChildren();const tr=document.createElement("tr"),td=document.createElement("td");td.colSpan=3;td.className="empty";td.textContent="Sin resultados para mostrar.";tr.append(td);$("results").append(tr)}
let busy=false;
async function submit(envios,messageId="message"){if(busy)return;busy=true;$("send").disabled=$("sendBatch").disabled=true;try{if(!envios.length||envios.length>200||envios.some(e=>!e.numero_orden||!e.codigo_orden||e.numero_orden.length>20||e.codigo_orden.length>20))throw Error("Revisa los datos: entre 1 y 200 pares válidos, máximo 20 caracteres por campo.");notice(messageId,"Registrando consulta…");const d=await api("/rastrear",{envios});$("job").value=d.job_id;notice(messageId,"Consulta registrada: "+d.total+" envío(s). Pendientes de verificación en Firefox.","good");await refresh()}catch(e){notice(messageId,e.message,"error")}finally{busy=false;$("send").disabled=$("sendBatch").disabled=false}}
let refreshing=false, finishedJob="", lastJob="";
async function refresh(){if(refreshing)return;const job=$("job").value.trim();if(job!==lastJob){resetResults();lastJob=job;finishedJob="";}if(!job){notice("resultNote","Introduce el identificador de solicitud.","error");return}refreshing=true;$("refresh").disabled=true;try{notice("resultNote","Consultando progreso…");const d=await api("/resultados/"+encodeURIComponent(job));if($("job").value.trim()!==job)return;finishedJob=d.terminado?job:"";const s=d.resumen||{};const p=Number(s.pendiente)||0,q=Number(s.en_proceso)||0,l=Number(s.listo)||0,e=Number(s.error)||0;const total=p+q+l+e;const pct=total?Math.round((l+e)*100/total):0;$("pending").textContent=p;$("processing").textContent=q;$("done").textContent=l;$("errors").textContent=e;$("fill").style.width=pct+"%";$("progress").setAttribute("aria-valuenow",String(pct));notice("resultNote",d.terminado?"Solicitud finalizada. Revisa los resultados y posibles errores.":"Solicitud en cola. Verifica los envíos en Firefox y pulsa Actualizar.",d.terminado?"good":"");if(Array.isArray(d.envios)&&d.envios.length){$("results").replaceChildren();for(const item of d.envios){const tr=document.createElement("tr");const a=document.createElement("td"),b=document.createElement("td"),c=document.createElement("td"),tag=document.createElement("span");a.textContent=item.numero_orden||"—";tag.className="pill "+(Object.hasOwn(labels,item.estado)?item.estado:"");tag.textContent=labels[item.estado]||"Desconocido";b.append(tag);const result=item.resultado||{};const detail=[result.estado,result.origen&&"Origen: "+result.origen,result.destino&&"Destino: "+result.destino].filter(Boolean).join(" · ");c.textContent=item.error||detail||"Sin estado verificado";tr.append(a,b,c);$("results").append(tr)}}}catch(e){notice("resultNote",e.message,"error")}finally{refreshing=false;$("refresh").disabled=false}}
$("single").addEventListener("submit",e=>{e.preventDefault();submit([{numero_orden:$("order").value.trim(),codigo_orden:$("code").value.trim()}])});
function batchLines(){return $("lines").value.split(/\r?\n/).map((value,i)=>({value:value.trim(),line:i+1})).filter(x=>x.value)}
function parseBatch(){const lines=batchLines();if(!lines.length||lines.length>200)throw Error("Introduce entre 1 y 200 órdenes.");const seen=new Set();return lines.map(({value,line})=>{const m=value.match(/^([0-9]{1,20})(?:\s*[-,;]\s*|\s+)([A-Za-z0-9]{1,20})$/);if(!m)throw Error("Formato incorrecto en la línea "+line+". Usa ORDEN-CÓDIGO.");const n=m[1],code=m[2].toUpperCase(),key=n+"-"+code;if(seen.has(key))throw Error("Orden y código duplicados en la línea "+line+".");seen.add(key);return {numero_orden:n,codigo_orden:code}})}
function updateBatchCount(){const n=batchLines().length;$("batchCount").textContent=n+" de 200 órdenes"+(n>200?" · supera el límite":"");}
$("lines").addEventListener("input",updateBatchCount);
$("batchClear").addEventListener("click",()=>{$("lines").value="";updateBatchCount();notice("batchMessage","Lista vacía.");$("lines").focus()});
$("batch").addEventListener("submit",e=>{e.preventDefault();try{submit(parseBatch(),"batchMessage")}catch(err){notice("batchMessage",err.message,"error")}});
$("refresh").addEventListener("click",refresh);
setInterval(()=>{const job=$("job").value.trim();if($("autoRefresh").checked&&panelSignedIn&&job&&job!==finishedJob&&!document.hidden&&!refreshing)refresh()},10000);
$("clear").addEventListener("click",async()=>{try{const r=await fetch("/panel/sesion",{method:"DELETE",credentials:"same-origin",cache:"no-store"});if(!r.ok)throw Error("No se pudo cerrar la sesión.");showSession(false);finishedJob="";lastJob="";$("key").value="";$("order").value="";$("code").value="";$("lines").value="";updateBatchCount();notice("batchMessage","Sesión cerrada.");$("job").value="";resetResults();notice("message","Sesión cerrada.");notice("resultNote","Aún no se ha seleccionado una solicitud.");$("key").focus()}catch(e){notice("sessionNote",e.message,"error")}});
$("copyjob").addEventListener("click",async()=>{const job=$("job").value.trim();if(!job)return;try{await navigator.clipboard.writeText(job);notice("resultNote","Identificador copiado.","good")}catch{$("job").select();notice("resultNote","Selecciona y copia el identificador manualmente.")}});

$("pairForm").addEventListener("submit",async e=>{
 e.preventDefault();const codigo=$("pairCode").value.trim().toUpperCase(),master=$("pairMaster").value.trim();
 if(!/^[A-F0-9]{12}$/.test(codigo)||!master){notice("pairMessage","Revisa el código y la clave maestra.","error");return}
 $("pairApprove").disabled=true;try{
 const r=await fetch("/vinculacion/aprobar",{method:"POST",headers:{"Content-Type":"application/json","X-Worker-Key":master},body:JSON.stringify({codigo}),cache:"no-store"});
 const d=await r.json();if(!r.ok||!d.ok)throw Error(typeof d.detail==="string"?d.detail:"No se pudo autorizar");
 notice("pairMessage","Dispositivo autorizado. Regresa a Firefox para completar la vinculación.","good");$("pairCode").value="";
 }catch(e){notice("pairMessage",e.message,"error")}finally{$("pairMaster").value="";$("pairApprove").disabled=false}
});


async function workerStatus(){
 if(!panelSignedIn){notice("workerStatus","Inicia sesión para consultar la actividad de Firefox.");return}
 try{const d=await api("/estado/worker");const s=d.segundos_desde_contacto;notice("workerStatus",d.contacto_reciente?"Firefox: actividad reciente ("+s+" s).":s===null?"Sin actividad del worker desde el último reinicio.":"Último contacto del worker hace "+s+" s.",d.contacto_reciente?"good":"")}
 catch(e){notice("workerStatus","No se pudo consultar la actividad del worker.","error")}
}
setInterval(()=>{if(!document.hidden)workerStatus()},10000);

$("businessKeyForm").addEventListener("submit",async e=>{
 e.preventDefault();const name=$("businessName").value.trim(),master=$("masterKey").value.trim(),out=$("businessKeyResult");
 try{const r=await fetch("/clientes/llaves",{method:"POST",headers:{"Content-Type":"application/json","X-Worker-Key":master},body:JSON.stringify({nombre_negocio:name}),cache:"no-store"});const d=await r.json();if(!r.ok)throw Error(typeof d.detail==="string"?d.detail:"No se pudo generar la llave.");out.replaceChildren();const title=document.createElement("b");title.textContent="Negocio: "+d.nombre_negocio;const key=document.createElement("input");key.value=d.api_key;key.readOnly=true;key.style.width="100%";const copy=document.createElement("button");copy.type="button";copy.textContent="Copiar llave";copy.onclick=()=>navigator.clipboard.writeText(d.api_key);const link=document.createElement("a");link.href=d.portal;link.textContent="Portal del cliente";out.append(title,key,copy,document.createElement("br"),link);$("businessName").value="";}catch(err){out.textContent=err.message;out.className="notice error"}finally{$("masterKey").value=""}
});
health();

let regBusy=false,regReading=false,regFinished="",regSessionEpoch=0;
const regVal=id=>$(id).value.trim();
const regSelected={regOrigin:"",regDestino:""};
const regSearch={regOrigin:0,regDestino:0};
const regTimers={};
let regOriginVersion=0,regOriginSaving=false,regContentsVersion=0;
function regChoice(id,nombre){
 regSelected[id]=nombre;$(id).value=nombre;$(id).setCustomValidity(nombre?"":"Selecciona una agencia de la lista.");
}
function regClearChoices(id){
 clearTimeout(regTimers[id]);regSearch[id]++;$(id+"Choices").replaceChildren();
}
function regRequireChoice(id){
 if(!regSelected[id]||$(id).value!==regSelected[id])throw Error("Selecciona una agencia de la lista.");
 return regSelected[id];
}
function regSearchAgencies(id){
 regClearChoices(id);const token=regSearch[id],epoch=regSessionEpoch;
 const input=$(id),list=$(id+"Choices"),q=input.value;
 regTimers[id]=setTimeout(async()=>{
  if(!panelSignedIn||epoch!==regSessionEpoch||token!==regSearch[id])return;
  try{
   const d=await api("/agencias?buscar="+encodeURIComponent(q)+"&limite=20");
   if(epoch!==regSessionEpoch||token!==regSearch[id]||!panelSignedIn||input.value!==q)return;
   list.replaceChildren();
   if(!Array.isArray(d.agencias)||!d.agencias.length){list.textContent="No se encontraron agencias.";return}
   for(const item of d.agencias){
    if(typeof item.nombre!=="string")continue;
    const b=document.createElement("button");b.type="button";b.textContent=item.nombre;
    b.style.cssText="display:block;width:100%;text-align:left;margin-top:4px";
    b.addEventListener("click",()=>{
     if(token!==regSearch[id]||epoch!==regSessionEpoch||!panelSignedIn)return;
     regClearChoices(id);regChoice(id,item.nombre);
     if(id==="regOrigin"){$("regOriginForm").requestSubmit()}
     else input.focus();
    });list.append(b);
   }
  }catch(e){if(epoch===regSessionEpoch&&token===regSearch[id])list.textContent=e.message}
 },180);
}
for(const id of ["regOrigin","regDestino"]){
 const input=$(id);
 input.addEventListener("input",()=>{
  if(id==="regOrigin")regOriginVersion++;
  regSelected[id]="";input.setCustomValidity("Selecciona una agencia de la lista.");
  regSearchAgencies(id);
 });
 input.addEventListener("focus",()=>{if(!regSelected[id])regSearchAgencies(id)});
 input.addEventListener("keydown",e=>{if(e.key==="Escape")regClearChoices(id)});
}
async function regLoadContents(){
 if(!panelSignedIn)return;
 const epoch=regSessionEpoch,version=++regContentsVersion,select=$("regContenido");
 try{
  const d=await api("/contenidos");
  if(epoch!==regSessionEpoch||version!==regContentsVersion||!panelSignedIn)return;
  const previous=select.value;
  select.replaceChildren(new Option("Selecciona un contenido",""));
  for(const nombre of d.contenidos||[])if(typeof nombre==="string")select.add(new Option(nombre,nombre));
  if(Array.from(select.options).some(o=>o.value===previous))select.value=previous;
 }catch(e){if(epoch===regSessionEpoch&&version===regContentsVersion)notice("regMessage",e.message,"error")}
}
function regRequireContent(){
 const select=$("regContenido");
 if(!select.value||!Array.from(select.options).some(o=>o.value===select.value))throw Error("Selecciona un contenido de la lista.");
 return select.value;
}
async function regLoadOrigin(){
 if(!panelSignedIn)return;
 const epoch=regSessionEpoch,version=regOriginVersion;
 try{const d=await api("/origen");if(epoch!==regSessionEpoch||version!==regOriginVersion||!panelSignedIn)return;regClearChoices("regOrigin");regChoice("regOrigin",d.origen||"");notice("regOriginNote",d.origen?"Origen de hoy: "+d.origen:"Selecciona la agencia de origen de hoy.",d.origen?"good":"")}catch(e){if(epoch===regSessionEpoch)notice("regOriginNote",e.message,"error")}
}
$("regOriginForm").addEventListener("submit",async e=>{
 e.preventDefault();if(regOriginSaving)return;const epoch=regSessionEpoch;regOriginSaving=true;regOriginVersion++;$("regSaveOrigin").disabled=$("regOrigin").disabled=true;regClearChoices("regOrigin");
 try{const d=await api("/origen",{origen:regRequireChoice("regOrigin")});if(epoch===regSessionEpoch&&panelSignedIn){regChoice("regOrigin",d.origen);notice("regOriginNote","Origen guardado: "+d.origen,"good")}}
 catch(e){if(epoch===regSessionEpoch)notice("regOriginNote",e.message,"error")}finally{regOriginSaving=false;$("regSaveOrigin").disabled=$("regOrigin").disabled=false}
});
async function regRefresh(){
 if(regReading||!panelSignedIn)return;
 const job=regVal("regJob"),epoch=regSessionEpoch;if(!job)return;
 regReading=true;$("regRefresh").disabled=true;
 try{const d=await api("/registros/"+encodeURIComponent(job));if(epoch!==regSessionEpoch||!panelSignedIn||regVal("regJob")!==job)return;
 const items=Array.isArray(d.registros)?d.registros:[];const estados={pendiente:"Pendiente",en_proceso:"En proceso",registrado:"Registrado",error:"Error"};
 const msg=items.map(x=>(estados[x.estado]||"Desconocido")+(x.estado==="registrado"&&x.n_registro?" · N.° "+x.n_registro:"")+(x.estado==="error"?" · "+(x.error||"Error desconocido"):"")).join(" / ");
 regFinished=d.completo?job:"";notice("regResult",msg||"Sin resultados.",items.some(x=>x.estado==="error")?"error":d.completo&&items.length?"good":"");
 }catch(e){if(epoch===regSessionEpoch)notice("regResult",e.message,"error")}finally{regReading=false;$("regRefresh").disabled=false}
}
$("regForm").addEventListener("submit",async e=>{
 e.preventDefault();if(regBusy)return;regBusy=true;const epoch=regSessionEpoch;$("regSend").disabled=true;
 try{const destino=regRequireChoice("regDestino"),contenido=regRequireContent(),origen=regRequireChoice("regOrigin");if(regOriginSaving)throw Error("La agencia de origen se está guardando.");await login();const origin=await api("/origen");if(!origin.origen||origin.origen!==origen)throw Error("Guarda primero la agencia de origen del día.");if(epoch!==regSessionEpoch||!panelSignedIn)return;
 const registro={destino,dni:regVal("regDni"),nombres:regVal("regNombres"),apellidos:regVal("regApellidos"),celular:regVal("regCelular"),contenido,clave:regVal("regClave"),paquete:regVal("regPaquete"),referencia:regVal("regReferencia")||null};
 const d=await api("/registrar",{registros:[registro]});if(epoch!==regSessionEpoch||!panelSignedIn)return;$("regJob").value=d.job_id;regFinished="";$("regForm").reset();regClearChoices("regDestino");regChoice("regDestino","");notice("regMessage","Solicitud recibida. Pendiente de confirmación del dispositivo.","good");await regRefresh();
 }catch(e){if(epoch===regSessionEpoch)notice("regMessage",e.message,"error")}finally{regBusy=false;$("regSend").disabled=false}
});
$("regRefresh").addEventListener("click",regRefresh);
$("regJob").addEventListener("input",()=>{regFinished="";notice("regResult","Pulsa Actualizar para consultar.")});
$("login").addEventListener("click",()=>login().then(()=>{regLoadOrigin();regLoadContents()}).catch(()=>{}));
$("clear").addEventListener("click",()=>{regSessionEpoch++;regOriginVersion++;regContentsVersion++;$("regForm").reset();$("regOriginForm").reset();for(const id of ["regOrigin","regDestino"]){regClearChoices(id);regChoice(id,"")}$("regContenido").replaceChildren(new Option("Selecciona un contenido",""));$("regJob").value="";regFinished="";notice("regOriginNote","Selecciona la agencia de origen.");notice("regMessage","Sesión cerrada.");notice("regResult","Sin resultados.")});
setInterval(()=>{if(panelSignedIn&&!document.hidden&&regVal("regJob")!==regFinished)regRefresh()},10000);

checkSession().then(()=>{workerStatus();regLoadOrigin();regLoadContents()});
</script>
</body></html>""", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"})
from registro import montar
montar(app, auth_cliente, auth_worker)
