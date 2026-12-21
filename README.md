# Interact

Interact is a small, standard-library-only Python package for loading, saving,
and validating version 1 `.interact` graph recipes. This slice validates graph
structure only; it never executes nodes or opens referenced files.

## Setup

On Windows, from the project directory:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m pytest
```

## Validate a recipe

```powershell
python -m interact validate examples\valid.interact
```

Exit codes are `0` for a valid graph, `1` for an invalid graph, and `2` when
the file cannot be read or its contents are not valid JSON.
