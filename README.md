# Shalom Tracking API v1.0 — integración autorizada

Proyecto basado en los seis archivos proporcionados. Conserva FastAPI, GET /api/v1/rastreo, /health, API Key y caché de 900 segundos (1000 elementos). Añade POST /api/v1/rastreo para evitar los códigos en URL y /ready para indicar configuración. La caché se pierde al reiniciar.

**No es una integración oficial verificada con Shalom.** Se ha reemplazado el solucionador externo de CAPTCHA, la rotación de proxies y la suplantación de navegador por un cliente HTTPS que detiene las consultas ante bloqueos. No se afirma que exista un endpoint público autorizado. El archivo captcha.py conserva la clase de error, no un solucionador.

## Inicio local

1. Python 3.11; `pip install -r requirements.txt`.
2. Copiar `.env.example` a `.env` y establecer una clave privada larga y aleatoria para `API_SECRET_KEY`.
3. `uvicorn main:app --host 127.0.0.1 --port 8000`.
4. Abrir `http://127.0.0.1:8000/docs` y `http://127.0.0.1:8000/health`.

## Render

Subir el contenido a un repositorio privado GitHub; crear un Blueprint con `render.yaml`. Render genera `API_SECRET_KEY`. Configurar `SHALOM_API_URL` y, si corresponde, `SHALOM_API_TOKEN` únicamente con valores de un servicio autorizado. Si no se dispone de un endpoint, dejar sin configurar y no esperar rastreo real. `/health` solo comprueba el proceso; `/ready` solo comprueba presencia de configuración. No usar secretos en el repositorio.

## Contrato de integración (ejemplo, no confirmado con Shalom)

El cliente envía POST JSON con `numero` y `codigo` al endpoint configurado. Espera un objeto JSON con `estado_encontrado` booleano y `datos_envio` objeto. Ajustar este contrato según la documentación de la interfaz autorizada antes de activar producción. No usa los dominios de las capturas como endpoints confirmados.

## Pruebas

`pip install pytest` y `python -m pytest -q`. Las pruebas simulan las respuestas externas; no acreditan rastreo real. Para reducir exposición de códigos en registros, preferir POST y no registrar cuerpos o respuestas con información de envíos. GET se conserva por compatibilidad.
