"""CPU-only headless 4-view preview renderer using trimesh and matplotlib."""

from pathlib import Path
from typing import Iterable

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import numpy as np
import trimesh


_PALETTE = [
    (0.28, 0.56, 0.84),
    (0.88, 0.50, 0.24),
    (0.32, 0.72, 0.52),
    (0.75, 0.42, 0.78),
    (0.85, 0.72, 0.25),
    (0.35, 0.72, 0.82),
]

_VIEWS = [
    ("Isometrique", 30, -50),
    ("Face (X-Z)", 0, -90),
    ("Dessus (X-Y)", 90, -90),
    ("Cote (Y-Z)", 0, 0),
]


def _shade_faces(normals: np.ndarray, base_rgb: tuple[float, float, float]) -> np.ndarray:
    """Compute simple directional shading from face normals for clear 3D readability."""
    light = np.array([0.45, -0.55, 0.70])
    light = light / np.linalg.norm(light)
    intensity = 0.45 + 0.55 * np.clip(normals @ light, -1.0, 1.0) * 0.5 + 0.275
    intensity = np.clip(intensity, 0.30, 1.0)
    rgba = np.zeros((len(normals), 4), dtype=float)
    rgba[:, 0] = base_rgb[0] * intensity
    rgba[:, 1] = base_rgb[1] * intensity
    rgba[:, 2] = base_rgb[2] * intensity
    rgba[:, 3] = 1.0
    return rgba


def _plot_meshes_on_ax(ax, meshes: list[tuple[trimesh.Trimesh, tuple[float, float, float]]], bounds: np.ndarray, elev: float, azim: float, title: str) -> None:
    """Render meshes onto a 3D matplotlib axis with orthographic projection and equal scale."""
    for mesh, color in meshes:
        verts = mesh.vertices[mesh.faces]
        face_colors = _shade_faces(mesh.face_normals, color)
        poly = Poly3DCollection(
            verts,
            facecolors=face_colors,
            edgecolors=(0.12, 0.15, 0.18, 0.18),
            linewidths=0.25,
        )
        ax.add_collection3d(poly)

    bmin, bmax = bounds[0], bounds[1]
    center = (bmin + bmax) / 2.0
    span = float(np.max(bmax - bmin))
    half = max(span * 0.6, 1.0)

    ax.set_xlim(center[0] - half, center[0] + half)
    ax.set_ylim(center[1] - half, center[1] + half)
    ax.set_zlim(center[2] - half, center[2] + half)
    ax.set_box_aspect((1, 1, 1))
    ax.set_proj_type("ortho")
    ax.view_init(elev=elev, azim=azim)
    ax.set_xlabel("X (mm)", fontsize=8, labelpad=2)
    ax.set_ylabel("Y (mm)", fontsize=8, labelpad=2)
    ax.set_zlabel("Z (mm)", fontsize=8, labelpad=2)
    ax.tick_params(labelsize=7)
    ax.set_title(title, fontsize=10, fontweight="bold", pad=6)


def _render_figure(
    meshes: list[tuple[trimesh.Trimesh, tuple[float, float, float]]],
    title: str,
    subtitle: str,
    png_path: Path,
) -> Path:
    """Create a 2x2 multi-view PNG figure and save it to disk."""
    all_bounds = np.vstack([m.bounds for m, _ in meshes])
    combined_bounds = np.array([all_bounds.min(axis=0), all_bounds.max(axis=0)])

    fig = plt.figure(figsize=(12, 10), dpi=140, facecolor="#f8fafc")
    fig.suptitle(f"{title}\n{subtitle}", fontsize=11, fontweight="bold", y=0.98)

    for idx, (view_name, elev, azim) in enumerate(_VIEWS, start=1):
        ax = fig.add_subplot(2, 2, idx, projection="3d", facecolor="#ffffff")
        _plot_meshes_on_ax(ax, meshes, combined_bounds, elev, azim, view_name)

    plt.tight_layout(rect=[0, 0, 1, 0.93])
    png_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png_path, dpi=140)
    plt.close(fig)
    return png_path


def render_preview(stl_path: str | Path, png_path: str | Path, title: str | None = None) -> Path:
    """Render a 4-view PNG preview from a single STL file."""
    stl_file = Path(stl_path)
    out_file = Path(png_path)
    mesh = trimesh.load_mesh(stl_file, force="mesh")

    extents = mesh.extents
    vol_cm3 = abs(mesh.volume) / 1000.0
    watertight = "OK" if mesh.is_watertight else "WARNING (non-watertight)"
    subtitle = (
        f"BBox: {extents[0]:.2f} x {extents[1]:.2f} x {extents[2]:.2f} mm  |  "
        f"Volume: {vol_cm3:.2f} cm3  |  Watertight: {watertight}"
    )
    return _render_figure([(mesh, _PALETTE[0])], title or stl_file.stem, subtitle, out_file)


def render_assembly_preview(
    stl_paths: Iterable[tuple[str, str | Path]],
    png_path: str | Path,
    title: str,
) -> Path:
    """Render a 4-view PNG preview of a multi-part assembly with distinct part colors."""
    meshes: list[tuple[trimesh.Trimesh, tuple[float, float, float]]] = []
    for idx, (_, path) in enumerate(stl_paths):
        mesh = trimesh.load_mesh(Path(path), force="mesh")
        meshes.append((mesh, _PALETTE[idx % len(_PALETTE)]))

    all_bounds = np.vstack([m.bounds for m, _ in meshes])
    extents = all_bounds.max(axis=0) - all_bounds.min(axis=0)
    subtitle = f"Assemblage ({len(meshes)} pieces)  |  BBox: {extents[0]:.2f} x {extents[1]:.2f} x {extents[2]:.2f} mm"
    return _render_figure(meshes, title, subtitle, Path(png_path))
