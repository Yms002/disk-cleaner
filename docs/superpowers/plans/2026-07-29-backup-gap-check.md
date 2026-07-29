# Modo missing (comprobar huecos de backup) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Añadir un tercer modo a `cleaner.py` que detecta qué archivos de una carpeta a analizar (`target`) no están respaldados en una carpeta de referencia (`ref`), y permite copiarlos (sin tocar `target` ni `ref`) a una carpeta de staging para que el usuario los mueva a mano a su backup real.

**Architecture:** Todo en `cleaner.py` (único archivo del proyecto). Reutiliza `scan_dir`, `sha256`, `hash_candidates`, `fmt_size`, `folder_totals_from` ya existentes. Sigue el mismo patrón de dos fases que `mode_ref`/`mode_dedup`: (1) generar informe CSV+HTML, (2) ejecutar la acción (copiar a staging) tras confirmación explícita.

**Tech Stack:** Python 3.10+ (usa `match`/type hints existentes en el archivo), stdlib únicamente (`hashlib`, `shutil`, `csv`, `argparse`, `pathlib`).

## Global Constraints

- Docstring en inglés (una línea) para toda función nueva o significativamente modificada (regla global de CLAUDE.md).
- Type hints en las firmas de las funciones nuevas (regla `python.md`).
- Cambios quirúrgicos: no reformatear ni "mejorar" código adyacente no relacionado; mantener el estilo existente (records como `dict`, salida por `print`, sin logging — consistente con el resto del script).
- No hay suite de tests en este proyecto y no se ha pedido TDD explícitamente → verificación manual ejecutando el script sobre carpetas de prueba (no se crean ficheros `test_*.py`).
- `--execute-backup` (fase de copia) nunca escribe ni borra nada dentro de `target` ni `ref` — solo dentro de la carpeta de staging.
- El criterio de "carpeta completa" es estrictamente 100% (sin umbral configurable).

---

### Task 1: `mode_missing()` — lógica de detección

**Files:**
- Modify: `cleaner.py` — insertar la nueva función justo después de `mode_dedup` (tras la línea 202, antes de la sección `# Salidas`).

**Interfaces:**
- Consumes: `scan_dir(root: Path) -> list[dict]`, `hash_candidates(candidates: list[dict], label: str) -> list[dict]`, `fmt_size(n: int) -> str`, `folder_totals_from(files: list[dict], base: Path) -> dict[str, int]` (todas ya existen en `cleaner.py`).
- Produces: `mode_missing(target: Path, ref: Path, stage: Path) -> tuple[list[dict], dict[str, int]]`. Cada row del primer elemento tiene las claves: `action` (siempre `"RESPALDAR"`), `path`, `name_orig`, `size_bytes`, `size_fmt`, `hash`, `quarantine_path` (siempre `""`), `ref_path` (siempre `""`), `folder_group`, `stage_path`, `folder_fully_missing` (`"true"`/`"false"`). Usado por Task 2 (escritura de informes) y Task 3 (wiring CLI + `stage_missing`).

- [x] **Step 1: Añadir la función**

Insertar en `cleaner.py` justo antes de la línea `# ---... # Salidas` (línea 205 actual):

```python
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
                "hash": f["hash"],
                "quarantine_path": "",
                "ref_path": "",
                "folder_group": folder,
                "stage_path": str(stage / rel),
                "folder_fully_missing": fully_missing,
            })
    return rows, folder_totals
```

- [x] **Step 2: Verificación manual**

Crear carpetas de prueba y comprobar en una consola Python que la función devuelve lo esperado:

```bash
mkdir -p /tmp/mm_test/ref /tmp/mm_test/target/sub_ok /tmp/mm_test/target/sub_missing
printf "aaa" > /tmp/mm_test/ref/a.txt
printf "aaa" > /tmp/mm_test/target/sub_ok/a.txt
printf "bbb" > /tmp/mm_test/target/sub_missing/b.txt
printf "ccc" > /tmp/mm_test/target/sub_missing/c.txt

python -c "
from pathlib import Path
from cleaner import mode_missing
rows, totals = mode_missing(Path('/tmp/mm_test/target'), Path('/tmp/mm_test/ref'), Path('/tmp/mm_test/stage'))
for r in rows:
    print(r['folder_group'], r['name_orig'], r['folder_fully_missing'], r['stage_path'])
"
```

