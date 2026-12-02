"""Internal JSON-only HTTP API for headless OrcaSlicer jobs."""

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

from slice import slice_part

PROJECTS_DIR = Path("/projects").resolve()
SLICE_LOCK = threading.Lock()


def _safe_output_dir(project: str) -> Path:
    if not project or "/" in project or "\\" in project or project.startswith("."):
        raise ValueError("Invalid project name")
    out_dir = (PROJECTS_DIR / project / "output").resolve()
    if not out_dir.is_relative_to(PROJECTS_DIR) or not out_dir.is_dir():
        raise FileNotFoundError("Project output directory not found")
    return out_dir


_UNIT_SCALE = {
    "micron": 0.001,
    "millimeter": 1.0,
    "centimeter": 10.0,
    "inch": 25.4,
    "foot": 304.8,
    "meter": 1000.0,
}
_IDENTITY_MTX = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)


def _parse_mtx(text: str | None) -> tuple[float, ...]:
    if not text:
        return _IDENTITY_MTX
    vals = [float(x) for x in text.strip().split()]
    return tuple(vals) if len(vals) == 12 else _IDENTITY_MTX


def _mul_mtx(a: tuple[float, ...], b: tuple[float, ...]) -> tuple[float, ...]:
    """Compose 3MF affine matrices (p * a * b in row-vector form: M_total = b then a)."""
    # Applying b then a: p' = (p * b) * a
    return (
        b[0]*a[0] + b[1]*a[3] + b[2]*a[6],
        b[0]*a[1] + b[1]*a[4] + b[2]*a[7],
        b[0]*a[2] + b[1]*a[5] + b[2]*a[8],
        b[3]*a[0] + b[4]*a[3] + b[5]*a[6],
        b[3]*a[1] + b[4]*a[4] + b[5]*a[7],
        b[3]*a[2] + b[4]*a[5] + b[5]*a[8],
        b[6]*a[0] + b[7]*a[3] + b[8]*a[6],
        b[6]*a[1] + b[7]*a[4] + b[8]*a[7],
        b[6]*a[2] + b[7]*a[5] + b[8]*a[8],
        b[9]*a[0] + b[10]*a[3] + b[11]*a[6] + a[9],
        b[9]*a[1] + b[10]*a[4] + b[11]*a[7] + a[10],
        b[9]*a[2] + b[10]*a[5] + b[11]*a[8] + a[11],
    )


def _apply_mtx(m: tuple[float, ...], x: float, y: float, z: float, scale: float) -> tuple[float, float, float]:
    return (
        (x * m[0] + y * m[3] + z * m[6] + m[9]) * scale,
        (x * m[1] + y * m[4] + z * m[7] + m[10]) * scale,
        (x * m[2] + y * m[5] + z * m[8] + m[11]) * scale,
    )


def _mtx_det(m: tuple[float, ...]) -> float:
    return (
        m[0] * (m[4] * m[8] - m[5] * m[7])
        - m[1] * (m[3] * m[8] - m[5] * m[6])
        + m[2] * (m[3] * m[7] - m[4] * m[6])
    )


