"""FastAPI portal for browsing 3D projects, viewing STL models, and downloading files."""

import asyncio
import base64
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.request
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

PROJECTS_DIR = Path(os.environ.get("PROJECTS_DIR", "/projects")).resolve()
SLICER_URL = os.environ.get("SLICER_URL", "http://orca-slicer:8001").rstrip("/")
JEEDOM_URL = os.environ.get("JEEDOM_URL", "").rstrip("/")
JEEDOM_API_KEY = os.environ.get("JEEDOM_API_KEY", "")
SAFE_SHUTOFF_TEMP = 50.0
STATIC_DIR = Path(__file__).parent / "static"
ALLOWED_EXTENSIONS = {".stl", ".step", ".stp", ".3mf", ".gcode", ".png", ".json"}

_ENV_VAR_RE = re.compile(r"^\$\{([A-Za-z0-9_]+)\}$")


def _expand_env(value: str | None) -> str:
    if not value:
        return ""
    m = _ENV_VAR_RE.match(value.strip())
    if m:
        return os.environ.get(m.group(1), "").strip()
    return value.strip()


def load_printers_registry() -> tuple[list[dict], dict[str, str], dict[str, dict[str, int]]]:
    """Load printer definitions from PRINTERS_CONFIG or fall back to built-in defaults."""
    cfg_path = Path(os.environ.get("PRINTERS_CONFIG", "/app/printers.json"))
    raw_printers: list[dict] = []
    if cfg_path.is_file():
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        raw_printers = list(data.get("printers", []))
    else:
        raw_printers = [
            {
                "id": "k1c",
                "name": "Creality K1C",
                "short_name": "K1C",
            },
            {
                "id": "ender3_v3",
                "name": "Creality Ender-3 V3",
                "short_name": "Ender-3 V3",
            },
        ]

    meta_list: list[dict] = []
    urls: dict[str, str] = {}
    jeedom_cmds: dict[str, dict[str, int]] = {}
    jeedom_ready = bool(JEEDOM_URL and JEEDOM_API_KEY)

    for item in raw_printers:
        pid = str(item.get("id", "")).strip()
        if not pid:
            continue
        m_url = _expand_env(item.get("moonraker_url")).rstrip("/")
        urls[pid] = m_url
        power = item.get("power") or {}
        has_power = False
        if power.get("provider") == "jeedom":
            if all(k in power for k in ("state_cmd", "on_cmd", "off_cmd")):
                jeedom_cmds[pid] = {
                    "state": int(power["state_cmd"]),
                    "on": int(power["on_cmd"]),
                    "off": int(power["off_cmd"]),
                }
                has_power = jeedom_ready
        meta_list.append({
            "id": pid,
            "name": str(item.get("name") or pid),
            "short_name": str(item.get("short_name") or item.get("name") or pid),
            "has_moonraker": bool(m_url),
            "has_power": has_power,
        })
    return meta_list, urls, jeedom_cmds


PRINTERS_META, PRINTER_URLS, JEEDOM_PRINTER_CMDS = load_printers_registry()

app = FastAPI(title="CAD Engine Portal", version="0.1.0")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _safe_project_output(project: str) -> Path:
    """Resolve a project's output directory safely inside PROJECTS_DIR."""
    if not project or "/" in project or "\\" in project or project.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid project name")
    output_dir = (PROJECTS_DIR / project / "output").resolve()
    if not output_dir.is_relative_to(PROJECTS_DIR):
        raise HTTPException(status_code=403, detail="Access denied")
    return output_dir


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    """Serve the single-page 3D viewer UI."""
    html_path = STATIC_DIR / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/manifest.json")
def manifest() -> FileResponse:
    """Serve the PWA web app manifest."""
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker() -> FileResponse:
    """Serve the minimal PWA service worker."""
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/favicon.ico")
def favicon() -> FileResponse:
    """Serve the site favicon."""
    return FileResponse(STATIC_DIR / "icons" / "favicon.ico", media_type="image/x-icon")


@app.get("/api/printers")
def list_printers() -> dict:
    """List configured 3D printers and their capabilities."""
    return {
        "printers": PRINTERS_META,
        "jeedom_enabled": bool(JEEDOM_URL and JEEDOM_API_KEY),
    }


