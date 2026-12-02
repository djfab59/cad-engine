"""Minimal HTTP API inside cad-engine to convert STEP/STP files to STL via build123d."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading

import build123d as bd

PROJECTS_DIR = Path("/projects").resolve()
OCC_LOCK = threading.Lock()


def _safe_output_file(raw_path: str, allowed_exts: tuple[str, ...]) -> Path:
    p = Path(raw_path).resolve()
    if not p.is_relative_to(PROJECTS_DIR) or p.parent.name != "output" or p.parent.parent.parent != PROJECTS_DIR:
        raise ValueError("Chemin invalide (hors /projects/<projet>/output)")
    if p.suffix.lower() not in allowed_exts:
        raise ValueError(f"Extension non autorisee : {p.suffix}")
    return p


class StepHandler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(200, {"status": "ok"})
            return
        self._send_json(404, {"detail": "Not found"})

    def do_POST(self) -> None:
        if self.path != "/step-to-stl":
            self._send_json(404, {"detail": "Not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 1024 * 1024:
                raise ValueError("Invalid Content-Length")
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            src = _safe_output_file(str(data["src"]), (".step", ".stp"))
            dst = _safe_output_file(str(data["dst"]), (".stl",))
            if not src.is_file():
                raise FileNotFoundError(f"STEP introuvable : {src.name}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".stl", dir=str(dst.parent))
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                with OCC_LOCK:
                    shape = bd.import_step(str(src))
                    bd.export_stl(shape, str(tmp_path), tolerance=0.01, angular_tolerance=0.1)
                if not tmp_path.is_file() or tmp_path.stat().st_size <= 84:
                    raise RuntimeError("Conversion STEP -> STL vide")
                os.replace(tmp_path, dst)
            finally:
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
            self._send_json(200, {"ok": True, "stl": dst.name})
        except Exception as exc:
            self._send_json(400, {"detail": str(exc)})


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 8002), StepHandler)
    print("STEP converter API listening on :8002", flush=True)
    server.serve_forever()