def _extract_3mf_to_stl(src_3mf: Path, dst_stl: Path) -> bool:
    """Extract meshes from a 3MF archive directly into a binary STL file."""
    max_xml_bytes = 256 * 1024 * 1024
    total_xml_bytes = 0
    with zipfile.ZipFile(src_3mf, "r") as zf:
        names = {n.lstrip("/"): n for n in zf.namelist()}
        model_cache: dict[str, tuple[float, dict[str, ET.Element], ET.Element]] = {}

        def load_model(path: str) -> tuple[float, dict[str, ET.Element], ET.Element] | None:
            nonlocal total_xml_bytes
            key = path.lstrip("/")
            if key in model_cache:
                return model_cache[key]
            actual = names.get(key)
            if not actual:
                return None
            info = zf.getinfo(actual)
            if info.file_size > max_xml_bytes or total_xml_bytes + info.file_size > max_xml_bytes:
                raise ValueError("Archive 3MF trop volumineuse")
            total_xml_bytes += info.file_size
            root = ET.fromstring(zf.read(actual))
            scale = _UNIT_SCALE.get(root.attrib.get("unit", "millimeter").lower(), 1.0)
            objs: dict[str, ET.Element] = {}
            for elem in root.iter():
                if elem.tag.rsplit("}", 1)[-1] == "object" and "id" in elem.attrib:
                    objs[elem.attrib["id"]] = elem
            model_cache[key] = (scale, objs, root)
            return model_cache[key]

        triangles_out: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]] = []

        def collect_object(model_path: str, obj_id: str, mtx: tuple[float, ...], visiting: set[tuple[str, str]]) -> None:
            node_key = (model_path.lstrip("/"), obj_id)
            if node_key in visiting:
                raise ValueError("Cycle detecte dans les composants 3MF")
            loaded = load_model(model_path)
            if not loaded:
                return
            scale, objs, _ = loaded
            obj = objs.get(obj_id)
            if obj is None:
                return
            visiting.add(node_key)
            try:
                flip = _mtx_det(mtx) < 0.0
                for child in obj:
                    tag = child.tag.rsplit("}", 1)[-1]
                    if tag == "mesh":
                        verts: list[tuple[float, float, float]] = []
                        tris: list[tuple[int, int, int]] = []
                        for sub in child:
                            stag = sub.tag.rsplit("}", 1)[-1]
                            if stag == "vertices":
                                for v in sub:
                                    a = v.attrib
                                    verts.append(_apply_mtx(mtx, float(a["x"]), float(a["y"]), float(a["z"]), scale))
                            elif stag == "triangles":
                                for t in sub:
                                    a = t.attrib
                                    tris.append((int(a["v1"]), int(a["v2"]), int(a["v3"])))
                        for i1, i2, i3 in tris:
                            if flip:
                                triangles_out.append((verts[i1], verts[i3], verts[i2]))
                            else:
                                triangles_out.append((verts[i1], verts[i2], verts[i3]))
                    elif tag == "components":
                        for comp in child:
                            if comp.tag.rsplit("}", 1)[-1] != "component":
                                continue
                            cid = comp.attrib.get("objectid")
                            if not cid:
                                continue
                            cpath = next((v for k, v in comp.attrib.items() if k.rsplit("}", 1)[-1] == "path"), model_path)
                            cmtx = _mul_mtx(mtx, _parse_mtx(comp.attrib.get("transform")))
                            collect_object(cpath, cid, cmtx, visiting)
            finally:
                visiting.remove(node_key)

        main_path = "3D/3dmodel.model"
        main_loaded = load_model(main_path)
        if main_loaded:
            _, _, root = main_loaded
            for elem in root:
                if elem.tag.rsplit("}", 1)[-1] == "build":
                    for item in elem:
                        if item.tag.rsplit("}", 1)[-1] == "item" and "objectid" in item.attrib:
                            ipath = next((v for k, v in item.attrib.items() if k.rsplit("}", 1)[-1] == "path"), main_path)
                            imtx = _parse_mtx(item.attrib.get("transform"))
                            collect_object(ipath, item.attrib["objectid"], imtx, set())

        if not triangles_out:
            for key in sorted(names):
                if key.lower().endswith(".model"):
                    loaded = load_model(key)
                    if loaded:
                        for oid in loaded[1]:
                            collect_object(key, oid, _IDENTITY_MTX, set())

        if not triangles_out:
            return False

        header = b"cad-engine 3mf->stl".ljust(80, b"\x00")
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".stl", dir=str(dst_stl.parent))
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with open(tmp_path, "wb") as f:
                f.write(header)
                f.write(struct.pack("<I", len(triangles_out)))
                for p0, p1, p2 in triangles_out:
                    ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
                    vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
                    nx = uy * vz - uz * vy
                    ny = uz * vx - ux * vz
                    nz = ux * vy - uy * vx
                    nlen = math.sqrt(nx * nx + ny * ny + nz * nz)
                    if nlen > 0.0:
                        nx, ny, nz = nx / nlen, ny / nlen, nz / nlen
                    else:
                        nx, ny, nz = 0.0, 0.0, 0.0
                    f.write(struct.pack("<12fH", nx, ny, nz, p0[0], p0[1], p0[2], p1[0], p1[1], p1[2], p2[0], p2[1], p2[2], 0))
            os.replace(tmp_path, dst_stl)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        return True


