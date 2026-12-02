"""Pure-stdlib isometric shaded PNG thumbnail generator for binary/ASCII STLs."""

import base64
import math
from pathlib import Path
import struct
import zlib


def _read_stl_triangles(stl_path: Path) -> list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]]:
    data = stl_path.read_bytes()
    if len(data) >= 84:
        count = struct.unpack("<I", data[80:84])[0]
        if len(data) >= 84 + count * 50 and not (data.lstrip()[:5].lower() == b"solid" and len(data) != 84 + count * 50):
            tris = []
            off = 84
            for _ in range(count):
                vals = struct.unpack("<12fH", data[off : off + 50])
                off += 50
                tris.append(((vals[3], vals[4], vals[5]), (vals[6], vals[7], vals[8]), (vals[9], vals[10], vals[11])))
            return tris

    verts: list[tuple[float, float, float]] = []
    for line in data.decode("utf-8", errors="ignore").splitlines():
        parts = line.strip().split()
        if len(parts) == 4 and parts[0].lower() == "vertex":
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
    return [(verts[i], verts[i + 1], verts[i + 2]) for i in range(0, (len(verts) // 3) * 3, 3)]


def _encode_png_rgba(width: int, height: int, rgba: bytearray) -> bytes:
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        row_start = y * stride
        raw.extend(rgba[row_start : row_start + stride])

    def chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")


def _render_isometric_rgba(stl_path: Path, size: int = 300) -> bytearray | None:
    tris = _read_stl_triangles(stl_path)
    if not tris:
        return None

    # Isometric projection: yaw 45 deg, pitch ~35.26 deg
    c45 = math.sqrt(0.5)
    s35 = 1.0 / math.sqrt(3.0)
    c35 = math.sqrt(2.0 / 3.0)

    def proj(p: tuple[float, float, float]) -> tuple[float, float, float]:
        x1 = (p[0] - p[1]) * c45
        y1 = (p[0] + p[1]) * c45
        px = x1
        py = p[2] * c35 - y1 * s35
        pz = y1 * c35 + p[2] * s35
        return px, py, pz

    projected = []
    min_x = min_y = float("inf")
    max_x = max_y = float("-inf")
    for p0, p1, p2 in tris:
        q0, q1, q2 = proj(p0), proj(p1), proj(p2)
        ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        nlen = math.sqrt(nx * nx + ny * ny + nz * nz)
        if nlen > 0.0:
            # Directional light from top-front-right
            dot = (nx * 0.40 + ny * -0.50 + nz * 0.77) / nlen
            shade = max(0.28, min(1.0, 0.45 + 0.55 * abs(dot)))
        else:
            shade = 0.5
        for q in (q0, q1, q2):
            if q[0] < min_x: min_x = q[0]
            if q[0] > max_x: max_x = q[0]
            if q[1] < min_y: min_y = q[1]
            if q[1] > max_y: max_y = q[1]
        projected.append((q0, q1, q2, shade))

    span = max(max_x - min_x, max_y - min_y, 1e-6)
    pad = size * 0.12
    scale = (size - 2.0 * pad) / span
    cx = (min_x + max_x) * 0.5
    cy = (min_y + max_y) * 0.5
    half = size * 0.5

    rgba = bytearray(size * size * 4)
    zbuf = [float("-inf")] * (size * size)

    # Base color: teal/cyan (#14b8a6 -> 20, 184, 166)
    for q0, q1, q2, shade in projected:
        x0 = (q0[0] - cx) * scale + half
        y0 = half - (q0[1] - cy) * scale
        x1 = (q1[0] - cx) * scale + half
        y1 = half - (q1[1] - cy) * scale
        x2 = (q2[0] - cx) * scale + half
        y2 = half - (q2[1] - cy) * scale

        area = (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0)
        if abs(area) < 1e-4:
            continue
        inv_area = 1.0 / area

        bx0 = max(0, int(math.floor(min(x0, x1, x2))))
        bx1 = min(size - 1, int(math.ceil(max(x0, x1, x2))))
        by0 = max(0, int(math.floor(min(y0, y1, y2))))
        by1 = min(size - 1, int(math.ceil(max(y0, y1, y2))))

        r_col = int(20 * shade + 12 * shade)
        g_col = int(195 * shade)
        b_col = int(175 * shade)

        for py in range(by0, by1 + 1):
            yc = py + 0.5
            row_off = py * size
            for px in range(bx0, bx1 + 1):
                xc = px + 0.5
                w0 = ((x1 - xc) * (y2 - yc) - (y1 - yc) * (x2 - xc)) * inv_area
                w1 = ((x2 - xc) * (y0 - yc) - (y2 - yc) * (x0 - xc)) * inv_area
                w2 = 1.0 - w0 - w1
                if w0 >= -1e-4 and w1 >= -1e-4 and w2 >= -1e-4:
                    z = w0 * q0[2] + w1 * q1[2] + w2 * q2[2]
                    idx = row_off + px
                    if z > zbuf[idx]:
                        zbuf[idx] = z
                        p = idx * 4
                        rgba[p] = r_col
                        rgba[p + 1] = g_col
                        rgba[p + 2] = b_col
                        rgba[p + 3] = 255

    return rgba


def _downsample_rgba(src: bytearray, src_size: int, dst_size: int) -> bytearray:
    dst = bytearray(dst_size * dst_size * 4)
    ratio = src_size / dst_size
    for dy in range(dst_size):
        sy = min(src_size - 1, int((dy + 0.5) * ratio))
        for dx in range(dst_size):
            sx = min(src_size - 1, int((dx + 0.5) * ratio))
            sp = (sy * src_size + sx) * 4
            dp = (dy * dst_size + dx) * 4
            dst[dp : dp + 4] = src[sp : sp + 4]
    return dst


def build_gcode_thumbnail_header(stl_path: Path) -> str:
    """Render 32x32 and 300x300 PNG thumbnails and format Moonraker G-code header blocks."""
    rgba_300 = _render_isometric_rgba(stl_path, 300)
    if rgba_300 is None:
        return ""
    rgba_32 = _downsample_rgba(rgba_300, 300, 32)
    blocks: list[str] = []
    for sz, buf in ((32, rgba_32), (300, rgba_300)):
        png_bytes = _encode_png_rgba(sz, sz, buf)
        b64 = base64.b64encode(png_bytes).decode("ascii")
        lines = [f"; thumbnail begin {sz}x{sz} {len(b64)}"]
        for i in range(0, len(b64), 78):
            lines.append(f"; {b64[i : i + 78]}")
        lines.append("; thumbnail end")
        blocks.append("\n".join(lines))
    return "\n;\n".join(blocks) + "\n"
