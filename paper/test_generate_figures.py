"""Offline tests for the optional figure renderer and its drift boundary."""

from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from paper import generate_figures as figures


class FigureReproduction(unittest.TestCase):
    def test_fixed_build_time_and_vector_ids(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            outputs = []
            for day in ("1", "2000000000"):
                dest = Path(tmp) / day
                dest.mkdir()
                with patch.object(figures, "FIG_DIR", dest), patch.dict(os.environ, SOURCE_DATE_EPOCH=day):
                    fig, ax = figures.plt.subplots()
                    ax.plot([0, 1], [1, 0], marker="o")
                    figures._save(fig, "example")
                outputs.append({f.suffix: f.read_bytes() for f in dest.iterdir()})
            self.assertEqual(outputs[0], outputs[1])
            self.assertIn(b"2026-12-13T00:00:00+00:00", outputs[0][".svg"])

    def test_vector_reference_position_and_label_changes_are_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = Path(tmp, "a.svg")
            other = Path(tmp, "b.svg")
            svg = ('<svg><path id="m1234567890"/><path id="m1111111111"/>'
                   '<use xlink:href="#m1234567890" x="2"/><text>42</text></svg>')
            original.write_text(svg)
            same = svg.replace("m1234567890", "m2222222222").replace('x="2"', 'transform="translate(2 0)"')
            other.write_text(same)
            self.assertTrue(figures._same_artifact(original, other))
            for edit in (same.replace("#m2222222222", "#m1111111111"), same.replace("(2 0)", "(2 1)"),
                         same.replace(">42<", ">43<")):
                other.write_text(edit)
                self.assertFalse(figures._same_artifact(original, other))

    def test_pixel_and_resolution_changes_are_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp, "a.png"), Path(tmp, "b.png")
            pixel = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
            pixel.save(a, dpi=(300, 300))
            pixel.save(b, dpi=(72, 72))
            self.assertFalse(figures._same_artifact(a, b))
            pixel.putpixel((0, 0), (1, 0, 0, 0))
            pixel.save(b, dpi=(300, 300))
            self.assertFalse(figures._same_artifact(a, b))

    def test_check_refuses_drift_and_never_repairs_the_target(self):
        def render():
            for number in range(6):
                path = figures.FIG_DIR / f"f{number}"
                path.with_suffix(".svg").write_text("<svg/>")
                Image.new("RGBA", (1, 1)).save(path.with_suffix(".png"))
            (figures.FIG_DIR / "paper_metrics.json").write_text("{}")

        with tempfile.TemporaryDirectory() as tmp, patch.object(figures, "FIG_DIR", Path(tmp)), \
                patch.object(figures, "_render", render), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            render()
            self.assertEqual(figures.main(["--check"]), 0)
            metrics = Path(tmp, "paper_metrics.json")
            metrics.write_text('{"drift": true}')
            self.assertEqual(figures.main(["--check"]), 1)
            self.assertEqual(metrics.read_text(), '{"drift": true}')
            metrics.write_text("{}")
            self.assertEqual(figures.main(["--check"]), 0)