Expected: solo aparecen `b.txt` y `c.txt` (bajo `sub_missing`), ambos con `folder_fully_missing == 'true'`; `a.txt` (bajo `sub_ok`) no aparece porque su contenido coincide con `ref/a.txt`. `stage_path` debe apuntar a `.../stage/sub_missing/b.txt` y `.../stage/sub_missing/c.txt`.

- [x] **Step 3: Commit**

```bash
git add cleaner.py
git commit -m "feat: add mode_missing to detect backup gaps"
```

---

### Task 2: Informes (CSV + HTML) para el modo missing

**Files:**
- Modify: `cleaner.py:209-214` (`write_csv`)
- Modify: `cleaner.py:217-330` (`write_html`)

**Interfaces:**
- Consumes: `rows` con la forma producida por `mode_missing` (Task 1) — en particular las claves `stage_path` y `folder_fully_missing`, ausentes en las rows de `mode_ref`/`mode_dedup`.
- Produces: `write_csv` acepta rows con o sin esas dos claves (usa `csv.DictWriter` con `fieldnames` ampliado; las filas que no las tengan quedan en blanco). `write_html(rows, output, mode, ref, target, folder_totals)` acepta `mode == "missing"` sin cambiar el comportamiento para `mode in ("ref", "dedup")`.

- [x] **Step 1: Ampliar `write_csv`**

En `cleaner.py`, reemplazar:

```python
def write_csv(rows: list[dict], output: Path):
    fieldnames = ["action", "path", "name_orig", "size_bytes", "size_fmt", "hash", "quarantine_path", "ref_path", "folder_group"]
```

por:

```python
def write_csv(rows: list[dict], output: Path):
    fieldnames = ["action", "path", "name_orig", "size_bytes", "size_fmt", "hash", "quarantine_path", "ref_path", "folder_group", "stage_path", "folder_fully_missing"]
```

- [x] **Step 2: Ampliar `write_html`**

Reemplazar la función completa (líneas 217-330) por esta versión, que añade soporte para `mode == "missing"` sin tocar el comportamiento de `"ref"`/`"dedup"`:

```python
def write_html(rows: list[dict], output: Path, mode: str, ref: str, target: str, folder_totals: dict[str, int]):
    candidate_action = "RESPALDAR" if mode == "missing" else "ELIMINAR"
    candidates = [r for r in rows if r["action"] == candidate_action]
    total_size = sum(int(r["size_bytes"]) for r in candidates)

    action_colors = {
        "CONSERVAR": ("#d4edda", "#28a745"),
        "ELIMINAR": ("#f8d7da", "#dc3545"),
        "RESPALDAR": ("#fff3cd", "#fd7e14"),
    }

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
        return mode == "missing" and group_rows and group_rows[0].get("folder_fully_missing") == "true"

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
    fully_missing_folders = sum(1 for _, g in groups.items() if group_fully_missing(g))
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
```

- [x] **Step 2: Verificación manual**

```bash
python -c "
from pathlib import Path
from cleaner import write_csv, write_html
rows = [{
    'action': 'RESPALDAR', 'path': 'C:/x/sub/b.txt', 'name_orig': 'b.txt',
    'size_bytes': 3, 'size_fmt': '3.0 B', 'hash': 'deadbeef'*4,
    'quarantine_path': '', 'ref_path': '', 'folder_group': 'sub',
    'stage_path': 'C:/stage/sub/b.txt', 'folder_fully_missing': 'true',
}]
write_csv(rows, Path('/tmp/mm_test/report.csv'))
write_html(rows, Path('/tmp/mm_test/report.html'), 'missing', '', 'C:/x', {'sub': 1})
print(open('/tmp/mm_test/report.csv').read())
"
```

