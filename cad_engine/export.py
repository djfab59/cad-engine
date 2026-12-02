"""Export helpers for build123d parts and assemblies."""

from pathlib import Path
from typing import Mapping

from build123d import Compound, Part, export_step, export_stl
import trimesh

from .render import render_assembly_preview, render_preview


def _to_solid(obj):
    """Extract the underlying Shape/Compound from a BuildPart context or Part."""
    return obj.part if hasattr(obj, "part") else obj


def export_part(
    part: Part | Compound | object,
    name: str,
    output_dir: str | Path = "output",
    render: bool = True,
    stl_tolerance: float = 0.01,
    stl_angular_tolerance: float = 0.1,
) -> dict[str, Path]:
    """Validate and export a single part to .step, .stl, and _preview.png."""
    solid = _to_solid(part)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    step_path = out / f"{name}.step"
    stl_path = out / f"{name}.stl"
    png_path = out / f"{name}_preview.png"

    if hasattr(solid, "is_valid"):
        valid = solid.is_valid() if callable(solid.is_valid) else solid.is_valid
        if not valid:
            raise ValueError(f"Invalid B-Rep solid for part '{name}'.")

    export_step(solid, str(step_path))
    export_stl(
        solid,
        str(stl_path),
        tolerance=stl_tolerance,
        angular_tolerance=stl_angular_tolerance,
    )

    mesh = trimesh.load_mesh(stl_path, force="mesh")
    ext = mesh.extents
    print(
        f"[export_part] {name}: "
        f"BBox={ext[0]:.2f}x{ext[1]:.2f}x{ext[2]:.2f} mm | "
        f"Vol={abs(mesh.volume)/1000:.2f} cm3 | "
        f"Watertight={mesh.is_watertight} | "
        f"Bodies={len(mesh.split(only_watertight=False))}"
    )

    result = {"step": step_path, "stl": stl_path}
    if render:
        render_preview(stl_path, png_path, title=name)
        result["preview"] = png_path
    return result


def export_assembly(
    parts: Mapping[str, Part | Compound | object],
    assembly_name: str,
    output_dir: str | Path = "output",
) -> dict[str, Path]:
    """Export each sub-part individually and render a combined assembly preview."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    stl_items: list[tuple[str, Path]] = []
    for part_name, part_obj in parts.items():
        exported = export_part(part_obj, part_name, output_dir=out, render=True)
        stl_items.append((part_name, exported["stl"]))

    asm_png = out / f"{assembly_name}_assembly_preview.png"
    render_assembly_preview(stl_items, asm_png, title=f"Assembly: {assembly_name}")
    print(f"[export_assembly] {assembly_name}: preview -> {asm_png}")
    return {"assembly_preview": asm_png}
