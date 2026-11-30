#!/usr/bin/env python3
"""
cleaner.py — Buscador de duplicados con cuarentena segura.

Sin argumentos: modo interactivo (recomendado).
Con argumentos: modo CLI (para automatizar).
"""

import argparse
import csv
import hashlib
import os
import shutil
import sys
from collections import defaultdict
from pathlib import Path

CHUNK_SIZE = 1024 * 1024  # 1 MB
IGNORED_DIRS = {".thumbnails"}  # regenerable thumbnail caches
IGNORED_FILES = {"desktop.ini"}  # Windows folder metadata
IMAGE_EXTENSIONS ={".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def sha256(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while chunk := f.read(CHUNK_SIZE):
                h.update(chunk)
        return h.hexdigest()
    except (PermissionError, OSError) as e:
        print(f"\n[WARN] No se pudo leer {path}: {e}", file=sys.stderr)
        return ""


def _same_path(a: str, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def scan_dir(root: Path, exclude: Path | None = None) -> list[dict]:
    """List the files under root; the folder `exclude` (if it lies inside root) is skipped."""
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in IGNORED_DIRS
                       and not (exclude and _same_path(os.path.join(dirpath, d), exclude))]
        for name in filenames:
            if name.lower() in IGNORED_FILES:
                continue
            full = Path(dirpath) / name
            try:
                size = full.stat().st_size
                files.append({"path": full, "name": name.lower(), "name_orig": name, "size": size})
            except (PermissionError, OSError) as e:
                print(f"\n[WARN] {full}: {e}", file=sys.stderr)
    return files


def hash_candidates(candidates: list[dict], label: str) -> list[dict]:
    total = len(candidates)
    for i, f in enumerate(candidates, 1):
        print(f"\r  {label}: {i}/{total} — {f['name_orig'][:50]:<50}", end="", flush=True)
        f["hash"] = sha256(f["path"])
    if candidates:
        print()
    return candidates


def fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    val = input(f"{prompt}{suffix}: ").strip()
    return val or default


def ask_dir(prompt: str) -> Path:
    while True:
        raw = input(f"{prompt}: ").strip().strip('"')
        p = Path(raw)
        if p.is_dir():
            return p
        print(f"  [!] No se encuentra la carpeta: {p}")


# ---------------------------------------------------------------------------
# Análisis
# ---------------------------------------------------------------------------

def folder_totals_from(files: list[dict], base: Path) -> dict[str, int]:
    totals = defaultdict(int)
    for f in files:
        rel = f["path"].relative_to(base)
        totals[str(rel.parent)] += 1
    return totals


def mode_ref(ref: Path, target: Path, quarantine: Path) -> tuple[list[dict], dict[str, int]]:
    print(f"\n[1/4] Escaneando referencia: {ref}")
    ref_files = scan_dir(ref, exclude=target)  # otherwise every target file would match itself
    print(f"      {len(ref_files)} archivos")

    print(f"\n[2/4] Escaneando destino: {target}")
    tgt_files = scan_dir(target)
    print(f"      {len(tgt_files)} archivos")

    print(f"\n[3/4] Filtrando candidatos por nombre o tamaño...")
    ref_names = defaultdict(list)
    ref_sizes = defaultdict(list)
    for f in ref_files:
        ref_names[f["name"]].append(f)
        ref_sizes[f["size"]].append(f)

    cands_tgt = [f for f in tgt_files if f["name"] in ref_names or f["size"] in ref_sizes]
    needed_names = {f["name"] for f in cands_tgt}
    needed_sizes = {f["size"] for f in cands_tgt}
    cands_ref = [f for f in ref_files if f["name"] in needed_names or f["size"] in needed_sizes]
    print(f"      {len(cands_tgt)} candidatos en destino, {len(cands_ref)} en referencia")

    folder_totals = folder_totals_from(tgt_files, target)

    if not cands_tgt:
        return [], folder_totals

    print(f"\n[4/4] Verificando hashes SHA-256...")
    hash_candidates(cands_tgt, "destino")
    hash_candidates(cands_ref, "referencia")

    ref_hash_to_path = {}
    for f in cands_ref:
        if f["hash"]:
            ref_hash_to_path.setdefault(f["hash"], f["path"])

    rows = []
    for f in cands_tgt:
        if not f["hash"] or f["hash"] not in ref_hash_to_path:
            continue
        rel = f["path"].relative_to(target)
        rows.append({
            "action": "ELIMINAR",
            "path": str(f["path"]),
            "name_orig": f["name_orig"],
            "size_bytes": f["size"],
            "size_fmt": fmt_size(f["size"]),
            "hash": f["hash"],
            "quarantine_path": str(quarantine / rel),
            "ref_path": str(ref_hash_to_path[f["hash"]]),
            "folder_group": str(rel.parent),
        })
    return rows, folder_totals


def mode_dedup(target: Path, quarantine: Path, keep: str) -> tuple[list[dict], dict[str, int]]:
    print(f"\n[1/3] Escaneando: {target}")
    all_files = scan_dir(target)
    print(f"      {len(all_files)} archivos")

    print(f"\n[2/3] Filtrando por tamaño...")
    by_size = defaultdict(list)
    for f in all_files:
        by_size[f["size"]].append(f)

    candidates = [f for grp in by_size.values() if len(grp) > 1 for f in grp]
    print(f"      {len(candidates)} candidatos con tamaño duplicado")

    folder_totals = folder_totals_from(all_files, target)

    if not candidates:
        return [], folder_totals

    print(f"\n[3/3] Calculando hashes SHA-256...")
    hash_candidates(candidates, "procesando")

    by_hash = defaultdict(list)
    for f in candidates:
        if f["hash"]:
            by_hash[f["hash"]].append(f)

    rows = []
    for hash_val, group in by_hash.items():
        if len(group) < 2:
            continue

        if keep == "shortest_path":
            group.sort(key=lambda x: len(str(x["path"])))
        elif keep == "oldest":
            group.sort(key=lambda x: x["path"].stat().st_mtime)
        elif keep == "newest":
            group.sort(key=lambda x: x["path"].stat().st_mtime, reverse=True)

        for i, f in enumerate(group):
            action = "CONSERVAR" if i == 0 else "ELIMINAR"
            rel = f["path"].relative_to(target)
            rows.append({
                "action": action,
                "path": str(f["path"]),
                "name_orig": f["name_orig"],
                "size_bytes": f["size"],
                "size_fmt": fmt_size(f["size"]),
                "hash": hash_val,
                "quarantine_path": str(quarantine / rel) if action == "ELIMINAR" else "",
                "ref_path": "",
                "folder_group": str(rel.parent),
            })
    return rows, folder_totals


def mode_missing(target: Path, ref: Path, stage: Path) -> tuple[list[dict], dict[str, int]]:
    """Find files in target with no content match anywhere in ref, to flag backup gaps."""
    print(f"\n[1/4] Escaneando destino: {target}")
    tgt_files = scan_dir(target)
    print(f"      {len(tgt_files)} archivos")

    print(f"\n[2/4] Escaneando referencia: {ref}")
    ref_files = scan_dir(ref)
    print(f"      {len(ref_files)} archivos")

    print(f"\n[3/4] Filtrando candidatos por nombre o tamaño...")
    ref_names = defaultdict(list)
    ref_sizes = defaultdict(list)
    for f in ref_files:
        ref_names[f["name"]].append(f)
        ref_sizes[f["size"]].append(f)

    cands_tgt = [f for f in tgt_files if f["name"] in ref_names or f["size"] in ref_sizes]
    cand_paths = {f["path"] for f in cands_tgt}
    no_match_tgt = [f for f in tgt_files if f["path"] not in cand_paths]

    needed_names = {f["name"] for f in cands_tgt}
    needed_sizes = {f["size"] for f in cands_tgt}
    cands_ref = [f for f in ref_files if f["name"] in needed_names or f["size"] in needed_sizes]
    print(f"      {len(cands_tgt)} candidatos en destino, {len(cands_ref)} en referencia")

    folder_totals = folder_totals_from(tgt_files, target)

    if cands_tgt:
        print(f"\n[4/4] Verificando hashes SHA-256...")
        hash_candidates(cands_tgt, "destino")
        hash_candidates(cands_ref, "referencia")

    ref_hashes = {f["hash"] for f in cands_ref if f["hash"]}
    missing = no_match_tgt + [f for f in cands_tgt if not f["hash"] or f["hash"] not in ref_hashes]

    missing_by_folder = defaultdict(list)
    for f in missing:
        rel = f["path"].relative_to(target)
        missing_by_folder[str(rel.parent)].append(f)

    rows = []
    for folder, files_in_folder in missing_by_folder.items():
        fully_missing = "true" if folder_totals.get(folder, 0) == len(files_in_folder) else "false"
        for f in files_in_folder:
            rel = f["path"].relative_to(target)
            rows.append({
                "action": "RESPALDAR",
                "path": str(f["path"]),
                "name_orig": f["name_orig"],
                "size_bytes": f["size"],
                "size_fmt": fmt_size(f["size"]),
                "hash": f.get("hash", ""),
                "quarantine_path": "",
                "ref_path": "",
                "folder_group": folder,
                "stage_path": str(stage / rel),
                "folder_fully_missing": fully_missing,
            })
    return rows, folder_totals


# ---------------------------------------------------------------------------
# Salidas
# ---------------------------------------------------------------------------

def write_csv(rows: list[dict], output: Path):
    fieldnames = ["action", "path", "name_orig", "size_bytes", "size_fmt", "hash", "quarantine_path", "ref_path", "folder_group", "stage_path", "folder_fully_missing"]
    with open(output, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_html(rows: list[dict], output: Path, mode: str, ref: str, target: str, folder_totals: dict[str, int]):
    """Render the duplicate/backup-gap report, adapting labels and columns to the active mode."""
    candidate_action = "RESPALDAR" if mode == "missing" else "ELIMINAR"
    candidates = [r for r in rows if r["action"] == candidate_action]
    total_size = sum(int(r["size_bytes"]) for r in candidates)

    action_colors = {
        "CONSERVAR": ("#d4edda", "#28a745"),
        "ELIMINAR": ("#f8d7da", "#dc3545"),
        "RESPALDAR": ("#fff3cd", "#fd7e14"),
    }

    def preview_html(path_str: str) -> str:
        """Return a lazy-loaded thumbnail for image files, empty string otherwise."""
        p = Path(path_str)
        if p.suffix.lower() not in IMAGE_EXTENSIONS:
            return ""
        return f'<img src="{p.resolve().as_uri()}" loading="lazy" class="thumb" alt="">'

    def row_html(r):
        action = r["action"]
        color, badge_color = action_colors.get(action, ("#f8f9fa", "#6c757d"))
        badge = f'<span style="background:{badge_color};color:#fff;padding:2px 8px;border-radius:4px;font-size:12px">{action}</span>'
        path_short = r["path"]
        ref_cell = (
            f'<td style="word-break:break-all;font-size:13px">{r["ref_path"]}</td>'
            if mode == "ref" else ""
        )
        stage_cell = (
            f'<td style="word-break:break-all;font-size:13px">{r["stage_path"]}</td>'
            if mode == "missing" else ""
        )
        return (
            f'<tr style="background:{color}">'
            f"<td>{badge}</td>"
            f"<td>{preview_html(r['path'])}</td>"
            f'<td style="word-break:break-all;font-size:13px">{path_short}</td>'
            f"<td>{r['name_orig']}</td>"
            f"<td>{r['size_fmt']}</td>"
            f'<td style="font-size:11px;color:#555">{r["hash"][:16]}…</td>'
            f"{ref_cell}"
            f"{stage_cell}"
            f"</tr>"
        )

    groups = defaultdict(list)
    for r in rows:
        groups[r["folder_group"]].append(r)

    def group_size(group_rows):
        return sum(int(r["size_bytes"]) for r in group_rows if r["action"] == candidate_action)

    def group_fully_missing(group_rows):
        return mode == "missing" and bool(group_rows) and group_rows[0].get("folder_fully_missing") == "true"

    def group_html(folder, group_rows):
        dup_count = sum(1 for r in group_rows if r["action"] == candidate_action)
        dup_size = group_size(group_rows)
        total_in_folder = folder_totals.get(folder, len(group_rows))
        pct = (dup_count / total_in_folder * 100) if total_in_folder else 0
        folder_label = folder if folder not in ("", ".") else "(raíz)"
        rows_html = "\n".join(row_html(r) for r in group_rows)
        fully_missing_badge = (
            '<span style="background:#fd7e14;color:#fff;padding:2px 8px;border-radius:4px;font-size:12px;margin-left:8px">📦 MOVER CARPETA ENTERA</span>'
            if group_fully_missing(group_rows) else ""
        )
        summary_text = (
            f"— {dup_count} sin respaldar, {fmt_size(dup_size)}, {pct:.0f}% de la carpeta"
            if mode == "missing" else
            f"— {dup_count} duplicado(s), {fmt_size(dup_size)}, {pct:.0f}% de la carpeta"
        )
        return f"""
<details{' open' if group_fully_missing(group_rows) else ''}>
  <summary>
    <strong>{folder_label}</strong>
    {summary_text}
    {fully_missing_badge}
  </summary>
  <table>
    <thead>
      <tr>
        <th>Acción</th>
        <th>Vista previa</th>
        <th>Ruta</th>
        <th>Nombre</th>
        <th>Tamaño</th>
        <th>Hash (SHA-256)</th>
        {"<th>Ruta en referencia</th>" if mode == "ref" else ""}
        {"<th>Ruta en staging</th>" if mode == "missing" else ""}
      </tr>
    </thead>
    <tbody>
      {rows_html}
    </tbody>
  </table>
</details>"""

    if mode == "missing":
        sorted_groups = sorted(
            groups.items(),
            key=lambda kv: (not group_fully_missing(kv[1]), -group_size(kv[1])),
        )
    else:
        sorted_groups = sorted(groups.items(), key=lambda kv: group_size(kv[1]), reverse=True)
    groups_html = "\n".join(group_html(folder, group_rows) for folder, group_rows in sorted_groups)

    mode_labels = {"ref": "Referencia vs. Destino", "dedup": "Duplicados internos", "missing": "Comprobación de backup"}
    mode_label = mode_labels[mode]
    ref_line = f"<li><strong>Referencia:</strong> {ref}</li>" if ref else ""
    fully_missing_folders = sum(1 for g in groups.values() if group_fully_missing(g))
    missing_summary_line = (
        f"<li><strong>Carpetas candidatas a mover enteras:</strong> {fully_missing_folders}</li>"
        if mode == "missing" else ""
    )
    summary_label = "Archivos sin respaldar" if mode == "missing" else "Duplicados a eliminar"
    size_label = "Espacio pendiente de respaldo" if mode == "missing" else "Espacio recuperable"

    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<title>Informe de duplicados</title>
<style>
  body {{ font-family: Arial, sans-serif; margin: 32px; color: #222; }}
  h1 {{ color: #333; }}
  .summary {{ background: #f0f4ff; border-left: 4px solid #4a6cf7; padding: 16px 20px; margin: 24px 0; border-radius: 4px; }}
  .summary ul {{ margin: 8px 0; padding-left: 20px; }}
  table {{ border-collapse: collapse; width: 100%; font-size: 14px; }}
  th {{ background: #4a6cf7; color: #fff; padding: 10px 12px; text-align: left; }}
  td {{ padding: 8px 12px; border-bottom: 1px solid #ddd; vertical-align: top; }}
  tr:hover td {{ filter: brightness(0.96); }}
  .note {{ font-size: 12px; color: #666; margin-top: 24px; }}
  details {{ background: #fff; border: 1px solid #ddd; border-radius: 4px; margin-bottom: 10px; }}
  summary {{ cursor: pointer; padding: 10px 14px; font-size: 14px; list-style: none; }}
  summary::-webkit-details-marker {{ display: none; }}
  summary::before {{ content: "▶ "; }}
  details[open] summary::before {{ content: "▼ "; }}
  details table {{ margin-top: 8px; }}
  .thumb {{ max-width: 120px; max-height: 120px; display: block; }}
</style>
</head>
<body>
<h1>Informe de duplicados</h1>
<div class="summary">
  <ul>
    <li><strong>Modo:</strong> {mode_label}</li>
    {ref_line}
    <li><strong>Destino:</strong> {target}</li>
    <li><strong>{summary_label}:</strong> {len(candidates)} archivos</li>
    <li><strong>{size_label}:</strong> {fmt_size(total_size)}</li>
    {missing_summary_line}
  </ul>
</div>

{groups_html}

<p class="note">
  Para ejecutar la cuarentena, edita el CSV (<code>report.csv</code> en la misma carpeta) si necesitas cambiar alguna acción,
  y luego ejecuta: <code>python cleaner.py --execute report.csv</code>
</p>
</body>
</html>"""

    with open(output, "w", encoding="utf-8") as f:
        f.write(html)


# ---------------------------------------------------------------------------
# Fase de ejecución: mover a cuarentena
# ---------------------------------------------------------------------------

def execute_quarantine(csv_path: Path):
    if not csv_path.exists():
        print(f"[ERROR] No se encuentra el CSV: {csv_path}")
        sys.exit(1)

    with open(csv_path, newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r["action"] == "ELIMINAR"]

    if not rows:
        print("El CSV no tiene entradas ELIMINAR. Nada que hacer.")
        return

    total_size = sum(int(r["size_bytes"]) for r in rows)
    print(f"\n  Archivos a mover a cuarentena: {len(rows)}")
    print(f"  Espacio recuperable:            {fmt_size(total_size)}")
    print()
    confirm = input("¿Mover a cuarentena? Los archivos NO se borran permanentemente. [s/N] ").strip().lower()
    if confirm != "s":
        print("Cancelado.")
        return

    moved = skipped = errors = 0
    for row in rows:
        src = Path(row["path"])
        dst = Path(row["quarantine_path"])
        if not src.exists():
            skipped += 1
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            moved += 1
        except Exception as e:
            print(f"  [ERROR] {src}: {e}")
            errors += 1

    print(f"\nMovidos: {moved} | Ignorados: {skipped} | Errores: {errors}")
    if rows:
        print(f"Cuarentena: {Path(rows[0]['quarantine_path']).parent.parent}")
    print("Cuando estés seguro, borra la carpeta de cuarentena manualmente.")


def stage_missing(csv_path: Path):
    """Copy files flagged RESPALDAR into the staging folder, leaving target and ref untouched."""
    if not csv_path.exists():
        print(f"[ERROR] No se encuentra el CSV: {csv_path}")
        sys.exit(1)

    with open(csv_path, newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r["action"] == "RESPALDAR"]

    if not rows:
        print("El CSV no tiene entradas RESPALDAR. Nada que hacer.")
        return

    total_size = sum(int(r["size_bytes"]) for r in rows)
    print(f"\n  Archivos a copiar a staging: {len(rows)}")
    print(f"  Tamaño total:                 {fmt_size(total_size)}")
    print()
    confirm = input("¿Copiar a la carpeta de staging? (no se toca target ni referencia) [s/N] ").strip().lower()
    if confirm != "s":
        print("Cancelado.")
        return

    copied = skipped = errors = 0
    for row in rows:
        src = Path(row["path"])
        dst = Path(row["stage_path"])
        if not src.exists():
            skipped += 1
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src), str(dst))
            copied += 1
        except Exception as e:
            print(f"  [ERROR] {src}: {e}")
            errors += 1

    print(f"\nCopiados: {copied} | Ignorados: {skipped} | Errores: {errors}")
    if rows:
        print(f"Staging: {Path(rows[0]['stage_path']).parent.parent}")
    print("Muévelo manualmente a tu carpeta de backup cuando quieras.")


# ---------------------------------------------------------------------------
# Modo interactivo
# ---------------------------------------------------------------------------

def interactive():
    print("\n" + "="*55)
    print("  LIMPIADOR DE DUPLICADOS")
    print("="*55)
    print("\n¿Qué quieres hacer?")
    print("  1. Comparar con una carpeta de referencia (modo ref)")
    print("     Marca para cuarentena lo que ya está en la referencia, para limpiar la carpeta a analizar.")
    print("  2. Buscar duplicados dentro de una carpeta (modo dedup)")
    print("     Encuentra copias idénticas dentro de una sola carpeta y conserva una.")
    print("  3. Ejecutar cuarentena con un informe ya generado")
    print("     Mueve a cuarentena los archivos ELIMINAR de un report.csv (no borra nada).")
    print("  4. Comprobar qué falta respaldar (modo missing)")
    print("     Detecta archivos que no están en el backup y permite copiarlos a staging.")
    print("  5. Importar del teléfono Android (modo import)")
    print("     Copia al disco solo las fotos/vídeos del móvil que faltan. El móvil solo se lee.")
    print()

    choice = ask("Elige una opción (1/2/3/4/5)").strip()

    if choice == "5":
        from phone_import import interactive_import  # lazy: phone_import imports this module
        interactive_import()
        return

    if choice == "3":
        csv_path = Path(ask("Ruta del CSV (report.csv)").strip('"'))
        execute_quarantine(csv_path)
        return

    if choice not in ("1", "2", "4"):
        print("Opción no válida.")
        sys.exit(1)

    mode = {"1": "ref", "2": "dedup", "4": "missing"}[choice]
    ref_path = None

    if mode in ("ref", "missing"):
        print()
        label = "REFERENCIA (la que está bien organizada)" if mode == "ref" else "REFERENCIA / BACKUP existente"
        ref_path = ask_dir(f"Carpeta de {label}")

    print()
    target_label = "a ANALIZAR (la que quieres comprobar si está respaldada)" if mode == "missing" else "a LIMPIAR (la que tiene posibles duplicados)"
    target_path = ask_dir(f"Carpeta {target_label}")

    quarantine = target_path.parent / "quarantine"
    stage = target_path.parent / "to_backup"
    print()
    out_dir = target_path.parent
    csv_out = out_dir / "report.csv"
    html_out = out_dir / "report.html"

    keep = "shortest_path"
    if mode == "dedup":
        print("\n¿Qué copia conservar cuando hay duplicados?")
        print("  1. La que tiene la ruta más corta (recomendado; suele ser la mejor ubicada)")
        print("  2. La más antigua (por fecha de modificación)")
        print("  3. La más reciente (por fecha de modificación)")
        k = ask("Elige (1/2/3)", "1")
        keep = {"1": "shortest_path", "2": "oldest", "3": "newest"}.get(k, "shortest_path")

    print()
    print("-"*55)

    if mode == "ref":
        rows, folder_totals = mode_ref(ref_path, target_path, quarantine)
    elif mode == "missing":
        rows, folder_totals = mode_missing(target_path, ref_path, stage)
    else:
        rows, folder_totals = mode_dedup(target_path, quarantine, keep)

    if not rows:
        print("\nNo se encontraron duplicados. Todo limpio." if mode != "missing" else "\nTodo está respaldado. Nada que hacer.")
        return

    write_csv(rows, csv_out)
    write_html(rows, html_out, mode,
               str(ref_path) if ref_path else "",
               str(target_path), folder_totals)

    candidate_action = "RESPALDAR" if mode == "missing" else "ELIMINAR"
    candidates = [r for r in rows if r["action"] == candidate_action]
    total_size = sum(int(r["size_bytes"]) for r in candidates)

    print(f"\n{'='*55}")
    if mode == "missing":
        print(f"  Archivos sin respaldar:        {len(candidates)}")
        print(f"  Espacio pendiente de respaldo: {fmt_size(total_size)}")
    else:
        print(f"  Duplicados encontrados: {len(candidates)}")
        print(f"  Espacio recuperable:    {fmt_size(total_size)}")
    print(f"{'='*55}")
    print(f"\n  Informe visual: {html_out}")
    print(f"  (ábrelo en el navegador con doble clic)")
    print(f"\n  CSV de ejecución: {csv_out}")
    print()

    if mode == "missing":
        go = ask("¿Copiar a la carpeta de staging ahora? [s/N]", "N").lower()
        if go == "s":
            stage_missing(csv_out)
        else:
            print(f"\nCuando estés listo, ejecuta:")
            print(f'  python "C:\\Users\\yeray\\disk-cleaner\\cleaner.py" --execute-backup "{csv_out}"')
    else:
        go = ask("¿Ejecutar cuarentena ahora? [s/N]", "N").lower()
        if go == "s":
            execute_quarantine(csv_out)
        else:
            print(f"\nCuando estés listo, ejecuta:")
            print(f'  python "C:\\Users\\yeray\\disk-cleaner\\cleaner.py" --execute "{csv_out}"')


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    if len(sys.argv) == 1:
        interactive()
        return

    parser = argparse.ArgumentParser(description="Limpiador de duplicados.")
    parser.add_argument("--mode", choices=["ref", "dedup", "missing"],
                        help="ref: marca lo ya presente en la referencia; dedup: duplicados internos; "
                             "missing: archivos sin copia en el backup")
    parser.add_argument("--ref", type=Path, help="Carpeta de referencia o backup (modos ref y missing)")
    parser.add_argument("--target", type=Path, help="Carpeta a analizar")
    parser.add_argument("--quarantine", type=Path,
                        help="Destino de la cuarentena (por defecto: 'quarantine' junto a --target)")
    parser.add_argument("--stage", type=Path,
                        help="Destino del staging en modo missing (por defecto: 'to_backup' junto a --target)")
    parser.add_argument("--output", type=Path, default=Path("report.csv"),
                        help="CSV del informe; el HTML se genera con el mismo nombre")
    parser.add_argument("--keep", choices=["shortest_path", "oldest", "newest"], default="shortest_path",
                        help="Copia a conservar en modo dedup")
    parser.add_argument("--execute", type=Path, metavar="CSV",
                        help="Mueve a cuarentena las filas ELIMINAR del CSV")
    parser.add_argument("--execute-backup", type=Path, metavar="CSV",
                        help="Copia a staging las filas RESPALDAR del CSV")
    args = parser.parse_args()

    if args.execute:
        execute_quarantine(args.execute)
        return
    if args.execute_backup:
        stage_missing(args.execute_backup)
        return

    if not args.mode:
        parser.error("--mode es requerido")
    if not args.target or not args.target.is_dir():
        parser.error("--target no existe o no es un directorio")
    if args.mode in ("ref", "missing"):
        if not args.ref:
            parser.error(f"--mode {args.mode} requiere --ref")
        if not args.ref.is_dir():
            parser.error(f"--ref no existe: {args.ref}")

    quarantine = args.quarantine or args.target.parent / "quarantine"
    stage = args.stage or args.target.parent / "to_backup"
    csv_out = args.output
    html_out = args.output.with_suffix(".html")

    if args.mode == "ref":
        rows, folder_totals = mode_ref(args.ref, args.target, quarantine)
    elif args.mode == "missing":
        rows, folder_totals = mode_missing(args.target, args.ref, stage)
    else:
        rows, folder_totals = mode_dedup(args.target, quarantine, args.keep)

    if not rows:
        print("\nNo se encontraron duplicados." if args.mode != "missing" else "\nTodo está respaldado.")
        return

    write_csv(rows, csv_out)
    write_html(rows, html_out, args.mode,
               str(args.ref) if args.ref else "",
               str(args.target), folder_totals)

    candidate_action = "RESPALDAR" if args.mode == "missing" else "ELIMINAR"
    candidates = [r for r in rows if r["action"] == candidate_action]
    total_size = sum(int(r["size_bytes"]) for r in candidates)
    if args.mode == "missing":
        print(f"\nSin respaldar: {len(candidates)} — {fmt_size(total_size)} pendientes")
        print(f"Informe: {html_out}")
        print(f"Para copiar a staging: python cleaner.py --execute-backup \"{csv_out}\"")
    else:
        print(f"\nDuplicados: {len(candidates)} — {fmt_size(total_size)} recuperables")
        print(f"Informe: {html_out}")
        print(f"Para ejecutar: python cleaner.py --execute \"{csv_out}\"")


if __name__ == "__main__":
    main()
