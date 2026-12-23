"""Benchmark Interact CLI commands using a deterministic, temporary PDF."""

from __future__ import annotations

import argparse
from importlib.metadata import version
import json
import os
from pathlib import Path
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

import psutil
from PIL import Image, ImageDraw
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas


PAGE_COUNT = 300
IMAGE_COUNT = 50
IMAGE_SIZE = (1600, 1200)
TRIAL_COUNT = 3
READY_MARKER = "__INTERACT_BENCH_READY__"
RESULT_MARKER = "__INTERACT_BENCH_RESULT__"

_WORKER = r"""
import json
import sys
import time

import PIL
import pypdfium2
import interact.cli as cli
import interact.export as export
import interact.hashing as hashing
import interact.library as library
import interact.manifest as manifest
import interact.nodes.pdf_source as pdf_source

print("__INTERACT_BENCH_READY__", flush=True)

hash_seconds = 0.0
png_seconds = 0.0
node_timings = []

def timed_hash(data):
    global hash_seconds
    before = time.perf_counter()
    try:
        return original_hash(data)
    finally:
        hash_seconds += time.perf_counter() - before

original_hash = hashing.sha256_bytes
hashing.sha256_bytes = timed_hash
library.sha256_bytes = timed_hash
manifest.sha256_bytes = timed_hash
pdf_source.sha256_bytes = timed_hash

original_run_graph = cli.run_graph
def timed_run_graph(*args, **kwargs):
    result = original_run_graph(*args, **kwargs)
    node_timings.extend(result["timings_ms"])
    return result
cli.run_graph = timed_run_graph

original_export_images = export._export_pdf_images
def timed_export_images(*args, **kwargs):
    global png_seconds
    before = time.perf_counter()
    try:
        return original_export_images(*args, **kwargs)
    finally:
        png_seconds += time.perf_counter() - before
export._export_pdf_images = timed_export_images

command_started = time.perf_counter()
return_code = cli.main(json.loads(sys.argv[1]))
command_seconds = time.perf_counter() - command_started
print("__INTERACT_BENCH_RESULT__" + json.dumps({
    "return_code": return_code,
    "command_seconds": command_seconds,
    "hash_seconds": hash_seconds,
    "png_seconds": png_seconds,
    "node_timings": node_timings,
}), file=sys.stderr, flush=True)
"""


def _draw_detailed_image(path: Path, seed: int) -> None:
    width, height = IMAGE_SIZE
    image = Image.new("RGB", IMAGE_SIZE)
    draw = ImageDraw.Draw(image)
    for y in range(height):
        red = (y * 17 + seed * 13) % 256
        green = (y * 29 + seed * 7) % 256
        blue = (y * 43 + seed * 3) % 256
        draw.line((0, y, width, y), fill=(red, green, blue))

    generator = random.Random(seed)
    for index in range(7000):
        x1 = generator.randrange(width)
        y1 = generator.randrange(height)
        x2 = max(0, min(width - 1, x1 + generator.randrange(-180, 181)))
        y2 = max(0, min(height - 1, y1 + generator.randrange(-140, 141)))
        color = tuple(generator.randrange(256) for _ in range(3))
        if index % 4:
            draw.line((x1, y1, x2, y2), fill=color, width=generator.randrange(1, 5))
        else:
            radius = generator.randrange(4, 36)
            draw.ellipse(
                (x1 - radius, y1 - radius, x1 + radius, y1 + radius),
                outline=color,
                width=generator.randrange(1, 4),
            )
    image.save(path, format="JPEG", quality=91, optimize=False)
    image.close()