Expected: el CSV incluye las columnas `stage_path` y `folder_fully_missing` con los valores dados; `report.html` se genera sin excepción y contiene el texto `MOVER CARPETA ENTERA` (comprobar con `grep MOVER /tmp/mm_test/report.html`).

- [x] **Step 3: Commit**

```bash
git add cleaner.py
git commit -m "feat: render missing-mode report in write_csv/write_html"
```

---

### Task 3: Wiring CLI + interactivo + ejecución de staging

**Files:**
- Modify: `cleaner.py:337-376` (añadir `stage_missing` justo después de `execute_quarantine`)
- Modify: `cleaner.py:383-463` (`interactive`)
- Modify: `cleaner.py:470-521` (`main`)

**Interfaces:**
- Consumes: `mode_missing` (Task 1), `write_csv`/`write_html` (Task 2).
- Produces: `stage_missing(csv_path: Path) -> None`; CLI flags `--mode missing`, `--stage`, `--execute-backup`; opción interactiva "4".

- [x] **Step 1: Añadir `stage_missing`**

Insertar en `cleaner.py` justo después de `execute_quarantine` (tras la línea 376, antes de la sección `# Modo interactivo`):

```python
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
```

- [x] **Step 2: Añadir opción 4 al menú interactivo**

En `interactive()`, reemplazar:

```python
    print("\n¿Qué quieres hacer?")
    print("  1. Comparar con una carpeta de referencia (modo ref)")
    print("  2. Buscar duplicados dentro de una carpeta (modo dedup)")
    print("  3. Ejecutar cuarentena con un informe ya generado")
    print()

    choice = ask("Elige una opción (1/2/3)").strip()

    if choice == "3":
        csv_path = Path(ask("Ruta del CSV (report.csv)").strip('"'))
        execute_quarantine(csv_path)
        return

    if choice not in ("1", "2"):
        print("Opción no válida.")
        sys.exit(1)

    mode = "ref" if choice == "1" else "dedup"
    ref_path = None

    if mode == "ref":
        print()
        ref_path = ask_dir("Carpeta de REFERENCIA (la que está bien organizada)")

    print()
    target_path = ask_dir("Carpeta a LIMPIAR (la que tiene posibles duplicados)")

    quarantine = target_path.parent / "quarantine"
    print()
    out_dir = target_path.parent
    csv_out = out_dir / "report.csv"
    html_out = out_dir / "report.html"

    keep = "shortest_path"
    if mode == "dedup":
        print("\n¿Qué copia conservar cuando hay duplicados?")
        print("  1. La que tiene la ruta más corta (recomendado)")
        print("  2. La más antigua")
        print("  3. La más reciente")
        k = ask("Elige (1/2/3)", "1")
        keep = {"1": "shortest_path", "2": "oldest", "3": "newest"}.get(k, "shortest_path")

    print()
    print("-"*55)

    if mode == "ref":
        rows, folder_totals = mode_ref(ref_path, target_path, quarantine)
    else:
        rows, folder_totals = mode_dedup(target_path, quarantine, keep)
```

por:

```python
    print("\n¿Qué quieres hacer?")
    print("  1. Comparar con una carpeta de referencia (modo ref)")
    print("  2. Buscar duplicados dentro de una carpeta (modo dedup)")
    print("  3. Ejecutar cuarentena con un informe ya generado")
    print("  4. Comprobar qué falta respaldar (modo missing)")
    print()

    choice = ask("Elige una opción (1/2/3/4)").strip()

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
    target_label = "a LIMPIAR (la que tiene posibles duplicados)" if mode != "missing" else "a ANALIZAR (la que quieres comprobar si está respaldada)"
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
        print("  1. La que tiene la ruta más corta (recomendado)")
        print("  2. La más antigua")
        print("  3. La más reciente")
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
```

- [x] **Step 3: Ajustar el epílogo de `interactive()` para el modo missing**

Reemplazar:

```python
    go = ask("¿Ejecutar cuarentena ahora? [s/N]", "N").lower()
    if go == "s":
        execute_quarantine(csv_out)
    else:
        print(f"\nCuando estés listo, ejecuta:")
        print(f'  python "C:\\Users\\yeray\\disk-cleaner\\cleaner.py" --execute "{csv_out}"')
```

