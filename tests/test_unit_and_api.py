"""Tests unitaires et d'integration API pour cad-engine (web + slicer + config)."""

import http.client
import importlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

try:
    import uvicorn
except ImportError:  # Execution cote hote (TestSlicerConfig uniquement)
    uvicorn = None

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "slicer") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "slicer"))


class _FakeHTTPResponse:
    def __init__(self, payload: dict, status: int = 200):
        self._data = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _Resp:
    def __init__(self, status: int, body: bytes):
        self.status_code = status
        self.content = body

    def json(self) -> dict:
        return json.loads(self.content.decode("utf-8"))


class _LocalASGIClient:
    """Client HTTP leger sur uvicorn (sans dependance httpx)."""

    def __init__(self, app):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()

        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(50):
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)

    def request(self, method: str, path: str, json_body: dict | None = None) -> _Resp:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            body = json.dumps(json_body).encode("utf-8") if json_body is not None else None
            headers = {"Content-Type": "application/json"} if json_body is not None else {}
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            return _Resp(resp.status, resp.read())
        finally:
            conn.close()

    def get(self, path: str) -> _Resp:
        return self.request("GET", path)

    def post(self, path: str, json: dict | None = None) -> _Resp:
        return self.request("POST", path, json_body=json)

    def close(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=2)