@app.get("/api/projects")
def list_projects() -> dict:
    """List all CAD projects and their generated output files."""
    if not PROJECTS_DIR.exists():
        return {"projects": []}

    projects = []
    for entry in sorted(PROJECTS_DIR.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_dir() or entry.name.startswith(".") or entry.name == "__pycache__":
            continue
        output_dir = entry / "output"
        if not output_dir.is_dir():
            continue

        files = []
        slices = []
        for f in sorted(output_dir.iterdir(), key=lambda p: p.name.lower()):
            if not f.is_file():
                continue
            if f.name.endswith(".slice.json"):
                try:
                    meta = json.loads(f.read_text(encoding="utf-8"))
                    meta["url"] = f"/api/files/{entry.name}/{meta['gcode']}"
                    slices.append(meta)
                except Exception:
                    pass
                continue
            if f.suffix.lower() in ALLOWED_EXTENSIONS and f.suffix.lower() != ".json":
                stat = f.stat()
                files.append(
                    {
                        "name": f.name,
                        "ext": f.suffix.lower(),
                        "size": stat.st_size,
                        "mtime": int(stat.st_mtime),
                        "url": f"/api/files/{entry.name}/{f.name}",
                    }
                )
        if files:
            last_mtime = max(f["mtime"] for f in files)
            slices.sort(key=lambda s: s.get("created_at", ""), reverse=True)
            projects.append({"name": entry.name, "last_mtime": last_mtime, "files": files, "slices": slices})

    projects.sort(key=lambda p: p["last_mtime"], reverse=True)
    return {"projects": projects}


@app.get("/api/files/{project}/{filename}")
def get_file(project: str, filename: str) -> FileResponse:
    """Download or stream a generated file from a project's output directory."""
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid filename")
    output_dir = _safe_project_output(project)
    target = (output_dir / filename).resolve()
    if not target.is_relative_to(output_dir) or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    if target.suffix.lower() not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=403, detail="File type not allowed")

    media_type = "image/png" if target.suffix.lower() == ".png" else "application/octet-stream"
    return FileResponse(target, media_type=media_type, filename=target.name)


