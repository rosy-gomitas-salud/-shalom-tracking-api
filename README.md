# Shalom Tracking API (Free)

API REST gratuita (FastAPI + curl_cffi + Playwright) para rastrear envíos de Shalom Perú.
Sin CapSolver, 2Captcha, Anti-Captcha ni proxies de pago.

## Endpoints

| Método | Ruta | Uso |
|---|---|---|
| POST | `/api/v1/rastreo` | `{"numero_orden": "...", "codigo": "..."}` → estado, origen, destino, fecha y movimientos |
| GET | `/api/v1/debug-conexion` | Estado HTTP, cookies, retos detectados. Parámetros: `?probar_api=true`, `?navegador=true` |
| DELETE | `/api/v1/cache` | Vacía la caché de 10 min |
| GET | `/health` | Healthcheck de Render |
| GET | `/docs` | Documentación interactiva |

Si defines `API_KEY`, envía el encabezado `X-API-Key` en cada petición.

## Cómo funciona

1. **curl_cffi** (impersona Chrome): abre la página, toma cookies/CSRF y hace el POST a la búsqueda.
2. Si Shalom pide reCAPTCHA, JavaScript o responde cifrado (`{"encrypted": true}`), salta a **Playwright**:
   abre Chromium headless, llena el formulario como una persona, deja que la propia web genere el
   token y descifre la respuesta, y captura los datos ya descifrados. Cierra el navegador al terminar.
   Tras un bloqueo, el método HTTP se salta 10 min (`PAUSA_HTTP_SEGUNDOS`) para no perder tiempo.
3. Los resultados correctos se guardan 10 min en memoria (`TTLCache`).

**Límite real:** reCAPTCHA v3 da puntaje bajo a navegadores automatizados y a IPs de centros de datos
(Render). Si Shalom responde *"Verificación de seguridad fallida"*, la API devuelve **503** con el
detalle. Sin servicios de pago no existe forma garantizada de saltarlo; lo que más ayuda es iniciar
sesión en Shalom Pro (`SHALOM_EMAIL` / `SHALOM_PASSWORD`), que la API hace sola dentro del navegador.

## 1. Verificar la petición real en Chrome DevTools

1. En una PC abre la página de rastreo de Shalom, pulsa **F12** → pestaña **Network** → filtro **Fetch/XHR**.
2. Haz una búsqueda real con tu N° de orden y código.
3. Clic derecho sobre la petición de búsqueda (p. ej. `buscar`) → **Copy → Copy as cURL (bash)**.
4. Compara con la configuración y ajusta, si cambió, estas variables de entorno en Render:
   - URL de la petición → `SHALOM_API_BUSCAR_URL` y `SHALOM_API_BUSCAR_FRAGMENTO`
   - URL de la página → `SHALOM_TRACKING_URL` (y `SHALOM_LOGIN_URL`)
   - Si los campos del formulario tienen otros nombres → `SEL_NUMERO`, `SEL_CODIGO`, `SEL_BOTON_BUSCAR`
5. En la pestaña **Response** mira los nombres de campos (estado, origen, destino, historial…).
   El normalizador ya reconoce los nombres más comunes.

## 2. Probar en local (opcional)

```bash
pip install -r requirements.txt
playwright install --with-deps --only-shell chromium
uvicorn app.main:app --reload
# http://127.0.0.1:8000/docs
```

## 3. Desplegar gratis en Render

1. Sube esta carpeta a un repositorio de GitHub (puede ser privado).
2. En Render: **New → Blueprint** → elige el repositorio. Render lee `render.yaml` (`plan: free`, Docker).
3. Completa las variables marcadas `sync: false` (opcionales): `SHALOM_EMAIL`, `SHALOM_PASSWORD`, `API_KEY`.
4. Al terminar el deploy abre `https://TU-SERVICIO.onrender.com/docs`.
5. Primero prueba `GET /api/v1/debug-conexion?probar_api=true&navegador=true` y luego `POST /api/v1/rastreo`.

Notas del plan gratuito: el servicio se duerme tras ~15 min sin tráfico (la primera petición tarda
~1 min en despertar) y una consulta con navegador tarda 15–40 s.

## Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `MODO_CONEXION` | `auto` | `auto`, `http` (solo curl_cffi) o `navegador` (solo Playwright) |
| `SHALOM_TRACKING_URL` | `https://shalom.com.pe/rastrea` | Página del formulario |
| `SHALOM_API_BUSCAR_URL` | `https://shalom.com.pe/api/v1/web/rastrea/buscar` | Endpoint de búsqueda |
| `SHALOM_LOGIN_URL` | `https://shalom.com.pe/rastrea/login` | Login de Shalom Pro |
| `SHALOM_EMAIL` / `SHALOM_PASSWORD` | vacío | Tu cuenta Shalom Pro (opcional) |
| `CACHE_TTL_SEGUNDOS` | `600` | Duración de la caché |
| `BLOQUEAR_CSS` | `true` | Bloquear CSS en el navegador (pon `false` si el formulario no aparece) |
| `INCLUIR_DATOS_CRUDOS` | `false` | Devuelve la respuesta original para depurar |
| `API_KEY` | vacío | Clave propia para proteger la API |

## Llaves por aplicación (Shopify, otras webs)

Define en Render la variable `API_KEYS` (entradas separadas por `;`):

```
shopify:CLAVE_LARGA_1:rastreo:60;tienda2:CLAVE_LARGA_2:rastreo,registro:30
```

Formato `nombre:clave:permisos[:límite por minuto]`. Permisos: `rastreo`, `registro`, `admin`.
`API_KEY` sigue siendo la llave maestra (todos los permisos, sin límite). Genera claves en el panel
(Ajustes → «Generar clave nueva») o con `GET /api/v1/claves/nueva`. Cada llave se envía en el
encabezado `X-API-Key` o `Authorization: Bearer …`. Sin llaves configuradas, la API queda abierta.
Para integraciones simples: `GET /api/v1/rastreo?numero_orden=…&codigo=…`.