por:

```python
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
```

- [x] **Step 4: Wiring en `main()` (modo CLI)**

Reemplazar:

```python
    parser = argparse.ArgumentParser(description="Limpiador de duplicados.")
    parser.add_argument("--mode", choices=["ref", "dedup"])
    parser.add_argument("--ref", type=Path)
    parser.add_argument("--target", type=Path)
    parser.add_argument("--quarantine", type=Path)
    parser.add_argument("--output", type=Path, default=Path("report.csv"))
    parser.add_argument("--keep", choices=["shortest_path", "oldest", "newest"], default="shortest_path")
    parser.add_argument("--execute", type=Path, metavar="CSV")
    args = parser.parse_args()

    if args.execute:
        execute_quarantine(args.execute)
        return

    if not args.mode:
        parser.error("--mode es requerido")
    if not args.target or not args.target.is_dir():
        parser.error("--target no existe o no es un directorio")
    if args.mode == "ref":
        if not args.ref:
            parser.error("--mode ref requiere --ref")
        if not args.ref.is_dir():
            parser.error(f"--ref no existe: {args.ref}")

    quarantine = args.quarantine or args.target.parent / "quarantine"
    csv_out = args.output
    html_out = args.output.with_suffix(".html")

    if args.mode == "ref":
        rows, folder_totals = mode_ref(args.ref, args.target, quarantine)
    else:
        rows, folder_totals = mode_dedup(args.target, quarantine, args.keep)
```

por:

```python
    parser = argparse.ArgumentParser(description="Limpiador de duplicados.")
    parser.add_argument("--mode", choices=["ref", "dedup", "missing"])
    parser.add_argument("--ref", type=Path)
    parser.add_argument("--target", type=Path)
    parser.add_argument("--quarantine", type=Path)
    parser.add_argument("--stage", type=Path)
    parser.add_argument("--output", type=Path, default=Path("report.csv"))
    parser.add_argument("--keep", choices=["shortest_path", "oldest", "newest"], default="shortest_path")
    parser.add_argument("--execute", type=Path, metavar="CSV")
    parser.add_argument("--execute-backup", type=Path, metavar="CSV")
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
```

- [x] **Step 5: Verificación end-to-end manual**

```bash
mkdir -p /tmp/mm_e2e/ref /tmp/mm_e2e/target/sub_ok /tmp/mm_e2e/target/sub_missing
printf "aaa" > /tmp/mm_e2e/ref/a.txt
printf "aaa" > /tmp/mm_e2e/target/sub_ok/a.txt
printf "bbb" > /tmp/mm_e2e/target/sub_missing/b.txt

python cleaner.py --mode missing --ref /tmp/mm_e2e/ref --target /tmp/mm_e2e/target --output /tmp/mm_e2e/report.csv
cat /tmp/mm_e2e/report.csv
grep -c MOVER /tmp/mm_e2e/report.html

echo s | python cleaner.py --execute-backup /tmp/mm_e2e/report.csv
find /tmp/mm_e2e/target.. -maxdepth 2 2>/dev/null
ls -R /tmp/mm_e2e/target/../to_backup 2>/dev/null || ls -R "$(dirname /tmp/mm_e2e/target)/to_backup"
```

Expected: `report.csv` contiene una fila `RESPALDAR` para `b.txt` (bajo `sub_missing`) con `folder_fully_missing=true` y ninguna fila para `a.txt`; `report.html` contiene al menos un `MOVER` (badge de carpeta completa); tras `--execute-backup`, existe `/tmp/mm_e2e/to_backup/sub_missing/b.txt` con el mismo contenido, y ni `/tmp/mm_e2e/ref/a.txt` ni ningún archivo de `/tmp/mm_e2e/target` han sido modificados o movidos.

- [x] **Step 6: Commit**

```bash
git add cleaner.py
git commit -m "feat: wire mode missing into CLI and interactive menu"
```
