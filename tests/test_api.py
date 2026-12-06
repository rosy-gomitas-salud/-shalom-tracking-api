import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
import main
from services.shalom import ShalomClientError

client = TestClient(main.app)
HEADERS = {"X-API-Key": "test-key"}
BODY = {"orden": "12345", "codigo": "ABCD"}

@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(main.settings, "API_SECRET_KEY", SecretStr("test-key"))
    monkeypatch.setattr(main.settings, "SHALOM_API_URL", None)
    main.cache_envios.clear()

def test_health():
    assert client.get("/health").json() == {"status": "ok"}

def test_auth():
    assert client.post("/api/v1/rastreo", json=BODY).status_code == 401

def test_missing_secret(monkeypatch):
    monkeypatch.setattr(main.settings, "API_SECRET_KEY", None)
    assert client.post("/api/v1/rastreo", headers=HEADERS, json=BODY).status_code == 503

def test_not_configured():
    assert client.post("/api/v1/rastreo", headers=HEADERS, json=BODY).status_code == 503
    assert client.get("/ready", headers=HEADERS).status_code == 503

def test_cache_and_refresh(monkeypatch):
    calls = []
    async def fake(orden, codigo, config):
        calls.append(orden)
        return {"orden": orden, "codigo": codigo, "estado_encontrado": True, "datos_envio": {"estado": "prueba"}}
    monkeypatch.setattr(main, "consultar_guia_shalom", fake)
    assert client.post("/api/v1/rastreo", headers=HEADERS, json=BODY).json()["fuente"] == "en_vivo"
    assert client.get("/api/v1/rastreo", headers=HEADERS, params=BODY).json()["fuente"] == "cache"
    assert client.post("/api/v1/rastreo", headers=HEADERS, json={**BODY, "forzar_actualizacion": True}).json()["fuente"] == "en_vivo"
    assert len(calls) == 2

def test_block_stops(monkeypatch):
    calls = []
    async def fake(*args):
        calls.append(1)
        raise ShalomClientError("Verificación requerida", 403)
    monkeypatch.setattr(main, "consultar_guia_shalom", fake)
    assert client.post("/api/v1/rastreo", headers=HEADERS, json=BODY).status_code == 403
    assert len(calls) == 1

def test_validation():
    assert client.post("/api/v1/rastreo", headers=HEADERS, json={"orden":"    ","codigo":"AB"}).status_code == 422