def _proxy_slicer(path: str, payload: dict) -> JSONResponse:
    """Forward a JSON request to the internal orca-slicer API."""
    req = urllib.request.Request(
        f"{SLICER_URL}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            return JSONResponse(status_code=resp.status, content=json.loads(resp.read().decode("utf-8")))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        try:
            content = json.loads(detail)
        except Exception:
            content = {"detail": detail or str(exc)}
        return JSONResponse(status_code=exc.code, content=content)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Slicer unreachable: {exc}") from exc


async def _read_json_dict(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="JSON invalide") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Objet JSON attendu")
    return data


@app.post("/api/slice")
async def slice_part_endpoint(request: Request) -> JSONResponse:
    """Trigger a headless OrcaSlicer job for a project STL."""
    payload = await _read_json_dict(request)
    return await asyncio.to_thread(_proxy_slicer, "/slice", payload)


@app.delete("/api/slices/{project}/{gcode_name}")
async def delete_slice_endpoint(project: str, gcode_name: str) -> JSONResponse:
    """Delete a generated G-code and its metadata from a project's output."""
    return await asyncio.to_thread(_proxy_slicer, "/delete", {"project": project, "gcode": gcode_name})


@app.post("/api/import-stl")
async def import_stl_endpoint(request: Request) -> JSONResponse:
    """Import a user-uploaded STL/3MF file into /projects/<project>/output/."""
    ctype = request.headers.get("content-type", "")
    if "application/json" in ctype:
        payload = await _read_json_dict(request)
    else:
        raw_bytes = await request.body()
        payload = {
            "project": request.query_params.get("project", ""),
            "filename": request.query_params.get("filename", ""),
            "overwrite": request.query_params.get("overwrite", "false").lower() == "true",
            "data_b64": base64.b64encode(raw_bytes).decode("ascii"),
        }
    return await asyncio.to_thread(_proxy_slicer, "/import-stl", payload)


def _jeedom_rpc(method: str, params: dict | None = None):
    """Call Jeedom JSON-RPC API."""
    if not JEEDOM_URL or not JEEDOM_API_KEY:
        raise HTTPException(status_code=503, detail="Jeedom non configure")
    p = dict(params or {})
    p["apikey"] = JEEDOM_API_KEY
    data = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": p}).encode("utf-8")
    req = urllib.request.Request(
        f"{JEEDOM_URL}/core/api/jeeApi.php",
        data=data,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=8) as r:
        res = json.loads(r.read().decode("utf-8"))
    if "error" in res:
        raise RuntimeError(str(res["error"]))
    return res.get("result")


def _get_plug_state(printer: str) -> bool | None:
    cmds = JEEDOM_PRINTER_CMDS.get(printer)
    if not cmds or not JEEDOM_URL or not JEEDOM_API_KEY:
        return None
    try:
        res = _jeedom_rpc("cmd::execCmd", {"id": cmds["state"]})
        val = res["value"] if isinstance(res, dict) and "value" in res else res
        if isinstance(val, bool):
            return val
        return bool(int(float(val)))
    except Exception:
        return None


@app.get("/api/printer/{printer}/status")
def printer_status(printer: str) -> JSONResponse:
    """Query Moonraker status, temperatures, active print progress, and Jeedom plug state."""
    plug_on = _get_plug_state(printer)
    if plug_on is False:
        return JSONResponse({"online": False, "plug_on": False})
    base_url = PRINTER_URLS.get(printer)
    if not base_url:
        return JSONResponse({"online": False, "plug_on": plug_on, "detail": f"URL non configuree pour {printer}"})
    try:
        with urllib.request.urlopen(f"{base_url}/server/info", timeout=3) as r:
            info = json.loads(r.read().decode("utf-8")).get("result", {})
        query_url = f"{base_url}/printer/objects/query?print_stats&extruder&heater_bed&display_status"
        with urllib.request.urlopen(query_url, timeout=3) as r:
            status = json.loads(r.read().decode("utf-8")).get("result", {}).get("status", {})
        ps = status.get("print_stats", {})
        ext = status.get("extruder", {})
        bed = status.get("heater_bed", {})
        disp = status.get("display_status", {})
        return JSONResponse({
            "online": True,
            "plug_on": plug_on,
            "klipper_state": info.get("klippy_state"),
            "print_state": ps.get("state"),
            "filename": ps.get("filename") or None,
            "progress": round(float(disp.get("progress") or 0.0) * 100, 1),
            "extruder_temp": round(float(ext.get("temperature") or 0.0), 1),
            "extruder_target": round(float(ext.get("target") or 0.0), 1),
            "bed_temp": round(float(bed.get("temperature") or 0.0), 1),
            "bed_target": round(float(bed.get("target") or 0.0), 1),
        })
    except Exception as exc:
        return JSONResponse({"online": False, "plug_on": plug_on, "detail": str(exc)})


def _verify_safe_shutoff(printer: str) -> None:
    """Ensure printer plug can be safely turned off (fail-closed if plug is ON and Moonraker unreachable)."""
    plug_on = _get_plug_state(printer)
    if plug_on is False:
        return
    base_url = PRINTER_URLS.get(printer)
    if not base_url:
        raise HTTPException(status_code=409, detail="Securite : URL Moonraker manquante pour verifier l'etat.")
    try:
        query_url = f"{base_url}/printer/objects/query?print_stats&extruder"
        with urllib.request.urlopen(query_url, timeout=3) as r:
            st = json.loads(r.read().decode("utf-8")).get("result", {}).get("status", {})
    except Exception as exc:
        raise HTTPException(
            status_code=409,
            detail="Impossible d'eteindre : Moonraker injoignable pour verifier l'impression et la temperature.",
        ) from exc

    p_state = st.get("print_stats", {}).get("state")
    if p_state in ("printing", "paused"):
        raise HTTPException(
            status_code=409,
            detail=f"Impossible d'eteindre : impression en cours ({p_state}).",
        )
    ext = st.get("extruder", {})
    raw_temp = ext.get("temperature")
    if raw_temp is None:
        raise HTTPException(
            status_code=409,
            detail="Impossible d'eteindre : temperature de buse inconnue.",
        )
    ext_temp = float(raw_temp)
    if ext_temp > SAFE_SHUTOFF_TEMP:
        raise HTTPException(
            status_code=409,
            detail=f"Impossible d'eteindre : buse encore chaude ({ext_temp:.1f}°C > {SAFE_SHUTOFF_TEMP:.0f}°C).",
        )
    ext_target = float(ext.get("target") or 0.0)
    if ext_target > 0.0:
        raise HTTPException(
            status_code=409,
            detail=f"Impossible d'eteindre : chauffe de buse active (cible {ext_target:.0f}°C).",
        )


@app.post("/api/printer/{printer}/power")
async def printer_power(printer: str, request: Request) -> JSONResponse:
    """Turn a printer smart plug ON or OFF via Jeedom, with fail-closed safety checks before OFF."""
    cmds = JEEDOM_PRINTER_CMDS.get(printer)
    if not cmds:
        raise HTTPException(status_code=404, detail=f"Imprimante inconnue : {printer}")
    body = await _read_json_dict(request)
    state = str(body.get("state", "")).lower()
    if state not in ("on", "off"):
        raise HTTPException(status_code=400, detail="Etat attendu : 'on' ou 'off'")

    if state == "off":
        await asyncio.to_thread(_verify_safe_shutoff, printer)

    try:
        await asyncio.to_thread(_jeedom_rpc, "cmd::execCmd", {"id": cmds[state]})
        return JSONResponse({"ok": True, "printer": printer, "plug_on": state == "on"})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Erreur Jeedom : {exc}") from exc


@app.post("/api/printer/{printer}/upload")
async def printer_upload(printer: str, request: Request) -> JSONResponse:
    """Upload a G-code file to Moonraker, optionally starting the print."""
    base_url = PRINTER_URLS.get(printer)
    if not base_url:
        raise HTTPException(status_code=400, detail=f"URL Moonraker non configuree pour '{printer}'")

    body = await _read_json_dict(request)
    project = str(body.get("project", ""))
    gcode_name = str(body.get("gcode", ""))
    start_print = bool(body.get("print", False))

    if "/" in gcode_name or "\\" in gcode_name or gcode_name.startswith(".") or '"' in gcode_name or "\r" in gcode_name or "\n" in gcode_name or not gcode_name.endswith(".gcode"):
        raise HTTPException(status_code=400, detail="Nom de G-code invalide")

    output_dir = _safe_project_output(project)
    gcode_path = (output_dir / gcode_name).resolve()
    if not gcode_path.is_relative_to(output_dir) or not gcode_path.is_file():
        raise HTTPException(status_code=404, detail="Fichier G-code introuvable")

    def _do_upload() -> JSONResponse:
        if start_print:
            try:
                with urllib.request.urlopen(f"{base_url}/printer/objects/query?print_stats&display_status", timeout=4) as r:
                    st = json.loads(r.read().decode("utf-8")).get("result", {}).get("status", {})
                p_state = st.get("print_stats", {}).get("state")
                if p_state in ("printing", "paused"):
                    pct = round(float(st.get("display_status", {}).get("progress") or 0.0) * 100, 1)
                    raise HTTPException(
                        status_code=409,
                        detail=f"Impression deja en cours ({p_state}, {pct}%). Utilisez 'Envoyer' uniquement.",
                    )
            except HTTPException:
                raise
            except Exception:
                pass

        boundary = f"----CadEngine{uuid.uuid4().hex}"
        file_bytes = gcode_path.read_bytes()
        parts = [
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{gcode_name}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n".encode("utf-8"),
            file_bytes,
            b"\r\n",
        ]
        if start_print:
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="print"\r\n\r\ntrue\r\n'.encode("utf-8")
            )
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        payload = b"".join(parts)

        req = urllib.request.Request(
            f"{base_url}/server/files/upload",
            data=payload,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Content-Length": str(len(payload)),
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=240) as resp:
                result = json.loads(resp.read().decode("utf-8"))
            return JSONResponse({"ok": True, "printer": printer, "gcode": gcode_name, "started": start_print, "moonraker": result})
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")
            raise HTTPException(status_code=exc.code, detail=detail or str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Erreur envoi Moonraker: {exc}") from exc

    return await asyncio.to_thread(_do_upload)
