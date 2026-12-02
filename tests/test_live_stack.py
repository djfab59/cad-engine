"""Tests E2E contre la stack Docker en cours (cad-engine + orca-slicer + cad-web)."""

import base64
import json
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request

CAD_PROJECTS_DIR = Path("/data/github/cad-projects")
TEST_PROJECT = "test_e2e_suite_tmp"


def _http_json(url: str, method: str = "GET", payload: dict | None = None, timeout: int = 180) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _http_get_bytes(url: str, timeout: int = 15) -> tuple[int, bytes]:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.status, resp.read()


def main() -> int:
    proj_dir = CAD_PROJECTS_DIR / TEST_PROJECT
    if proj_dir.exists():
        shutil.rmtree(proj_dir)

    try:
        # 1. Generation CAO build123d dans cad-engine
        print("[1/6] Test build123d + export_part dans cad-engine...")
        (proj_dir / "output").mkdir(parents=True, exist_ok=True)
        design_py = proj_dir / "design.py"
        design_py.write_text(
            "from pathlib import Path\n"
            "from build123d import Box\n"
            "from cad_engine.export import export_part\n"
            "part = Box(12, 12, 8)\n"
            "export_part(part, 'test_cube', output_dir=Path(__file__).parent / 'output')\n",
            encoding="utf-8",
        )
        res = subprocess.run(
            ["docker", "exec", "cad-engine", "python3", f"/projects/{TEST_PROJECT}/design.py"],
            capture_output=True,
            text=True,
            check=True,
        )
        print("   ", res.stdout.strip())
        assert "Watertight=True" in res.stdout and "Bodies=1" in res.stdout, res.stdout
        assert (proj_dir / "output" / "test_cube.step").is_file()
        assert (proj_dir / "output" / "test_cube.stl").is_file()
        assert (proj_dir / "output" / "test_cube_preview.png").is_file()

        # 2. Endpoints Web de base (executes depuis l'hote via docker exec cad-web)
        print("[2/6] Test endpoints web (/, /api/printers, /api/projects, /api/files)...")
        web_check = subprocess.run(
            [
                "docker",
                "exec",
                "cad-web",
                "python3",
                "-c",
                (
                    "import json, urllib.request\n"
                    "assert urllib.request.urlopen('http://127.0.0.1:8000/').status == 200\n"
                    "pr = json.loads(urllib.request.urlopen('http://127.0.0.1:8000/api/printers').read())\n"
                    "ids = [p['id'] for p in pr['printers']]\n"
                    "assert 'k1c' in ids and 'ender3_v3' in ids, pr\n"
                    "pj = json.loads(urllib.request.urlopen('http://127.0.0.1:8000/api/projects').read())\n"
                    "names = [p['name'] for p in pj['projects']]\n"
                    f"assert '{TEST_PROJECT}' in names, names\n"
                    f"stl = urllib.request.urlopen('http://127.0.0.1:8000/api/files/{TEST_PROJECT}/test_cube.stl').read()\n"
                    "assert len(stl) > 100\n"
                    "print('WEB_BASE_OK', ids)\n"
                ),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        print("   ", web_check.stdout.strip())

        # 3. Statut imprimantes (lecture seule)
        print("[3/6] Test statut imprimantes (lecture seule)...")
        st_check = subprocess.run(
            [
                "docker",
                "exec",
                "cad-web",
                "python3",
                "-c",
                (
                    "import json, urllib.request\n"
                    "for pid in ('k1c', 'ender3_v3'):\n"
                    "    d = json.loads(urllib.request.urlopen(f'http://127.0.0.1:8000/api/printer/{pid}/status', timeout=10).read())\n"
                    "    assert 'online' in d, d\n"
                    "    print(pid, 'online=' + str(d['online']), 'plug_on=' + str(d.get('plug_on')))\n"
                ),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        for line in st_check.stdout.strip().splitlines():
            print("   ", line)

        # 4. Slicing E2E via cad-web -> orca-slicer
        print("[4/6] Test slicing E2E (/api/slice -> OrcaSlicer)...")
        slice_check = subprocess.run(
            [
                "docker",
                "exec",
                "cad-web",
                "python3",
                "-c",
                (
                    "import json, urllib.request\n"
                    f"payload = json.dumps({{'project': '{TEST_PROJECT}', 'part': 'test_cube', 'printer': 'k1c', 'quality': '0.20', 'infill': 15}}).encode()\n"
                    "req = urllib.request.Request('http://127.0.0.1:8000/api/slice', data=payload, headers={'Content-Type': 'application/json'}, method='POST')\n"
                    "res = json.loads(urllib.request.urlopen(req, timeout=120).read())\n"
                    "assert res.get('gcode', '').endswith('.gcode'), res\n"
                    "assert res.get('layer_count', 0) > 0, res\n"
                    "print('SLICE_OK', res['gcode'], res.get('duration_str'), res.get('layer_count'))\n"
                ),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        slice_line = slice_check.stdout.strip()
        print("   ", slice_line)
        gcode_name = slice_line.split()[1]
        gcode_file = proj_dir / "output" / gcode_name
        assert gcode_file.is_file()
        assert "; thumbnail begin" in gcode_file.read_text(encoding="utf-8", errors="ignore")[:20000]

        # 5. Suppression du slice via API
        print("[5/6] Test suppression slice (DELETE /api/slices/...)...")
        del_check = subprocess.run(
            [
                "docker",
                "exec",
                "cad-web",
                "python3",
                "-c",
                (
                    "import urllib.request\n"
                    f"req = urllib.request.Request('http://127.0.0.1:8000/api/slices/{TEST_PROJECT}/{gcode_name}', method='DELETE')\n"
                    "assert urllib.request.urlopen(req, timeout=15).status == 200\n"
                    "print('DELETE_SLICE_OK')\n"
                ),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        print("   ", del_check.stdout.strip())
        assert not gcode_file.exists()

        # 6. Import STL via API
        print("[6/6] Test import STL (/api/import-stl)...")
        stl_b64 = base64.b64encode((proj_dir / "output" / "test_cube.stl").read_bytes()).decode("ascii")
        imp_check = subprocess.run(
            [
                "docker",
                "exec",
                "cad-web",
                "python3",
                "-c",
                (
                    "import json, urllib.request\n"
                    f"payload = json.dumps({{'project': '{TEST_PROJECT}', 'filename': 'imported_cube.stl', 'data_b64': '{stl_b64}'}}).encode()\n"
                    "req = urllib.request.Request('http://127.0.0.1:8000/api/import-stl', data=payload, headers={'Content-Type': 'application/json'}, method='POST')\n"
                    "res = json.loads(urllib.request.urlopen(req, timeout=15).read())\n"
                    "assert res.get('filename') == 'imported_cube.stl', res\n"
                    "print('IMPORT_STL_OK')\n"
                ),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        print("   ", imp_check.stdout.strip())
        assert (proj_dir / "output" / "imported_cube.stl").is_file()

        print("ALL E2E LIVE TESTS PASSED!")
        return 0
    finally:
        if proj_dir.exists():
            shutil.rmtree(proj_dir)


if __name__ == "__main__":
    sys.exit(main())
