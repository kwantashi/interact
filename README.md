# Interact

Interact loads, validates, and runs version 1 `.interact` graph recipes. Its
PDF source node reads source bytes without modifying the source file.

## Setup

On Windows, from the project directory:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m pytest
```

## Validate and run a recipe

```powershell
python -m interact validate examples\valid.interact
python -m interact pin examples\valid.interact
python -m interact run examples\valid.interact --timing
```

`validate` checks the recipe without importing PDFium. `pin` stores each source
file's current SHA-256 in the recipe. `run` resolves relative source paths from
the recipe's folder and prints extracted text from viewer nodes. It reports
gallery image references in page and PDF object order without decoding them.
Image and text branches are independent: a text extraction failure does not
prevent a connected gallery branch from running.

Use `export` to write viewer text and gallery images without overwriting files:

```powershell
python -m interact export examples\valid.interact --out output
```

Exports use deterministic `viewer-NNN.txt` and `image-NNNN.png` filenames.
Images are decoded only during export; alpha masks are preserved.

## Managed library

The library defaults to `~\Interact` on Windows. Set `INTERACT_HOME` or pass
`--home <dir>` to choose another location; a command-line `--home` takes
precedence over the environment variable.

```powershell
python -m interact import path\to\file.pdf
python -m interact list
python -m interact info <entry-id>
python -m interact status
python -m interact new <entry-id> path\to\recipe.interact
python -m interact new <entry-id> path\to\images.interact --images
python -m interact run path\to\recipe.interact
python -m interact remove <entry-id>
```

Imports retain a managed copy and cache metadata-only PDF manifests under the
library home. `status` compares origins with their import-time baseline without
changing that baseline. `new` creates a `library_source` recipe and refuses to
overwrite an existing recipe.