class SlicerHandler(BaseHTTPRequestHandler):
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
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 200 * 1024 * 1024:
                raise ValueError("Invalid Content-Length")
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send_json(400, {"detail": "Invalid JSON"})
            return

        if self.path == "/slice":
            try:
                project = str(data["project"])
                part = str(data["part"])
                if "/" in part or "\\" in part or part.startswith("."):
                    raise ValueError("Invalid part name")
                out_dir = _safe_output_dir(project)
                stl_path = (out_dir / f"{part}.stl").resolve()
                if not stl_path.is_relative_to(out_dir) or not stl_path.is_file():
                    raise FileNotFoundError(f"STL not found: {part}.stl")

                with SLICE_LOCK:
                    meta = slice_part(
                        stl_path,
                        printer=str(data.get("printer", "k1c")),
                        quality=str(data.get("quality", "0.20")),
                        infill=int(data.get("infill", 20)),
                        infill_pattern=str(data.get("infill_pattern", "grid")),
                        surface_pattern=str(data.get("surface_pattern", "concentric")),
                        walls=int(data.get("walls", 3)),
                        shell_layers=int(data["shell_layers"]) if data.get("shell_layers") is not None else None,
                        speed=int(data.get("speed", 200)),
                        elephant_foot=float(data.get("elephant_foot", 0.0)),
                        supports=data.get("supports", "none"),
                        support_angle=int(data.get("support_angle", 40)),
                        adhesion=str(data.get("adhesion", "skirt")),
                        skirt_loops=int(data.get("skirt_loops", 3)),
                        brim_width=float(data.get("brim_width", 5.0)),
                        material=str(data.get("material", "PLA")),
                        nozzle_temp=int(data["nozzle_temp"]) if data.get("nozzle_temp") is not None else None,
                        bed_temp=int(data["bed_temp"]) if data.get("bed_temp") is not None else None,
                        ironing=str(data.get("ironing", "no ironing")),
                        rotate=(
                            float(data.get("rotate_x", 0.0)),
                            float(data.get("rotate_y", 0.0)),
                            float(data.get("rotate_z", 0.0)),
                        ),
                    )
                meta["url"] = f"/api/files/{project}/{meta['gcode']}"
                self._send_json(200, meta)
            except FileNotFoundError as exc:
                self._send_json(404, {"detail": str(exc)})
            except Exception as exc:
                self._send_json(400, {"detail": str(exc)})
            return

        if self.path == "/import-stl":
            try:
                project = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(data.get("project", "")).strip()).strip("_")
                if not project:
                    raise ValueError("Nom de projet invalide")
                raw_name = Path(str(data.get("filename", ""))).name
                safe_name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", raw_name).lstrip(".")
                ext = Path(safe_name).suffix.lower()
                stem = Path(safe_name).stem
                if not stem or ext not in (".stl", ".3mf", ".step", ".stp"):
                    raise ValueError("Le fichier doit etre un .stl, .3mf, .step ou .stp")
                safe_name = f"{stem}{ext}"
                overwrite = bool(data.get("overwrite", False))
                raw_b64 = str(data.get("data_b64", ""))
                if "," in raw_b64:
                    raw_b64 = raw_b64.split(",", 1)[1]
                file_bytes = base64.b64decode(raw_b64, validate=True)
                if not file_bytes:
                    raise ValueError("Fichier vide")

                out_dir = (PROJECTS_DIR / project / "output").resolve()
                if not out_dir.is_relative_to(PROJECTS_DIR):
                    raise ValueError("Chemin invalide")
                out_dir.mkdir(parents=True, exist_ok=True)
                target = (out_dir / safe_name).resolve()
                stl_dst = (out_dir / f"{stem}.stl").resolve()
                if not overwrite:
                    if target.exists():
                        self._send_json(409, {"detail": f"'{safe_name}' existe deja dans '{project}'."})
                        return
                    if ext != ".stl" and stl_dst.exists():
                        self._send_json(409, {"detail": f"'{stl_dst.name}' existe deja dans '{project}'."})
                        return

                had_target = target.exists()
                prev_bytes = target.read_bytes() if had_target else None
                target.write_bytes(file_bytes)
                try:
                    if ext == ".3mf":
                        if not _extract_3mf_to_stl(target, stl_dst):
                            with tempfile.TemporaryDirectory() as tmp:
                                tmp_dir = Path(tmp)
                                with SLICE_LOCK:
                                    subprocess.run(
                                        ["xvfb-run", "-a", "/opt/orca-slicer/AppRun", "--export-stl", "--outputdir", str(tmp_dir), str(target)],
                                        capture_output=True,
                                        text=True,
                                        timeout=120,
                                        check=False,
                                    )
                                stls = sorted(tmp_dir.rglob("*.stl"))
                                if not stls:
                                    raise RuntimeError("Impossible d'extraire le STL depuis ce 3MF")
                                for idx, stl_src in enumerate(stls):
                                    stl_dst_name = f"{stem}.stl" if len(stls) == 1 else f"{stem}_{idx+1}.stl"
                                    shutil.move(str(stl_src), str(out_dir / stl_dst_name))
                    elif ext in (".step", ".stp"):
                        req = urllib.request.Request(
                            "http://cad-engine:8002/step-to-stl",
                            data=json.dumps({"src": str(target), "dst": str(stl_dst)}).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        try:
                            with urllib.request.urlopen(req, timeout=120) as resp:
                                if resp.status != 200:
                                    raise RuntimeError("Conversion STEP -> STL echouee")
                        except urllib.error.HTTPError as exc:
                            detail = exc.read().decode("utf-8", errors="ignore")
                            raise RuntimeError(f"Conversion STEP echouee : {detail}") from exc
                except Exception:
                    if had_target and prev_bytes is not None:
                        target.write_bytes(prev_bytes)
                    else:
                        target.unlink(missing_ok=True)
                    raise

                self._send_json(200, {"ok": True, "project": project, "filename": safe_name})
            except Exception as exc:
                self._send_json(400, {"detail": str(exc)})
            return

        if self.path == "/delete":
            try:
                project = str(data["project"])
                gcode_name = str(data["gcode"])
                if "/" in gcode_name or "\\" in gcode_name or gcode_name.startswith(".") or not gcode_name.endswith(".gcode"):
                    raise ValueError("Invalid gcode filename")
                out_dir = _safe_output_dir(project)
                gcode_path = (out_dir / gcode_name).resolve()
                meta_path = (out_dir / (gcode_name[:-6] + ".slice.json")).resolve()
                if not gcode_path.is_relative_to(out_dir) or not meta_path.is_relative_to(out_dir):
                    raise ValueError("Invalid gcode path")
                if gcode_path.is_file():
                    gcode_path.unlink()
                if meta_path.is_file():
                    meta_path.unlink()
                self._send_json(200, {"deleted": gcode_name})
            except Exception as exc:
                self._send_json(400, {"detail": str(exc)})
            return

        self._send_json(404, {"detail": "Not found"})

    def log_message(self, format: str, *args) -> None:
        return


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 8001), SlicerHandler)
    print("OrcaSlicer JSON API listening on :8001", flush=True)
    server.serve_forever()