def _generate_pdf(path: Path, work_dir: Path) -> None:
    image_paths = []
    for index in range(IMAGE_COUNT):
        image_path = work_dir / f"image-{index:02}.jpg"
        _draw_detailed_image(image_path, seed=8675309 + index)
        image_paths.append(image_path)

    document = canvas.Canvas(
        str(path),
        pagesize=(612, 792),
        pageCompression=1,
        invariant=1,
    )
    for page_number in range(1, PAGE_COUNT + 1):
        document.setFont("Helvetica", 11)
        document.drawString(
            48,
            748,
            f"Interact deterministic benchmark - page {page_number:03}",
        )
        document.drawString(
            48,
            728,
            f"Text extraction sample {page_number:03}: repeatable benchmark text.",
        )
        if page_number <= IMAGE_COUNT:
            document.drawImage(
                ImageReader(str(image_paths[page_number - 1])),
                56,
                150,
                width=500,
                height=375,
            )
        document.showPage()
    document.save()


def _source_node(pdf_path: Path) -> dict[str, Any]:
    return {
        "id": "source",
        "type": "pdf_source",
        "type_version": 1,
        "name": "PDF source",
        "params": {"path": str(pdf_path.resolve()), "sha256": None},
    }


def _recipe_data(pdf_path: Path, branch: str) -> dict[str, Any]:
    source = _source_node(pdf_path)
    if branch == "text":
        nodes = [
            source,
            {
                "id": "text",
                "type": "extract_text",
                "type_version": 1,
                "name": "Extract text",
                "params": {},
            },
            {
                "id": "viewer",
                "type": "viewer",
                "type_version": 1,
                "name": "Viewer",
                "params": {},
            },
        ]
        links = [
            {
                "from": {"node": "source", "port": "document"},
                "to": {"node": "text", "port": "document"},
            },
            {
                "from": {"node": "text", "port": "text"},
                "to": {"node": "viewer", "port": "content"},
            },
        ]
    elif branch == "image":
        nodes = [
            source,
            {
                "id": "images",
                "type": "extract_images",
                "type_version": 1,
                "name": "Extract images",
                "params": {},
            },
            {
                "id": "gallery",
                "type": "gallery",
                "type_version": 1,
                "name": "Gallery",
                "params": {},
            },
        ]
        links = [
            {
                "from": {"node": "source", "port": "document"},
                "to": {"node": "images", "port": "document"},
            },
            {
                "from": {"node": "images", "port": "images"},
                "to": {"node": "gallery", "port": "images"},
            },
        ]
    else:
        nodes = [
            source,
            {
                "id": "text",
                "type": "extract_text",
                "type_version": 1,
                "name": "Extract text",
                "params": {},
            },
            {
                "id": "viewer",
                "type": "viewer",
                "type_version": 1,
                "name": "Viewer",
                "params": {},
            },
            {
                "id": "images",
                "type": "extract_images",
                "type_version": 1,
                "name": "Extract images",
                "params": {},
            },
            {
                "id": "gallery",
                "type": "gallery",
                "type_version": 1,
                "name": "Gallery",
                "params": {},
            },
        ]
        links = [
            {
                "from": {"node": "source", "port": "document"},
                "to": {"node": "text", "port": "document"},
            },
            {
                "from": {"node": "text", "port": "text"},
                "to": {"node": "viewer", "port": "content"},
            },
            {
                "from": {"node": "source", "port": "document"},
                "to": {"node": "images", "port": "document"},
            },
            {
                "from": {"node": "images", "port": "images"},
                "to": {"node": "gallery", "port": "images"},
            },
        ]
    return {"format_version": 1, "nodes": nodes, "links": links}


def _write_recipe(path: Path, pdf_path: Path, branch: str) -> None:
    path.write_text(
        json.dumps(_recipe_data(pdf_path, branch), ensure_ascii=False),
        encoding="utf-8",
    )


