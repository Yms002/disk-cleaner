#!/usr/bin/env python3
"""
plate_rename.py — Renombra las fotos de matrículas con la matrícula que aparece en cada una.

Dos pasos, como phone_import.py:
  python plate_rename.py CARPETA [--output PLAN.xlsx]   lee las fotos (solo lectura) y escribe el plan
  python plate_rename.py --execute PLAN.xlsx            renombra las filas con new_name tras revisarlo

La lectura es local con fast-alpr (pip install "fast-alpr[onnx]" openpyxl). Solo cuenta la matrícula
principal de cada foto. Al revisar el plan, solo cuenta la columna new_name (corregir plate no tiene efecto):
vaciarla deja la foto como está. Nunca se borra ni se sobrescribe nada: si el nombre nuevo ya existe, la fila se salta.
"""

import argparse
import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from typing import TYPE_CHECKING

from openpyxl import Workbook, load_workbook

from cleaner import ask
from phone_import import safe_name

if TYPE_CHECKING:
    from fast_alpr import ALPR

PHOTO_EXTENSIONS = {".jpg", ".jpeg"}
DETECTOR_MODEL = "yolo-v9-t-384-license-plate-end2end"
OCR_MODEL = "cct-xs-v1-global-model"
MIN_DET_CONF = 0.7
MIN_OCR_CONF = 0.9
MODERN_PLATE = re.compile(r"^\d{4}[BCDFGHJKLMNPRSTVWXYZ]{3}$")
# Provincial (1971-2000): province + 4 digits + 1-2 letters. Requiring the letters avoids false hits like "B0000"
PROVINCIAL_PLATE = re.compile(r"^[A-Z]{1,2}\d{4}[A-Z]{1,2}$")
RENAMED_STEM = re.compile(r"^(\d{4}[A-Z]{3}|[A-Z]{1,2}\d{4}[A-Z]{1,2})(_\d+)?$")
NAME_DATE = re.compile(r"(\d{8})(?:[_-](\d{6}))?")
UNDATED = "99999999"
PLAN_PREFIX = "plate_plan_"
PLAN_SHEET = "plan"

OK = "OK"
REVIEW = "REVISAR"
UNREADABLE = "SIN_LEER"
PLAN_FIELDS = ["status", "current_name", "new_name", "plate", "det_conf", "ocr_conf", "note", "path"]


@dataclass(frozen=True)
class PlateRead:
    path: Path
    status: str
    plate: str = ""
    det_conf: float | None = None
    ocr_conf: float | None = None
    note: str = ""
    new_name: str = ""


# ---------------------------------------------------------------------------
# Lectura (solo lectura en el disco)
# ---------------------------------------------------------------------------

def _date_key(path: Path) -> tuple[str, str, str]:
    """Sort key from the date/time in camera or WhatsApp file names; undated names go last."""
    m = NAME_DATE.search(path.stem)
    return (m.group(1), m.group(2) or "", path.name) if m else (UNDATED, "", path.name)


def list_photos(folder: Path) -> list[Path]:
    """Return the photos of folder (not recursive) not yet named after a plate, oldest first."""
    photos = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in PHOTO_EXTENSIONS
              and not RENAMED_STEM.match(p.stem)]
    return sorted(photos, key=_date_key)


def _clean(text: str) -> str:
    return text.replace("_", "").replace(" ", "").upper()


def is_plate(text: str) -> bool:
    return bool(MODERN_PLATE.match(text) or PROVINCIAL_PLATE.match(text))


def _ocr_conf(result) -> float:
    """fast-alpr gives one confidence or one per character; average the latter."""
    conf = result.ocr.confidence
    return sum(conf) / len(conf) if isinstance(conf, list) else float(conf)


def _area(result) -> int:
    box = result.detection.bounding_box
    return (box.x2 - box.x1) * (box.y2 - box.y1)


def read_plate(alpr: "ALPR", path: Path) -> PlateRead:
    """Read the main plate of one photo: the largest detection whose text is a valid Spanish plate."""
    import cv2  # heavy deps are imported lazily so --execute works without them
    import numpy as np

    image = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)  # imread fails on non-ASCII paths
    if image is None:
        return PlateRead(path, UNREADABLE, note="no se puede abrir la imagen")
    results = sorted((r for r in alpr.predict(image) if r.ocr), key=_area, reverse=True)
    valid = [r for r in results if is_plate(_clean(r.ocr.text))]
    if not valid:
        note = f"lectura no válida: {_clean(results[0].ocr.text)}" if results else "sin detección"
        return PlateRead(path, UNREADABLE, note=note)
    main = valid[0]
    det, ocr = main.detection.confidence, _ocr_conf(main)
    status = OK if det >= MIN_DET_CONF and ocr >= MIN_OCR_CONF else REVIEW
    note = ""
    if main is not results[0]:
        # the biggest plate is usually the one photographed; if it was misread we may have picked a background one
        status, note = REVIEW, f"la placa más grande no es válida: {_clean(results[0].ocr.text)}"
    return PlateRead(path, status, _clean(main.ocr.text), round(det, 2), round(ocr, 2), note)


def assign_names(reads: list[PlateRead], folder: Path) -> list[PlateRead]:
    """Give each read plate a free file name; repeated plates get _2, _3... in date order."""
    taken = {p.stem.lower() for p in folder.iterdir()}  # stems, so 1234BCD.jpg and 1234BCD.jpeg collide
    named = []
    for r in reads:
        if not r.plate:
            named.append(r)
            continue
        n, stem = 1, r.plate
        while stem.lower() in taken:
            n += 1
            stem = f"{r.plate}_{n}"
        taken.add(stem.lower())
        named.append(replace(r, new_name=f"{stem}{r.path.suffix}"))
    return named


