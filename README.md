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

## Desktop app

Install the optional UI dependency and launch the app:

```powershell
python -m pip install -e ".[ui]"
interact-ui
```

The desktop app can open and save `.interact` graphs, edit nodes, use **Run** to
execute complete eligible nodes, and use **Run to here** to execute a selected
node and its upstream dependencies. **Cancel** stops an active run or
thumbnail rendering. Previews include extracted text and image thumbnails.
**Export...** writes complete Viewer and Gallery results into a new export
subfolder, with text saved as `.txt` or `.md`.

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

`run_graph` accepts an optional `on_event` callback. It is called synchronously
on the calling thread with one of these event shapes:

```python
{"type": "node_started", "node_id": str}
{"type": "node_finished", "node_id": str}
{"type": "node_failed", "node_id": str, "kind": str, "message": str}
{"type": "node_skipped", "node_id": str}
{"type": "node_cancelled", "node_id": str}
```

Exceptions raised by the callback propagate. The result's `node_outputs` maps
successful node IDs to output-port names and values; failed, skipped, and
cancelled nodes are omitted, and successful nodes without output ports have
`{}`.

Pass a `threading.Event` as `cancel` to stop before the next node starts. A
running node finishes; remaining nodes emit `node_cancelled`. The result's
`cancelled` is true only when cancellation prevented a node from running.

The output values have these shapes:

- `Text` is a `str`.
- `Image` is a list of references shaped as
  `{"source_sha256": str, "page_number": int, "index_on_page": int,
  "pixel_size": {"width": int, "height": int}}`. `extract_images` and `pick`
  produce this value.
- A PDF `Document` from `pdf_source` is
  `{"data": bytes, "sha256": str, "path": str}`. A library `Document` from
  `library_source` is
  `{"data": bytes, "sha256": str, "entry_id": str, "filename": str}`.
- A `Document` from `group` is
  `{"kind": "image_group", "images": list[Image]}`.

`extract_text` and `merge` produce `Text`; `viewer` and `gallery` have no
output ports.

`export_result` also accepts a `threading.Event` as `cancel`. It checks before
each image and immediately before commit. Cancellation raises
`ExportCancelled`, leaves staged output uncommitted, and waits for submitted
image workers to finish. Export does not emit progress events or produce
thumbnails.

For UI previews, `interact.thumbnails.render_thumbnails(references,
source_documents, on_thumbnail, max_size=256, cache_home=None, cancel=None)`
renders PNG thumbnails synchronously on the calling thread. It calls
`on_thumbnail(position_in_list, png_bytes)` for each reference, preserves
orientation and transforms from export, keeps the aspect ratio, and never
upscales. It returns `False` when cancelled and `True` on completion. Entries
are cached under kind `thumb` and share the non-PNG cache eviction priority.

Recipes may include optional node-editor layout metadata without changing
`format_version`:

```json
{
  "ui": {
    "nodes": {
      "source": {"pos": [100, 200]}
    }
  }
}
```

Each position is a pair of finite numbers. Layout metadata is preserved by
loading, saving, and `pin`, and does not affect graph execution or cache keys.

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

## Result cache

Interact caches extracted text and exported PNGs under `~\Interact\cache` by
default. The cache is safe to delete and includes PDF metadata manifests.
`INTERACT_CACHE_MAX_MB` sets the cache size limit in MiB and defaults to
`2048`. Setting it to `0` disables cache reads and writes; the next
cache-using command removes existing entries at completion. When over the
limit, PNG entries are evicted before other cache entries, least-recently-used
first.

```powershell
python -m interact cache status
python -m interact cache clear
```

Clearing the cache does not remove library files or exports.

## Pick, group, and merge

`pick` selects 1-based image indexes in the order listed by its `items`
parameter. `group` optionally reorders its input image references and exposes
them as a document for further image extraction or export. `merge` joins all
linked text inputs in recipe link order, using a blank line by default or its
optional `separator` parameter.

Example recipes are `examples\pick_group.interact` and
`examples\merge.interact`; the image example uses `examples\images.pdf`.
