"""Headless OrcaSlicer CLI wrapper for /projects/<project>/output/*.stl."""

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

from thumb import build_gcode_thumbnail_header

PROFILES_DIR = Path(__file__).parent / "profiles"
ORCA_BIN = "/opt/orca-slicer/AppRun"

_DEFAULT_PRINTER_SPECS = {
    "ender3_v3": {
        "profile": "ender3_v3.json",
        "accelerations": {"default": 8000, "outer_wall": 4000, "inner_wall": 6000, "travel": 8000},
    },
    "k1c": {
        "profile": "k1c.json",
        "accelerations": {"default": 10000, "outer_wall": 5000, "inner_wall": 8000, "travel": 12000},
    },
}


def load_printers_config() -> tuple[dict[str, Path], dict[str, dict[str, int]]]:
    """Load printer profiles and accelerations from PRINTERS_CONFIG or built-in defaults."""
    cfg_path = Path(os.environ.get("PRINTERS_CONFIG", "/app/printers.json"))
    printers: dict[str, Path] = {}
    accels: dict[str, dict[str, int]] = {}
    if cfg_path.is_file():
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        for item in data.get("printers", []):
            pid = item.get("id")
            profile = item.get("profile")
            if not pid or not profile:
                continue
            p_path = Path(profile)
            printers[pid] = p_path if p_path.is_absolute() else (PROFILES_DIR / p_path)
            raw_acc = item.get("accelerations") or {}
            accels[pid] = {
                "default": int(raw_acc.get("default", 8000)),
                "outer_wall": int(raw_acc.get("outer_wall", 4000)),
                "inner_wall": int(raw_acc.get("inner_wall", 6000)),
                "travel": int(raw_acc.get("travel", 8000)),
            }
    if not printers:
        for pid, spec in _DEFAULT_PRINTER_SPECS.items():
            printers[pid] = PROFILES_DIR / spec["profile"]
            accels[pid] = dict(spec["accelerations"])
    return printers, accels


PRINTERS, PRINTER_ACCELS = load_printers_config()
QUALITIES = {
    "0.20": PROFILES_DIR / "process_020_standard.json",
    "0.16": PROFILES_DIR / "process_016_fine.json",
    "0.08": PROFILES_DIR / "process_008_ultra.json",
}
MATERIAL_PRESETS = {
    "PLA": {"nozzle": 215, "bed": 60, "fan_min": 80, "fan_max": 100, "close_fan": 1},
    "PETG": {"nozzle": 245, "bed": 80, "fan_min": 30, "fan_max": 50, "close_fan": 2},
    "ABS": {"nozzle": 260, "bed": 100, "fan_min": 0, "fan_max": 20, "close_fan": 3},
    "TPU": {"nozzle": 225, "bed": 50, "fan_min": 50, "fan_max": 80, "close_fan": 2},
}