@unittest.skipIf(uvicorn is None, "uvicorn not installed in this environment")
class TestWebPortalAPI(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmp_dir.name)
        self.projects_dir = self.tmp / "projects"
        self.projects_dir.mkdir()

        out = self.projects_dir / "demo_part" / "output"
        out.mkdir(parents=True)
        (out / "demo_part.stl").write_bytes(b"solid demo\nendsolid demo\n")
        (out / "secret.py").write_text("SECRET = 1\n", encoding="utf-8")
        (out / "demo_part_k1c_0.20mm.gcode").write_text("; GCODE\nG28\n", encoding="utf-8")
        (out / "demo_part_k1c_0.20mm.gcode.slice.json").write_text(
            json.dumps({"part": "demo_part", "gcode": "demo_part_k1c_0.20mm.gcode", "printer": "k1c"}),
            encoding="utf-8",
        )

        self.cfg_path = self.tmp / "printers.json"
        self.cfg_path.write_text(
            json.dumps(
                {
                    "printers": [
                        {
                            "id": "k1c",
                            "name": "Creality K1C",
                            "short_name": "K1C",
                            "moonraker_url": "${MOONRAKER_PRINTER_1_URL}",
                            "power": {"provider": "jeedom", "state_cmd": 101, "on_cmd": 102, "off_cmd": 103},
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

        self.env_patch = patch.dict(
            os.environ,
            {
                "PROJECTS_DIR": str(self.projects_dir),
                "PRINTERS_CONFIG": str(self.cfg_path),
                "MOONRAKER_PRINTER_1_URL": "http://mock-moonraker:7125",
                "JEEDOM_URL": "http://mock-jeedom",
                "JEEDOM_API_KEY": "fake-key",
            },
        )
        self.env_patch.start()
        import web.app as app_mod
        self.app_mod = importlib.reload(app_mod)
        self.client = _LocalASGIClient(self.app_mod.app)

    def tearDown(self):
        self.client.close()
        self.env_patch.stop()
        self.tmp_dir.cleanup()

    def test_static_and_pwa_routes(self):
        for route in ("/", "/manifest.json", "/sw.js", "/favicon.ico"):
            r = self.client.get(route)
            self.assertEqual(r.status_code, 200, msg=f"Route {route} failed")

    def test_printers_endpoint_with_jeedom(self):
        r = self.client.get("/api/printers")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["jeedom_enabled"])
        self.assertEqual(len(data["printers"]), 1)
        p = data["printers"][0]
        self.assertEqual(p["id"], "k1c")
        self.assertTrue(p["has_moonraker"])
        self.assertTrue(p["has_power"])

    def test_colleague_mode_without_jeedom_or_moonraker(self):
        cfg_colleague = self.tmp / "printers_colleague.json"
        cfg_colleague.write_text(
            json.dumps({"printers": [{"id": "mk4", "name": "Prusa MK4", "short_name": "MK4"}]}),
            encoding="utf-8",
        )
        self.client.close()
        with patch.dict(
            os.environ,
            {
                "PRINTERS_CONFIG": str(cfg_colleague),
                "JEEDOM_URL": "",
                "JEEDOM_API_KEY": "",
                "MOONRAKER_PRINTER_1_URL": "",
            },
        ):
            mod = importlib.reload(self.app_mod)
            self.client = _LocalASGIClient(mod.app)
            r = self.client.get("/api/printers")
            self.assertEqual(r.status_code, 200)
            data = r.json()
            self.assertFalse(data["jeedom_enabled"])
            self.assertEqual(data["printers"][0]["id"], "mk4")
            self.assertFalse(data["printers"][0]["has_moonraker"])
            self.assertFalse(data["printers"][0]["has_power"])
            p_res = self.client.post("/api/printer/mk4/power", json={"state": "on"})
            self.assertEqual(p_res.status_code, 404)

    def test_projects_and_file_security(self):
        r = self.client.get("/api/projects")
        self.assertEqual(r.status_code, 200)
        projects = r.json()["projects"]
        self.assertEqual(len(projects), 1)
        self.assertEqual(projects[0]["name"], "demo_part")

        ok_file = self.client.get("/api/files/demo_part/demo_part.stl")
        self.assertEqual(ok_file.status_code, 200)

        self.assertIn(self.client.get("/api/files/..%2Fetc/passwd").status_code, (400, 404))
        self.assertEqual(self.client.get("/api/files/demo_part/secret.py").status_code, 403)

    def test_safe_shutoff_fail_closed(self):
        with patch.object(self.app_mod, "_get_plug_state", return_value=True):
            with patch("urllib.request.urlopen", side_effect=OSError("timeout")):
                r = self.client.post("/api/printer/k1c/power", json={"state": "off"})
                self.assertEqual(r.status_code, 409)

        printing_payload = {"result": {"status": {"print_stats": {"state": "printing"}, "extruder": {"temperature": 210, "target": 215}}}}
        with patch.object(self.app_mod, "_get_plug_state", return_value=True):
            with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(printing_payload)):
                r = self.client.post("/api/printer/k1c/power", json={"state": "off"})
                self.assertEqual(r.status_code, 409)

        hot_payload = {"result": {"status": {"print_stats": {"state": "complete"}, "extruder": {"temperature": 85.0, "target": 0}}}}
        with patch.object(self.app_mod, "_get_plug_state", return_value=True):
            with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(hot_payload)):
                r = self.client.post("/api/printer/k1c/power", json={"state": "off"})
                self.assertEqual(r.status_code, 409)

        cool_payload = {"result": {"status": {"print_stats": {"state": "standby"}, "extruder": {"temperature": 32.0, "target": 0}}}}
        with patch.object(self.app_mod, "_get_plug_state", return_value=True):
            with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(cool_payload)):
                with patch.object(self.app_mod, "_jeedom_rpc", return_value={"ok": True}):
                    r = self.client.post("/api/printer/k1c/power", json={"state": "off"})
                    self.assertEqual(r.status_code, 200)
                    self.assertFalse(r.json()["plug_on"])

    def test_upload_checks(self):
        r_bad = self.client.post("/api/printer/k1c/upload", json={"project": "demo_part", "gcode": "../evil.gcode"})
        self.assertEqual(r_bad.status_code, 400)

        def fake_urlopen(req, timeout=10):
            url = req if isinstance(req, str) else req.full_url
            if "objects/query" in url:
                return _FakeHTTPResponse({"result": {"status": {"print_stats": {"state": "standby"}, "display_status": {"progress": 0}}}})
            return _FakeHTTPResponse({"item": {"path": "demo_part_k1c_0.20mm.gcode"}})

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            r_ok = self.client.post(
                "/api/printer/k1c/upload",
                json={"project": "demo_part", "gcode": "demo_part_k1c_0.20mm.gcode", "print": True},
            )
            self.assertEqual(r_ok.status_code, 200)
            self.assertTrue(r_ok.json()["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
