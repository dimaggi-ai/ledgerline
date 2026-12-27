# Reproducing the paper figures

[S] Use Python 3.12 with the optional [figure dependencies](../pyproject.toml).
From the repository root, install the environment once and then run the local checks.

```sh
python3 -m pip install '.[figures]'
python3 -m unittest paper.test_generate_figures
python3 paper/generate_figures.py --check
```

[S] The [renderer](generate_figures.py) uses the Agg backend, DejaVu Sans,
a fixed SVG identifier salt and a build timestamp of 2026-12-13 00:00 UTC.
That time identifies the rendering baseline. The model's parameter date is
2026-12-10. The model outputs are **SIMULATED**.

[S] To compare fresh renders byte for byte, use two empty directories on
the same environment. Font and compression libraries can vary between platforms.

```sh
a=$(mktemp -d)
b=$(mktemp -d)
python3 paper/generate_figures.py --output-dir "$a"
python3 paper/generate_figures.py --output-dir "$b"
diff -qr "$a" "$b"
```

[S] The [published figures](figures/) record Matplotlib 3.9.4 for figures 1–5
and 3.10.7 for figure 6. The default command retains equivalent published
assets. The `--check` option renders in a temporary directory and reports
missing, changed or extra figures without modifying the originals.

[S] The [comparison](generate_figures.py) requires exact JSON bytes, all
decoded PNG pixels including alpha, dimensions, mode and Pillow metadata
except the software tag. For SVG it normalizes the renderer and date,
generated marker and clip IDs with their references, collection names,
horizontal glyph translations and trailing spaces. All other SVG content
must match. The [regression tests](test_generate_figures.py) cover changed
labels, positions, references, pixels, resolution and metrics.

[J] A successful check supports figure reproducibility within these limits.
It does not establish a production performance claim.
