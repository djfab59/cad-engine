"""Standard 3D-printing tolerances, heat-set inserts, and metric fasteners (mm)."""

# Fit tolerances for FDM 3D printing (typical 0.4 mm nozzle)
TOLERANCE_SLIP = 0.20   # Sliding / easy assembly fit
TOLERANCE_SNUG = 0.10   # Snug / light friction fit
TOLERANCE_PRESS = 0.05  # Tight press fit

# Brass heat-set inserts (Ruthex / CNC Kitchen standard dimensions)
INSERT_M2 = {"hole_dia": 3.2, "depth": 4.5}
INSERT_M3 = {"hole_dia": 4.0, "depth": 6.0}
INSERT_M4 = {"hole_dia": 5.6, "depth": 8.5}
INSERT_M5 = {"hole_dia": 6.4, "depth": 10.0}

# Metric screw clearance & socket head cap screw (SHCS / CHC) dimensions
SCREW_M2 = {
    "clearance_close": 2.2,
    "clearance_normal": 2.4,
    "head_dia": 4.0,
    "head_height": 2.0,
}
SCREW_M3 = {
    "clearance_close": 3.2,
    "clearance_normal": 3.4,
    "head_dia": 5.7,
    "head_height": 3.0,
}
SCREW_M4 = {
    "clearance_close": 4.3,
    "clearance_normal": 4.5,
    "head_dia": 7.2,
    "head_height": 4.0,
}
SCREW_M5 = {
    "clearance_close": 5.3,
    "clearance_normal": 5.5,
    "head_dia": 8.7,
    "head_height": 5.0,
}