def _rotate_binary_stl(src: Path, dst: Path, rx_deg: float, ry_deg: float, rz_deg: float) -> None:
    """Rotate a binary STL by Euler XYZ angles (degrees) without external deps."""
    if rx_deg == 0 and ry_deg == 0 and rz_deg == 0:
        shutil.copy2(src, dst)
        return

    rx, ry, rz = map(math.radians, (rx_deg, ry_deg, rz_deg))
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)

    def rot(x: float, y: float, z: float) -> tuple[float, float, float]:
        y, z = y * cx - z * sx, y * sx + z * cx
        x, z = x * cy + z * sy, -x * sy + z * cy
        x, y = x * cz - y * sz, x * sz + y * cz
        return x, y, z

    data = src.read_bytes()
    is_binary = False
    count = 0
    if len(data) >= 84:
        count = struct.unpack("<I", data[80:84])[0]
        if len(data) >= 84 + count * 50 and not (data.lstrip()[:5].lower() == b"solid" and len(data) != 84 + count * 50):
            is_binary = True

    if is_binary:
        header = data[:80]
        out = bytearray(header + struct.pack("<I", count))
        offset = 84
        for _ in range(count):
            vals = struct.unpack("<12fH", data[offset : offset + 50])
            offset += 50
            n = rot(vals[0], vals[1], vals[2])
            v1 = rot(vals[3], vals[4], vals[5])
            v2 = rot(vals[6], vals[7], vals[8])
            v3 = rot(vals[9], vals[10], vals[11])
            out.extend(struct.pack("<12fH", *n, *v1, *v2, *v3, vals[12]))
        dst.write_bytes(bytes(out))
        return

    # ASCII STL fallback: parse vertices and emit rotated binary STL
    verts: list[tuple[float, float, float]] = []
    for line in data.decode("utf-8", errors="ignore").splitlines():
        parts = line.strip().split()
        if len(parts) == 4 and parts[0].lower() == "vertex":
            verts.append(rot(float(parts[1]), float(parts[2]), float(parts[3])))
    tri_count = len(verts) // 3
    if tri_count == 0:
        raise ValueError("Fichier STL invalide ou vide")
    out = bytearray(b"cad-engine rotated".ljust(80, b"\x00") + struct.pack("<I", tri_count))
    for i in range(0, tri_count * 3, 3):
        p0, p1, p2 = verts[i], verts[i + 1], verts[i + 2]
        ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        nlen = math.sqrt(nx * nx + ny * ny + nz * nz)
        if nlen > 0.0:
            nx, ny, nz = nx / nlen, ny / nlen, nz / nlen
        else:
            nx, ny, nz = 0.0, 0.0, 0.0
        out.extend(struct.pack("<12fH", nx, ny, nz, *p0, *p1, *p2, 0))
    dst.write_bytes(bytes(out))


