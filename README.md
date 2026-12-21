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
the recipe's folder and prints extracted text from viewer nodes.
