"""Tests unitaires de configuration pour slicer/slice.py."""

import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "slicer"))


class TestSlicerConfig(unittest.TestCase):
    def test_load_custom_printers_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "printers.json"
            cfg.write_text(
                json.dumps(
                    {
                        "printers": [
                            {
                                "id": "custom_one",
                                "name": "Custom Printer",
                                "profile": "k1c.json",
                                "accelerations": {
                                    "default": 5000,
                                    "outer_wall": 2500,
                                    "inner_wall": 4000,
                                    "travel": 6000,
                                },
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"PRINTERS_CONFIG": str(cfg)}):
                import slice as slice_mod
                importlib.reload(slice_mod)
                self.assertIn("custom_one", slice_mod.PRINTERS)
                self.assertEqual(slice_mod.PRINTER_ACCELS["custom_one"]["default"], 5000)
                self.assertEqual(slice_mod.PRINTER_ACCELS["custom_one"]["travel"], 6000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