def slice_part(
    stl_path: Path,
    printer: str = "k1c",
    quality: str = "0.20",
    infill: int = 20,
    infill_pattern: str = "grid",
    surface_pattern: str = "concentric",
    walls: int = 3,
    shell_layers: int | None = None,
    speed: int = 200,
    elephant_foot: float = 0.0,
    supports: str | bool = "none",
    support_angle: int = 40,
    adhesion: str = "skirt",
    skirt_loops: int = 3,
    brim_width: float = 5.0,
    material: str = "PLA",
    nozzle_temp: int | None = None,
    bed_temp: int | None = None,
    ironing: str = "no ironing",
    rotate: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> dict:
    """Slice an STL file with OrcaSlicer CLI and return G-code path + stats."""
    if printer not in PRINTERS:
        raise ValueError(f"Unknown printer '{printer}'. Choose from: {list(PRINTERS)}")
    if quality not in QUALITIES:
        raise ValueError(f"Unknown quality '{quality}'. Choose from: {list(QUALITIES)}")

    out_dir = stl_path.parent
    stem = stl_path.stem
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        work_stl = tmp_dir / stl_path.name
        _rotate_binary_stl(stl_path, work_stl, *rotate)

        process_cfg = json.loads(QUALITIES[quality].read_text(encoding="utf-8"))
        process_cfg["sparse_infill_density"] = f"{int(infill)}%"
        process_cfg["sparse_infill_pattern"] = infill_pattern
        process_cfg["top_surface_pattern"] = surface_pattern
        process_cfg["bottom_surface_pattern"] = surface_pattern
        process_cfg["wall_loops"] = str(int(walls))
        if shell_layers is not None:
            process_cfg["top_shell_layers"] = str(int(shell_layers))
            process_cfg["bottom_shell_layers"] = str(int(shell_layers))
        spd = int(speed)
        process_cfg["outer_wall_speed"] = str(max(25, spd))
        process_cfg["inner_wall_speed"] = str(max(30, min(400, int(round(spd * 1.25)))))
        process_cfg["sparse_infill_speed"] = str(max(40, min(500, int(round(spd * 1.75)))))
        process_cfg["internal_solid_infill_speed"] = str(max(40, min(450, int(round(spd * 1.5)))))
        process_cfg["top_surface_speed"] = str(max(25, int(round(spd * 0.8))))
        process_cfg["support_speed"] = str(min(350, int(round(spd * 1.2))))
        process_cfg["travel_speed"] = str(max(250, min(600, int(round(spd * 2.5)))))
        acc = PRINTER_ACCELS.get(printer, {"default": 8000, "outer_wall": 4000, "inner_wall": 6000, "travel": 8000})
        process_cfg["default_acceleration"] = str(acc["default"])
        process_cfg["outer_wall_acceleration"] = str(acc["outer_wall"])
        process_cfg["inner_wall_acceleration"] = str(acc["inner_wall"])
        process_cfg["initial_layer_acceleration"] = "3000"
        process_cfg["top_surface_acceleration"] = "3000"
        process_cfg["travel_acceleration"] = str(acc["travel"])
        process_cfg["elefant_foot_compensation"] = str(float(elephant_foot))
        if adhesion == "brim":
            process_cfg["skirt_loops"] = "0"
            process_cfg["brim_type"] = "outer_only"
            process_cfg["brim_width"] = str(float(brim_width))
        elif adhesion == "none":
            process_cfg["skirt_loops"] = "0"
            process_cfg["brim_type"] = "no_brim"
            process_cfg["brim_width"] = "0"
        else:
            process_cfg["skirt_loops"] = str(max(0, int(skirt_loops)))
            process_cfg["brim_type"] = "no_brim"
            process_cfg["brim_width"] = "0"
        sup_mode = "tree" if supports is True else ("none" if supports is False else str(supports))
        if sup_mode in ("tree", "normal"):
            process_cfg["enable_support"] = "1"
            process_cfg["support_type"] = "tree(auto)" if sup_mode == "tree" else "normal(auto)"
            process_cfg["support_threshold_angle"] = str(int(support_angle))
        ironing_mode = ironing if ironing in ("no ironing", "top", "all solid") else "no ironing"
        process_cfg["ironing_type"] = ironing_mode
        proc_file = tmp_dir / "process.json"
        proc_file.write_text(json.dumps(process_cfg), encoding="utf-8")

        mat_key = material.upper()
        preset = MATERIAL_PRESETS.get(mat_key, MATERIAL_PRESETS["PLA"])
        n_temp = int(nozzle_temp if nozzle_temp is not None else preset["nozzle"])
        b_temp = int(bed_temp if bed_temp is not None else preset["bed"])
        fila_cfg = json.loads((PROFILES_DIR / "pla_generic.json").read_text(encoding="utf-8"))
        fila_cfg["filament_type"] = [mat_key]
        fila_cfg["nozzle_temperature"] = [str(n_temp)]
        fila_cfg["nozzle_temperature_initial_layer"] = [str(n_temp + 5 if mat_key == "PLA" else n_temp)]
        for plate_key in ("hot_plate_temp", "hot_plate_temp_initial_layer", "textured_plate_temp", "textured_plate_temp_initial_layer", "cool_plate_temp", "cool_plate_temp_initial_layer"):
            fila_cfg[plate_key] = [str(b_temp)]
        fila_cfg["fan_min_speed"] = [str(preset["fan_min"])]
        fila_cfg["fan_max_speed"] = [str(preset["fan_max"])]
        fila_cfg["close_fan_the_first_x_layers"] = [str(preset["close_fan"])]
        fila_file = tmp_dir / "filament.json"
        fila_file.write_text(json.dumps(fila_cfg), encoding="utf-8")

        slice_out = tmp_dir / "out"
        slice_out.mkdir()

        cmd = [
            "xvfb-run",
            "-a",
            ORCA_BIN,
            "--arrange",
            "1",
            "--slice",
            "0",
            "--export-statistics",
            "--load-settings",
            f"{PRINTERS[printer]};{proc_file}",
            "--load-filaments",
            str(fila_file),
            "--load-defaultfila",
            "--outputdir",
            str(slice_out),
            str(work_stl),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=160, check=False)
        gcode_files = list(slice_out.glob("*.gcode"))
        if not gcode_files:
            raise RuntimeError(
                f"OrcaSlicer failed (rc={res.returncode}):\n{res.stdout}\n{res.stderr}"
            )

        sup_tag = f"_sup-{sup_mode}" if sup_mode in ("tree", "normal") else ""
        base_name = f"{stem}_{printer}_{mat_key}_{n_temp}C-{b_temp}C_{quality}mm{sup_tag}_{stamp}"
        target_gcode = out_dir / f"{base_name}.gcode"
        shutil.move(str(gcode_files[0]), str(target_gcode))
        try:
            thumb_hdr = build_gcode_thumbnail_header(work_stl)
            if thumb_hdr:
                target_gcode.write_text(thumb_hdr + target_gcode.read_text(encoding="utf-8", errors="ignore"), encoding="utf-8")
        except Exception:
            pass

        stats_files = list(slice_out.glob("*.statistics.json"))
        meta = {
            "id": base_name,
            "part": stem,
            "printer": printer,
            "quality": quality,
            "infill": int(infill),
            "infill_pattern": infill_pattern,
            "surface_pattern": surface_pattern,
            "walls": int(walls),
            "shell_layers": int(shell_layers) if shell_layers is not None else int(process_cfg.get("top_shell_layers", 4)),
            "speed": spd,
            "elephant_foot": float(elephant_foot),
            "supports": sup_mode,
            "support_angle": int(support_angle) if sup_mode in ("tree", "normal") else None,
            "adhesion": adhesion,
            "skirt_loops": int(skirt_loops) if adhesion == "skirt" else 0,
            "brim_width": float(brim_width) if adhesion == "brim" else 0.0,
            "material": mat_key,
            "nozzle_temp": n_temp,
            "bed_temp": b_temp,
            "ironing": ironing_mode,
            "rotate": [float(r) for r in rotate],
            "created_at": datetime.now(timezone.utc).isoformat(),
            "gcode": target_gcode.name,
            "duration_seconds": None,
            "duration_str": None,
            "filament_g": None,
            "filament_m": None,
            "layer_count": None,
        }
        if stats_files:
            raw = json.loads(stats_files[0].read_text(encoding="utf-8"))
            summary = raw.get("summary", {})
            sec = summary.get("time")
            if isinstance(sec, (int, float)):
                sec_i = int(round(sec))
                meta["duration_seconds"] = sec_i
                h, rem = divmod(sec_i, 3600)
                m, s = divmod(rem, 60)
                meta["duration_str"] = f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s"
            weight = summary.get("weight")
            if isinstance(weight, (int, float)):
                meta["filament_g"] = round(float(weight), 2)
            filaments = summary.get("filaments") or []
            if filaments and isinstance(filaments[0].get("length"), (int, float)):
                meta["filament_m"] = round(float(filaments[0]["length"]) / 1000.0, 2)
            meta["layer_count"] = summary.get("layer_count")

        meta_path = out_dir / f"{base_name}.slice.json"
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return meta


def main() -> None:
    parser = argparse.ArgumentParser(description="Slice a CAD project STL with OrcaSlicer")
    parser.add_argument("project", help="Project folder name under /projects")
    parser.add_argument("--part", help="STL stem name (default: all STLs in output/)")
    parser.add_argument("--printer", default="k1c", choices=list(PRINTERS))
    parser.add_argument("--quality", default="0.20", choices=list(QUALITIES))
    parser.add_argument("--infill", type=int, default=20)
    parser.add_argument("--walls", type=int, default=3)
    parser.add_argument("--supports", action="store_true")
    parser.add_argument("--adhesion", default="skirt", choices=["skirt", "brim", "none"])
    parser.add_argument("--skirt-loops", type=int, default=3)
    parser.add_argument("--brim-width", type=float, default=5.0)
    parser.add_argument("--rotate-x", type=float, default=0.0)
    parser.add_argument("--rotate-y", type=float, default=0.0)
    parser.add_argument("--rotate-z", type=float, default=0.0)
    args = parser.parse_args()

    out_dir = Path("/projects") / args.project / "output"
    stls = [out_dir / f"{args.part}.stl"] if args.part else sorted(out_dir.glob("*.stl"))
    for stl in stls:
        if not stl.exists():
            raise FileNotFoundError(stl)
        meta = slice_part(
            stl,
            printer=args.printer,
            quality=args.quality,
            infill=args.infill,
            walls=args.walls,
            supports=args.supports,
            adhesion=args.adhesion,
            skirt_loops=args.skirt_loops,
            brim_width=args.brim_width,
            rotate=(args.rotate_x, args.rotate_y, args.rotate_z),
        )
        print(json.dumps(meta))


if __name__ == "__main__":
    main()
