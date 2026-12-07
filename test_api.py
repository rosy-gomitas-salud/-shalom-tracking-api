"""Pruebas aisladas: no contactan Shalom ni el servidor de producción."""
import os
import unittest
from unittest.mock import patch

os.environ["API_KEYS"] = "test-client-a,test-client-b"
os.environ["WORKER_KEY"] = "test-master-not-production"

from fastapi.testclient import TestClient
import main

BASE = "https://shalom-tracking-api.onrender.com"
A = {"X-API-Key": "test-client-a"}
B = {"X-API-Key": "test-client-b"}
W = {"X-Worker-Key": "test-master-not-production"}
ORDER = {"numero_orden": "TEST-001", "codigo_orden": "TEST"}


class QueueTests(unittest.TestCase):
    def setUp(self):
        main.ITEMS.clear()
        main.JOBS.clear()
        main.PAIRINGS.clear()
        main.LAST_WORKER_CONTACT = 0
        self.client = TestClient(main.app, base_url=BASE)

    def tearDown(self):
        self.client.close()

    def create(self, envios=None, headers=A):
        return self.client.post("/rastrear", headers=headers,
                                json={"envios": [ORDER] if envios is None else envios})

    def test_auth_and_isolation(self):
        self.assertEqual(self.create(headers={}).status_code, 401)
        job = self.create().json()["job_id"]
        self.assertEqual(self.client.get("/resultados/" + job, headers=B).status_code, 404)
        self.assertEqual(self.client.get("/resultados/" + job, headers=A).status_code, 200)
        self.assertEqual(self.client.get("/worker/pendientes").status_code, 401)

    def test_batch_limits(self):
        self.assertEqual(self.create([]).status_code, 400)
        self.assertEqual(self.create([ORDER] * 201).status_code, 400)
        self.assertEqual(self.create([ORDER] * 200).json()["total"], 200)
        self.assertEqual(self.create([{"numero_orden": " ", "codigo_orden": "X"}]).status_code, 400)

    def test_roundtrip_and_idempotency(self):
        job = self.create([ORDER, ORDER]).json()["job_id"]
        path = "/resultados/" + job
        self.assertEqual(self.client.get(path, headers=A).json()["resumen"]["pendiente"], 2)
        pending = self.client.get("/worker/pendientes?limite=2", headers=W).json()["envios"]
        self.assertEqual(len(pending), 2)
        self.assertEqual(self.client.get(path, headers=A).json()["resumen"]["en_proceso"], 2)
        ok = {"id": pending[0]["id"], "ok": True, "resultado": {"estado": "SIMULADO"}}
        fail = {"id": pending[1]["id"], "ok": False, "error": "Error simulado"}
        self.assertEqual(self.client.post("/worker/resultado", headers=W, json=ok).status_code, 200)
        self.assertTrue(self.client.post("/worker/resultado", headers=W, json=ok).json()["ya_registrado"])
        self.assertEqual(self.client.post("/worker/resultado", headers=W, json=fail).status_code, 200)
        result = self.client.get(path, headers=A).json()
        self.assertTrue(result["terminado"])
        self.assertEqual(result["resumen"], {"pendiente": 0, "en_proceso": 0, "listo": 1, "error": 1})
        self.assertEqual(result["envios"][0]["resultado"]["estado"], "SIMULADO")

    def test_worker_ownership(self):
        self.create()
        item = self.client.get("/worker/pendientes?limite=1", headers=W).json()["envios"][0]
        other = {"X-Worker-Key": main._device_token()}
        result = {"id": item["id"], "ok": True, "resultado": {"estado": "SIMULADO"}}
        self.assertEqual(self.client.post("/worker/resultado", headers=other, json=result).status_code, 409)
        self.assertEqual(self.client.post("/worker/resultado", headers=W, json=result).status_code, 200)

    def test_retry_after_lease(self):
        self.create()
        item = self.client.get("/worker/pendientes?limite=1", headers=W).json()["envios"][0]
        self.assertEqual(self.client.get("/worker/pendientes?limite=1", headers=W).json()["envios"], [])
        main.ITEMS[item["id"]]["tomado"] -= main.TIEMPO_EN_PROCESO + 1
        self.assertEqual(self.client.get("/worker/pendientes?limite=1", headers=W).json()["envios"][0]["id"], item["id"])

    def test_pairing_and_expiry(self):
        pair = self.client.post("/vinculacion/iniciar").json()
        claim = {k: pair[k] for k in ("codigo", "secreto")}
        self.assertEqual(self.client.post("/vinculacion/recoger", json=claim).json()["estado"], "pendiente")
        self.assertEqual(self.client.post("/vinculacion/aprobar", json={"codigo": pair["codigo"]}, headers=A).status_code, 401)
        self.assertEqual(self.client.post("/vinculacion/aprobar", json={"codigo": pair["codigo"]}, headers=W).status_code, 200)
        device = self.client.post("/vinculacion/recoger", json=claim).json()
        self.assertEqual(device["vence_en"], 180 * 86400)
        self.assertEqual(self.client.post("/vinculacion/recoger", json=claim).status_code, 404)
        self.assertEqual(self.client.get("/worker/vinculacion", headers={"X-Worker-Key": device["token"]}).status_code, 200)
        with patch("main.time.time", return_value=main.time.time()+181*86400):
            self.assertFalse(main._valid_device(device["token"]))

    def test_panel_session(self):
        login = self.client.post("/panel/sesion", headers=A)
        self.assertEqual(login.status_code, 200)
        cookie = login.headers["set-cookie"].lower()
        for flag in ("httponly", "secure", "samesite=strict", "max-age=15552000"):
            self.assertIn(flag, cookie)
        self.assertTrue(self.client.get("/panel/sesion").json()["ok"])
        self.assertEqual(self.create(headers={}).status_code, 403)
        self.assertEqual(self.create(headers={"Origin": BASE}).status_code, 200)
        self.assertEqual(self.client.delete("/panel/sesion", headers={"Origin": BASE}).status_code, 200)
        self.assertFalse(self.client.get("/panel/sesion").json()["ok"])

    def test_worker_activity(self):
        self.assertFalse(self.client.get("/estado/worker", headers=A).json()["contacto_reciente"])
        self.client.get("/worker/pendientes", headers=W)
        self.assertTrue(self.client.get("/estado/worker", headers=A).json()["contacto_reciente"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
