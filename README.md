# Shalom Chrome API Free

Integración independiente, no oficial, para consultas autorizadas por el titular del envío. Google Chrome Stable, Playwright, FastAPI, caché de 10 minutos y un navegador simultáneo. No utiliza servicios de pago ni evade restricciones de acceso.

## Render
Rama chrome-api-free; runtime Docker; plan Free. Definir API_KEY mediante un secreto aleatorio de al menos 24 caracteres en Environment (nunca en el repositorio). Configurar /health como health check. Abrir /docs, Authorize y probar /api/v1/debug-chrome antes de /api/v1/rastreo.

## Endpoints
- GET /health: estado de API, no verifica Shalom.
- GET /api/v1/debug-chrome: diagnóstico autenticado de navegador y formulario.
- POST /api/v1/rastreo: JSON con numero_orden y codigo, autenticado mediante X-API-Key.

## Límites
Chrome utiliza sandbox por defecto y un solo proceso Uvicorn. No se ha validado que el pico de RAM sea inferior a 512 MB ni que Render permita el sandbox. La extracción de resultados requiere validación real con Shalom. Los bloqueos y desafíos de seguridad detienen la consulta; no se sortean. Si falta un dato se indica null, no se inventa. Render Free tiene límites de horas e inactividad. La caché se pierde al reiniciar. No publicar la clave en el frontend.

La instalación local requiere Docker Linux amd64: docker build -t shalom-chrome-api . ; docker run --rm -p 10000:10000 -e API_KEY shalom-chrome-api (definir la variable antes).