def _sample_process(
    command_args: list[str],
    interact_home: Path,
    root: Path,
) -> dict[str, Any]:
    environment = os.environ.copy()
    environment["INTERACT_HOME"] = str(interact_home)
    source_path = str(root / "src")
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, (source_path, environment.get("PYTHONPATH")))
    )
    launched_at = time.perf_counter()
    process = subprocess.Popen(
        [sys.executable, "-c", _WORKER, json.dumps(command_args)],
        cwd=root,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    peak_rss = 0
    sampling_errors = []
    finished = threading.Event()

    def sample_memory() -> None:
        nonlocal peak_rss
        try:
            launched_process = psutil.Process(process.pid)
        except psutil.NoSuchProcess:
            return
        except psutil.AccessDenied as error:
            sampling_errors.append(str(error))
            return
        while not finished.is_set():
            try:
                processes = [
                    launched_process,
                    *launched_process.children(recursive=True),
                ]
            except psutil.NoSuchProcess:
                break
            except psutil.AccessDenied as error:
                sampling_errors.append(str(error))
                break

            total_rss = 0
            for sampled_process in processes:
                try:
                    total_rss += sampled_process.memory_info().rss
                except psutil.NoSuchProcess:
                    continue
                except psutil.AccessDenied as error:
                    sampling_errors.append(str(error))
                    return
            peak_rss = max(peak_rss, total_rss)
            finished.wait(0.005)

    sampler = threading.Thread(target=sample_memory, daemon=True)
    sampler.start()
    marker = process.stdout.readline()
    ready_seconds = time.perf_counter() - launched_at
    stdout, stderr = process.communicate()
    finished.set()
    sampler.join()
    if sampling_errors:
        raise RuntimeError(f"Cannot sample process memory: {sampling_errors[0]}")
    if peak_rss == 0:
        raise RuntimeError("No process RSS samples were collected")
    if marker.rstrip("\r\n") != READY_MARKER:
        raise RuntimeError(
            f"Benchmark worker did not become ready (exit {process.returncode}):\n"
            f"{marker}{stdout}{stderr}"
        )

    result_line = None
    remaining_stderr = []
    for line in stderr.splitlines():
        if line.startswith(RESULT_MARKER):
            result_line = line[len(RESULT_MARKER) :]
        else:
            remaining_stderr.append(line)
    if process.returncode != 0 or result_line is None:
        raise RuntimeError(
            f"Benchmark command failed (exit {process.returncode}):\n"
            f"{stdout}{os.linesep.join(remaining_stderr)}"
        )
    result = json.loads(result_line)
    if result["return_code"] != 0:
        raise RuntimeError(
            f"Interact command returned {result['return_code']}:\n"
            f"{stdout}{os.linesep.join(remaining_stderr)}"
        )
    result["startup_import_seconds"] = ready_seconds
    result["wall_seconds"] = time.perf_counter() - launched_at
    result["peak_rss_bytes"] = peak_rss
    return result


def _median(results: list[dict[str, Any]], field: str) -> float:
    return statistics.median(result[field] for result in results)


def _format_seconds(value: float) -> str:
    return f"{value:.3f} s"


def _format_memory(value: float) -> str:
    return f"{value / (1024 * 1024):.0f} MiB"


def _format_nodes(results: list[dict[str, Any]]) -> str:
    per_node: dict[str, list[float]] = {}
    for result in results:
        for node_id, elapsed_ms in result["node_timings"]:
            per_node.setdefault(node_id, []).append(elapsed_ms)
    if not per_node:
        return "none"
    return ", ".join(
        f"{node_id} {statistics.median(samples):.2f} ms"
        for node_id, samples in per_node.items()
    )


def _print_table(
    measurements: dict[str, list[dict[str, Any]]],
    versions: dict[str, str],
) -> None:
    headers = [
        "Command",
        "Python",
        "pypdfium2",
        "Pillow",
        "Median wall",
        "Startup + imports",
        "File hashing",
        "PNG render + encode",
        "Peak RSS",
        "Per-node median",
    ]
    rows = []
    for command, results in measurements.items():
        rows.append(
            [
                command,
                versions["python"],
                versions["pypdfium2"],
                versions["pillow"],
                _format_seconds(
                    _median(results, "wall_seconds")
                ),
                _format_seconds(_median(results, "startup_import_seconds")),
                _format_seconds(_median(results, "hash_seconds")),
                _format_seconds(_median(results, "png_seconds")),
                _format_memory(_median(results, "peak_rss_bytes")),
                _format_nodes(results),
            ]
        )
    widths = [
        max(len(headers[index]), *(len(row[index]) for row in rows))
        for index in range(len(headers))
    ]
    print(" | ".join(value.ljust(widths[index]) for index, value in enumerate(headers)))
    print("-+-".join("-" * width for width in widths))
    for row in rows:
        print(" | ".join(value.ljust(widths[index]) for index, value in enumerate(row)))


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Benchmark validate, import, run, and export in fresh Python processes."
        )
    )
    parser.add_argument(
        "pdf",
        nargs="?",
        type=Path,
        help="use this PDF instead of generating the deterministic benchmark PDF",
    )
    arguments = parser.parse_args()
    root = Path(__file__).resolve().parents[1]

    with tempfile.TemporaryDirectory(prefix="interact-bench-") as temporary:
        work_dir = Path(temporary)
        pdf_path = (
            arguments.pdf.expanduser().resolve()
            if arguments.pdf is not None
            else work_dir / "benchmark.pdf"
        )
        if arguments.pdf is None:
            _generate_pdf(pdf_path, work_dir)
        elif not pdf_path.is_file():
            parser.error(f"PDF does not exist or is not a file: {pdf_path}")

        recipes = {
            "text": work_dir / "text.interact",
            "image": work_dir / "image.interact",
            "both": work_dir / "both.interact",
        }
        for branch, recipe_path in recipes.items():
            _write_recipe(recipe_path, pdf_path, branch)

        commands = [
            ("validate", ["validate", str(recipes["text"])]),
            ("import", ["import", str(pdf_path)]),
            ("run (text)", ["run", str(recipes["text"])]),
            ("run (image)", ["run", str(recipes["image"])]),
            (
                "export (both)",
                [
                    "export",
                    str(recipes["both"]),
                    "--out",
                    str(work_dir / "exported"),
                ],
            ),
            (
                "export (warm)",
                [
                    "export",
                    str(recipes["both"]),
                    "--out",
                    str(work_dir / "warm-export"),
                ],
            ),
        ]
        measurements: dict[str, list[dict[str, Any]]] = {}
        for command_index, (name, command_args) in enumerate(commands):
            measurements[name] = []
            for trial in range(TRIAL_COUNT):
                home = work_dir / f"home-{command_index}-{trial}"
                home.mkdir()
                if name == "export (warm)":
                    warmup_output = work_dir / f"warmup-export-{trial}"
                    warm_output = work_dir / f"warm-export-{trial}"
                    warmup_args = [
                        "export",
                        str(recipes["both"]),
                        "--out",
                        str(warmup_output),
                    ]
                    warm_args = [
                        "export",
                        str(recipes["both"]),
                        "--out",
                        str(warm_output),
                    ]
                    try:
                        _sample_process(warmup_args, home, root)
                        measurements[name].append(
                            _sample_process(warm_args, home, root)
                        )
                    finally:
                        for output_dir in (warmup_output, warm_output):
                            if output_dir.exists():
                                shutil.rmtree(output_dir)
                        shutil.rmtree(home)
                    continue
                output = (
                    work_dir / f"exported-{trial}"
                    if name == "export (both)"
                    else None
                )
                trial_args = command_args
                if output is not None:
                    trial_args = [
                        "export",
                        str(recipes["both"]),
                        "--out",
                        str(output),
                    ]
                try:
                    measurements[name].append(
                        _sample_process(trial_args, home, root)
                    )
                finally:
                    if output is not None and output.exists():
                        shutil.rmtree(output)
                    shutil.rmtree(home)

        versions = {
            "python": sys.version.split()[0],
            "pypdfium2": version("pypdfium2"),
            "pillow": version("Pillow"),
        }
        pdf_size_mib = pdf_path.stat().st_size / (1024 * 1024)
        print(f"PDF size (MiB): {pdf_size_mib:.3f}")
        print(f"Python executable: {sys.executable}")
        _print_table(measurements, versions)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