def write_plan(reads: list[PlateRead], output: Path) -> None:
    """Write the rename plan as an Excel sheet; current_name links to the photo for quick review."""
    wb = Workbook()
    ws = wb.active
    ws.title = PLAN_SHEET
    ws.append(PLAN_FIELDS)
    for r in reads:
        ws.append([r.status, r.path.name, r.new_name, r.plate, r.det_conf, r.ocr_conf, r.note, str(r.path)])
        ws.cell(ws.max_row, 2).hyperlink = r.path.as_uri()
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    wb.save(output)


def build_plan(folder: Path, output: Path) -> None:
    """Read every photo of folder (read-only) and write the rename plan to output."""
    if output.exists():
        print(f"[ERROR] Ya existe {output}: no lo sobrescribo, elige otro --output.")
        return
    photos = list_photos(folder)
    print(f"\n  {len(photos)} fotos en {folder} (solo lectura)")
    from fast_alpr import ALPR

    alpr = ALPR(detector_model=DETECTOR_MODEL, ocr_model=OCR_MODEL)
    reads = []
    for i, p in enumerate(photos, 1):
        print(f"\r  {i}/{len(photos)} — {p.name[:40]:<40}", end="", flush=True)
        reads.append(read_plate(alpr, p))
    reads = assign_names(reads, folder)
    write_plan(reads, output)
    counts = Counter(r.status for r in reads)
    print(f"\n\n  {OK}: {counts[OK]} · {REVIEW}: {counts[REVIEW]} · {UNREADABLE}: {counts[UNREADABLE]}")
    print(f"  Plan: {output}")
    print(f'\nRevísalo y, cuando quieras: python plate_rename.py --execute "{output}"')


# ---------------------------------------------------------------------------
# Renombrado
# ---------------------------------------------------------------------------

def load_plan(plan: Path) -> list[dict]:
    """Read the plan rows as dicts of trimmed strings (Excel may have re-saved them)."""
    wb = load_workbook(plan, read_only=True)
    try:
        rows = wb[PLAN_SHEET].iter_rows(values_only=True)
        header = next(rows)
        return [dict(zip(header, ("" if v is None else str(v).strip() for v in row))) for row in rows]
    finally:
        wb.close()  # read-only workbooks keep the file open otherwise


def _problem(src: Path, name: str, repeated: Counter) -> str:
    """Why a rename must be skipped, or "" if it is safe."""
    if safe_name(name) != name:
        return "nombre no válido"
    if Path(name).suffix.lower() != src.suffix.lower():
        return "cambia la extensión"
    if repeated[name.lower()] > 1:
        return "nombre repetido en el plan"
    if src.with_name(name).exists():
        return "el destino ya existe"
    return ""


def check_renames(rows: list[dict]) -> tuple[list[tuple[Path, Path]], int, list[str]]:
    """Split the rows with new_name into safe renames, already-done ones and problems."""
    with_name = [r for r in rows if r["new_name"]]
    repeated = Counter(r["new_name"].lower() for r in with_name)
    todo, done, problems = [], 0, []
    for r in with_name:
        src = Path(r["path"])
        dst = src.with_name(r["new_name"])
        if not src.is_file():
            if dst.is_file():
                done += 1
            else:
                problems.append(f"{src.name}: no existe")
            continue
        problem = _problem(src, r["new_name"], repeated)
        if problem:
            problems.append(f"{src.name} -> {r['new_name']}: {problem}")
        else:
            todo.append((src, dst))
    return todo, done, problems


def execute_renames(plan: Path) -> None:
    """Rename the photos of a reviewed plan; never overwrites an existing file."""
    todo, done, problems = check_renames(load_plan(plan))
    print(f"\n  A renombrar: {len(todo)} · ya renombradas: {done} · con problemas: {len(problems)}")
    for p in problems:
        print(f"    [!] {p}")
    if not todo:
        return
    if ask("¿Renombrar ahora? No se borra ni se sobrescribe nada. [s/N]", "N").lower() != "s":
        print("Cancelado.")
        return
    renamed = errors = 0
    for src, dst in todo:
        if dst.exists():  # appeared after the check
            print(f"  [ERROR] {dst.name} ya existe: no renombro {src.name}")
            errors += 1
            continue
        try:
            src.rename(dst)
            renamed += 1
        except OSError as e:
            print(f"  [ERROR] {src.name}: {e}")
            errors += 1
    print(f"\nRenombradas: {renamed} | Errores: {errors}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Renombra fotos de matrículas con la matrícula leída.")
    parser.add_argument("folder", nargs="?", type=Path, help="Carpeta con las fotos (solo lectura)")
    parser.add_argument("--output", type=Path, help="Plan .xlsx a crear (por defecto, en la carpeta actual)")
    parser.add_argument("--execute", type=Path, metavar="XLSX", help="Renombra según un plan revisado")
    args = parser.parse_args()
    if args.execute:
        execute_renames(args.execute)
    elif args.folder and args.folder.is_dir():
        build_plan(args.folder.resolve(), args.output or Path.cwd() / f"{PLAN_PREFIX}{date.today().isoformat()}.xlsx")
    else:
        parser.error("indica una carpeta de fotos existente o --execute PLAN.xlsx")


if __name__ == "__main__":
    main()
