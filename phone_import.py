#!/usr/bin/env python3
"""
phone_import.py — Copia al disco externo las fotos/vídeos del teléfono Android que aún no están en él.

El teléfono se lee SOLO por adb y en modo lectura: el wrapper únicamente permite find/stat/sha256sum/xargs
en `adb shell` y `adb pull`. En el disco solo se crean archivos nuevos; nunca se sobrescribe ni se borra nada.

Sin argumentos: modo interactivo. Con --execute PLAN.csv: copia las filas COPIAR de un plan ya generado.
"""

import argparse
import csv
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path, PurePosixPath

from cleaner import ask, ask_dir, fmt_size, hash_candidates, scan_dir

ADB_ENV_VAR = "ADB_PATH"
PHONE_ROOT = PurePosixPath("/sdcard")
# (root relative to PHONE_ROOT, kind). A file belongs to the most specific root that contains it.
PHONE_SOURCES = [
    ("Pictures/Gallery/owner", "album"),
    ("DCIM/Camera", "camera"),
    ("Android/media/com.whatsapp/WhatsApp/Media", "other"),
    ("Pictures", "other"),
    ("Movies", "other"),
]
PHONE_SKIP_DIRS = {"WhatsApp Stickers"}
MEDIA_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".dng",
                    ".mp4", ".mov", ".3gp", ".mkv"}
DISK_SKIP_DIRS = {"$RECYCLE.BIN", "System Volume Information"}
# cleaner.py work folders: a copy that only lives there does not count as backed up
DISK_SKIP_ANYWHERE = {"quarantine", "to_backup"}
DEFAULT_ORGANIZED = "Fotos_Organizadas"
DEFAULT_INBOX = "ToREVIEWFotos"
CAMERA_INBOX_PREFIX = "Camera_"
OTHER_INBOX_PREFIX = "Import_"
PLAN_PREFIX = "import_plan_"
PLAN_ENCODING = "utf-8-sig"  # BOM so Excel shows accents; also reads plans re-saved by Excel
PART_SUFFIX = ".part"
SKIP_ANSWER = "-"
HASH_BATCH = 20  # keeps each sha256sum command well under old adb payload limits
FREE_SPACE_MARGIN = 1024 ** 3  # keep 1 GB free on the disk
XARGS_PARTIAL_FAILURE = 123  # some stat/sha256sum call failed (e.g. file removed meanwhile)
WINDOWS_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                    *(f"lpt{i}" for i in range(1, 10))}

SHELL_ALLOWED = {"find", "stat", "sha256sum", "xargs"}
XARGS_ALLOWED = {"stat", "sha256sum"}
SHELL_FORBIDDEN_CHARS = re.compile(r"[;&<>`$\n\"\\]")
SHELL_FORBIDDEN_TOKENS = {"-delete", "-exec", "-execdir", "-ok", "-okdir",
                          "-fprint", "-fprint0", "-fprintf", "-fls"}
_SHLEX_QUOTED = re.compile(r"'[^']*'|\"'\"")  # exactly the two forms shlex.quote produces

_serial: str | None = None  # set by ensure_device; every adb call targets this device

TO_COPY = "COPIAR"
ON_DISK = "YA_EN_DISCO"
PHONE_DUP = "DUPLICADO_MOVIL"
SKIPPED = "OMITIDO"
PLAN_FIELDS = ["status", "phone_path", "size_bytes", "size_fmt", "dest_path", "disk_match", "reason"]


@dataclass(frozen=True)
class PhoneFile:
    path: str     # absolute path on the phone
    source: str   # source root relative to PHONE_ROOT
    folder: str   # parent folder relative to the source root ("" for the root itself)
    kind: str     # album | camera | other
    size: int

    @property
    def name(self) -> str:
        return PurePosixPath(self.path).name


@dataclass(frozen=True)
class ImportItem:
    phone: PhoneFile
    status: str
    disk_match: str = ""
    dest: str = ""
    reason: str = ""

    @property
    def group(self) -> tuple[str, str]:
        return self.phone.source, self.phone.folder


# ---------------------------------------------------------------------------
# adb (solo lectura)
# ---------------------------------------------------------------------------

def adb_path() -> str:
    """Return the adb executable from $ADB_PATH or PATH, exiting with a hint if it is missing."""
    path = os.environ.get(ADB_ENV_VAR) or shutil.which("adb")
    if not path:
        print(f"[ERROR] No se encuentra adb. Instálalo o define {ADB_ENV_VAR}.")
        sys.exit(1)
    return path


def check_shell_command(command: str) -> None:
    """Refuse any adb shell command that is not a pipeline of whitelisted read-only programs.

    Only shlex.quote-style single quoting is accepted, so nothing inside quotes can be expanded by sh;
    forbidden find actions are also checked after unquoting.
    """
    def refuse() -> None:
        raise PermissionError(f"Comando adb no permitido: {command}")

    bare = _SHLEX_QUOTED.sub("Q", command)
    if SHELL_FORBIDDEN_CHARS.search(bare):
        refuse()
    if SHELL_FORBIDDEN_TOKENS & set(shlex.split(command)):
        refuse()
    for segment in bare.split("|"):
        tokens = segment.split()
        if not tokens or tokens[0] not in SHELL_ALLOWED:
            refuse()
        if tokens[0] == "xargs":
            prog = next((t for t in tokens[1:] if not t.startswith("-") and not t.isdigit()), None)
            if prog not in XARGS_ALLOWED:
                refuse()


def _check_adb_args(args: list[str]) -> None:
    """Allow only devices, a validated shell command, or pull -a <phone> <pc>."""
    if args[0] == "shell":
        if len(args) != 2:
            raise PermissionError("adb shell solo admite un comando")
        check_shell_command(args[1])
    elif args[0] == "pull":
        if len(args) != 4 or args[1] != "-a":
            raise PermissionError("adb pull solo admite: pull -a <origen> <destino>")
    elif args != ["devices"]:
        raise PermissionError(f"Subcomando adb no permitido: {args[0]}")


def run_adb(args: list[str], ok_codes: tuple[int, ...] = (0,)) -> str:
    """Run a read-only adb subcommand on the selected device and return its stdout.

    Any exit code outside ok_codes (device gone, cable unplugged…) raises; stderr of an accepted
    run is shown as a warning so partial results are never silent.
    """
    _check_adb_args(args)
    target = ["-s", _serial] if _serial and args[0] != "devices" else []
    res = subprocess.run([adb_path(), *target, *args], capture_output=True)
    err = res.stderr.decode("utf-8", "replace").strip()
    if res.returncode not in ok_codes:
        raise RuntimeError(f"adb {args[0]} falló (código {res.returncode}): {err}")
    if err and args[0] == "shell":
        print(f"\n  [AVISO] {err[:500]}", file=sys.stderr)
    return res.stdout.decode("utf-8", "replace").replace("\r", "")


def ensure_device() -> None:
    """Select the single authorized device, or exit explaining what is connected."""
    global _serial
    lines = [l for l in run_adb(["devices"]).splitlines() if l.strip() and not l.startswith("List of")]
    ready = [l.split("\t")[0] for l in lines if l.strip().endswith("\tdevice")]
    if len(ready) != 1:
        print("[ERROR] Necesito exactamente un teléfono conectado y autorizado.")
        print("        Activa la depuración USB y acepta el aviso en el teléfono.")
        print("\n".join(f"        {l}" for l in lines))
        sys.exit(1)
    _serial = ready[0]


def phone_sha256(paths: list[str]) -> dict[str, str]:
    """Hash files on the phone itself (sha256sum), so nothing has to be transferred to compare."""
    hashes = {}
    total = len(paths)
    for i in range(0, total, HASH_BATCH):
        batch = paths[i:i + HASH_BATCH]
        # exit 1 = some file vanished; its hash is missing and the file is simply copied
        out = run_adb(["shell", "sha256sum " + " ".join(shlex.quote(p) for p in batch)], ok_codes=(0, 1))
        for line in out.splitlines():
            if len(line) > 66:
                hashes[line[66:]] = line[:64]
        print(f"\r  teléfono: {min(i + HASH_BATCH, total)}/{total}", end="", flush=True)
    if paths:
        print()
    return hashes


# ---------------------------------------------------------------------------
# Escaneo
# ---------------------------------------------------------------------------

def _source_of(rel: PurePosixPath) -> tuple[str, str] | None:
    """Return the most specific (source, kind) whose root contains rel."""
    matches = [(src, kind) for src, kind in PHONE_SOURCES
               if rel.is_relative_to(PurePosixPath(src))]
    return max(matches, key=lambda m: len(m[0])) if matches else None


def _parse_phone_line(line: str) -> PhoneFile | None:
    """Turn one 'size mtime path' stat line into a PhoneFile, or None if it must be ignored."""
    parts = line.split(" ", 2)
    if len(parts) != 3 or not parts[0].isdigit():
        return None
    path = PurePosixPath(parts[2])
    if not path.is_relative_to(PHONE_ROOT) or path.suffix.lower() not in MEDIA_EXTENSIONS:
        return None
    rel = path.relative_to(PHONE_ROOT)
    if any(p.startswith(".") or p in PHONE_SKIP_DIRS for p in rel.parts):
        return None
    found = _source_of(rel)
    if not found:
        return None
    source, kind = found
    folder = str(rel.parent.relative_to(source)) if rel.parent != PurePosixPath(source) else ""
    return PhoneFile(str(path), source, folder, kind, int(parts[0]))


def scan_phone() -> list[PhoneFile]:
    """List media files under every PHONE_SOURCES root (read-only find + stat)."""
    roots = " ".join(shlex.quote(str(PHONE_ROOT / src)) for src, _ in PHONE_SOURCES)
    out = run_adb(["shell", f"find {roots} -type f -print0 | xargs -0 -n 500 stat -c '%s %Y %n'"],
                  ok_codes=(0, XARGS_PARTIAL_FAILURE))
    files = {}
    for line in out.splitlines():
        pf = _parse_phone_line(line)
        if pf:
            files[pf.path] = pf  # roots overlap (Pictures ⊃ Gallery): keep one entry per path
    if not files:
        raise RuntimeError("el teléfono no devolvió ninguna foto/vídeo; no sigo para no dar nada por respaldado")
    return list(files.values())


def scan_disk(disk_root: Path) -> list[dict]:
    """Scan every top-level folder of the disk except system and cleaner work folders."""
    files = []
    for entry in sorted(disk_root.iterdir()):
        if entry.name in DISK_SKIP_DIRS:
            continue
        if entry.is_dir():
            files.extend(scan_dir(entry))
        elif entry.is_file():
            files.append({"path": entry, "name": entry.name.lower(),
                          "name_orig": entry.name, "size": entry.stat().st_size})
    return [f for f in files
            if not DISK_SKIP_ANYWHERE & {p.lower() for p in f["path"].relative_to(disk_root).parts[:-1]}]


# ---------------------------------------------------------------------------
# Comparación
# ---------------------------------------------------------------------------

def _prefer(paths: list[Path], organized: Path) -> str:
    """Pick the match inside the organized folder when there is one."""
    inside = [p for p in paths if p.is_relative_to(organized)]
    return str((inside or paths)[0])


def _resolve_by_hash(ambiguous: list[PhoneFile], by_size: dict, organized: Path) -> list[ImportItem]:
    """Decide files whose size (but not name) exists on disk by comparing SHA-256."""
    if not ambiguous:
        return []
    print(f"\n  Verificando {len(ambiguous)} posibles renombradas por SHA-256...")
    phone_hashes = phone_sha256([pf.path for pf in ambiguous])
    disk_cands = [f for size in {pf.size for pf in ambiguous} for f in by_size[size]]
    hash_candidates(disk_cands, "disco")
    disk_by_hash = defaultdict(list)
    for f in disk_cands:
        if f["hash"]:
            disk_by_hash[f["hash"]].append(f["path"])
    items = []
    for pf in ambiguous:
        matches = disk_by_hash.get(phone_hashes.get(pf.path, ""))
        if matches:
            items.append(ImportItem(pf, ON_DISK, _prefer(matches, organized), reason="mismo contenido, otro nombre"))
        else:
            items.append(ImportItem(pf, TO_COPY))
    return items


def classify(phone_files: list[PhoneFile], disk_files: list[dict], organized: Path) -> list[ImportItem]:
    """Mark each phone file as already on disk (same name+size, or same SHA-256) or pending copy."""
    by_name_size = defaultdict(list)
    by_size = defaultdict(list)
    for f in disk_files:
        by_name_size[(f["name"], f["size"])].append(f["path"])
        by_size[f["size"]].append(f)
    items, ambiguous = [], []
    for pf in phone_files:
        matches = by_name_size.get((pf.name.lower(), pf.size))
        if matches:
            items.append(ImportItem(pf, ON_DISK, _prefer(matches, organized), reason="mismo nombre y tamaño"))
        elif pf.size in by_size:
            ambiguous.append(pf)
        else:
            items.append(ImportItem(pf, TO_COPY))
    return items + _resolve_by_hash(ambiguous, by_size, organized)


def mark_phone_duplicates(items: list[ImportItem]) -> list[ImportItem]:
    """Copy each pending file once even if it sits in several phone folders (albums win)."""
    order = {src: i for i, (src, _) in enumerate(PHONE_SOURCES)}
    seen = {}
    result = []
    for it in sorted(items, key=lambda i: (order[i.phone.source], i.phone.path)):
        key = (it.phone.name.lower(), it.phone.size)
        if it.status == TO_COPY and key in seen:
            result.append(replace(it, status=PHONE_DUP, reason=f"igual que {seen[key]}"))
            continue
        if it.status == TO_COPY:
            seen[key] = it.phone.path
        result.append(it)
    return result


# ---------------------------------------------------------------------------
# Destinos
# ---------------------------------------------------------------------------

def safe_name(part: str) -> str:
    """Make one path component valid on Windows (invalid chars, reserved names, trailing dot/space)."""
    clean = WINDOWS_INVALID_CHARS.sub("_", part).rstrip(" .") or "_"
    return clean + "_" if clean.split(".")[0].lower() in WINDOWS_RESERVED else clean


def _safe_rel(posix_rel: str) -> Path:
    """Convert a phone-relative folder into a Windows-safe relative Path."""
    return Path(*(safe_name(p) for p in PurePosixPath(posix_rel).parts)) if posix_rel else Path()


def choose_folder(group: list[ImportItem], organized: Path, inbox: Path, today: str) -> tuple[Path, str]:
    """Propose the disk folder for a phone folder.

    Albums go to the majority folder of their backed-up files, else the same path. Camera and
    other sources (WhatsApp, screenshots...) always go to the inbox: their files are scattered
    across curated albums, so a majority vote would dump the whole folder into one of them.
    """
    first = group[0].phone
    if first.kind == "camera":
        return inbox / f"{CAMERA_INBOX_PREFIX}{today}", "cámara -> bandeja"
    if first.kind == "album":
        votes = Counter(str(Path(i.disk_match).parent) for i in group
                        if i.status == ON_DISK and Path(i.disk_match).is_relative_to(organized))
        if votes:
            folder, n = votes.most_common(1)[0]
            return Path(folder), f"ya hay {n} de esta carpeta ahí"
        same = organized / _safe_rel(first.folder)
        return same, "misma ruta" if same.is_dir() else "carpeta nueva"
    rel = _safe_rel(first.source) / _safe_rel(first.folder)
    return inbox / f"{OTHER_INBOX_PREFIX}{today}" / rel, "sin equivalente -> bandeja"


def choose_folders(items: list[ImportItem], organized: Path, inbox: Path, today: str) -> dict:
    """Propose a destination for every phone folder that has files to copy."""
    groups = defaultdict(list)
    for it in items:
        groups[it.group].append(it)
    return {key: choose_folder(group, organized, inbox, today)
            for key, group in sorted(groups.items())
            if any(i.status == TO_COPY for i in group)}


def _ask_destination(folder: Path, reason: str, disk_root: Path) -> tuple[Path | None, str]:
    """Ask until the user accepts, skips, or gives a folder inside the disk (relative = from disk root)."""
    while True:
        ans = ask(f"    Enter = aceptar · {SKIP_ANSWER} = no copiar · o escribe otra carpeta").strip().strip('"')
        if not ans:
            return folder, reason
        if ans == SKIP_ANSWER:
            return None, "saltada por el usuario"
        chosen = Path(ans) if Path(ans).is_absolute() else disk_root / ans
        if chosen.resolve().is_relative_to(disk_root.resolve()):
            return chosen, "elegida por el usuario"
        print(f"    [!] Tiene que estar dentro de {disk_root}")


def confirm_folders(items: list[ImportItem], decisions: dict, disk_root: Path) -> dict:
    """Let the user accept, change or skip the proposed destination of each phone folder."""
    pending = defaultdict(list)
    for it in items:
        if it.status == TO_COPY:
            pending[it.group].append(it)
    confirmed = {}
    print("\nDestino propuesto para cada carpeta del teléfono con fotos nuevas:")
    for key, (folder, reason) in decisions.items():
        group = pending[key]
        size = sum(i.phone.size for i in group)
        label = "/".join(p for p in key if p)
        print(f"\n  {label}  ({len(group)} nuevas, {fmt_size(size)})")
        print(f"    -> {folder}   [{reason}]")
        confirmed[key] = _ask_destination(folder, reason, disk_root)
    return confirmed


def _unique_dest(folder: Path, name: str, taken: set[str]) -> tuple[Path, bool]:
    """Return a free file path in folder (never an existing one) and whether it had to be renamed."""
    name = safe_name(name)
    candidate = folder / name
    stem, suffix = Path(name).stem, Path(name).suffix
    n = 2
    while candidate.exists() or str(candidate).lower() in taken:
        candidate = folder / f"{stem} ({n}){suffix}"
        n += 1
    taken.add(str(candidate).lower())
    return candidate, n > 2


def assign_destinations(items: list[ImportItem], decisions: dict) -> list[ImportItem]:
    """Give every file to copy its final disk path, adding ' (n)' on name collisions."""
    taken: set[str] = set()
    result = []
    for it in items:
        if it.status != TO_COPY:
            result.append(it)
            continue
        folder, reason = decisions[it.group]
        if folder is None:
            result.append(replace(it, status=SKIPPED, reason=reason))
            continue
        dest, renamed = _unique_dest(folder, it.phone.name, taken)
        result.append(replace(it, dest=str(dest), reason=reason + (" · renombrada por colisión" if renamed else "")))
    return result


# ---------------------------------------------------------------------------
# Plan y copia
# ---------------------------------------------------------------------------

def write_plan(items: list[ImportItem], output: Path) -> None:
    """Write the import plan (one row per phone file) as CSV."""
    with open(output, "w", newline="", encoding=PLAN_ENCODING) as f:
        writer = csv.DictWriter(f, fieldnames=PLAN_FIELDS)
        writer.writeheader()
        for it in sorted(items, key=lambda i: (i.status, i.phone.path)):
            writer.writerow({"status": it.status, "phone_path": it.phone.path,
                             "size_bytes": it.phone.size, "size_fmt": fmt_size(it.phone.size),
                             "dest_path": it.dest, "disk_match": it.disk_match, "reason": it.reason})


def print_summary(items: list[ImportItem]) -> None:
    """Print how many files fall in each status and how much will be copied."""
    counts = Counter(i.status for i in items)
    to_copy = sum(i.phone.size for i in items if i.status == TO_COPY)
    print(f"\n{'=' * 55}")
    print(f"  Ya en el disco:             {counts[ON_DISK]}")
    print(f"  Repetidas en el teléfono:   {counts[PHONE_DUP]}")
    print(f"  Omitidas por ti:            {counts[SKIPPED]}")
    print(f"  A copiar:                   {counts[TO_COPY]} ({fmt_size(to_copy)})")
    print(f"{'=' * 55}")


def _already_copied(dest: Path, size: int) -> bool:
    """True when dest or one of its ' (n)' variants already holds a file of this size."""
    candidate, n = dest, 2
    while candidate.exists():
        if candidate.stat().st_size == size:
            return True
        candidate = dest.with_name(f"{dest.stem} ({n}){dest.suffix}")
        n += 1
    return False


def _free_part(final: Path) -> Path:
    """Return a not-yet-existing .part path next to final; leftovers are never reused or overwritten."""
    part, n = final.with_name(final.name + PART_SUFFIX), 2
    while part.exists():
        part = final.with_name(f"{final.name}{PART_SUFFIX}{n}")
        n += 1
    return part


def copy_one(phone_path: str, dest: Path, size: int) -> bool:
    """Pull one file into a .part next to its destination, check its size and rename it.

    Never overwrites or deletes anything: a bad .part is left in place and reported.
    Returns False when the file was already copied (plan re-run after an interruption).
    """
    if _already_copied(dest, size):
        return False
    final, _ = _unique_dest(dest.parent, dest.name, set())
    part = _free_part(final)
    final.parent.mkdir(parents=True, exist_ok=True)
    run_adb(["pull", "-a", phone_path, str(part)])
    if part.stat().st_size != size:
        raise RuntimeError(f"tamaño distinto tras copiar; queda {part} para que lo revises")
    if final.exists():  # POSIX rename would overwrite silently
        raise RuntimeError(f"{final} apareció durante la copia; queda {part}")
    part.rename(final)
    return True


def _enough_space(rows: list[dict]) -> bool:
    """Check free space on every destination drive for the rows still to copy."""
    need = defaultdict(int)
    for r in rows:
        need[Path(r["dest_path"]).anchor] += int(r["size_bytes"])
    ok = True
    for drive, total in need.items():
        free = shutil.disk_usage(drive).free
        print(f"  {drive} necesita {fmt_size(total)} · libre {fmt_size(free)}")
        if total + FREE_SPACE_MARGIN > free:
            print(f"[ERROR] No hay espacio suficiente en {drive}")
            ok = False
    return ok


def execute_import(csv_path: Path, confirm: bool = True) -> None:
    """Copy the COPIAR rows of an import plan from the phone to the disk."""
    with open(csv_path, newline="", encoding=PLAN_ENCODING) as f:
        rows = [r for r in csv.DictReader(f) if r["status"] == TO_COPY]
    pending = [r for r in rows if not _already_copied(Path(r["dest_path"]), int(r["size_bytes"]))]
    print(f"\n  En el plan: {len(rows)} · ya copiados: {len(rows) - len(pending)} · pendientes: {len(pending)}")
    if not pending or not _enough_space(pending):
        return
    if confirm and ask("¿Copiar ahora? En el teléfono no se modifica nada. [s/N]", "N").lower() != "s":
        print("Cancelado.")
        return
    ensure_device()
    copied = errors = 0
    for i, r in enumerate(pending, 1):
        print(f"\r  {i}/{len(pending)} — {Path(r['dest_path']).name[:50]:<50}", end="", flush=True)
        try:
            copied += copy_one(r["phone_path"], Path(r["dest_path"]), int(r["size_bytes"]))
        except (RuntimeError, OSError) as e:
            print(f"\n  [ERROR] {r['phone_path']}: {e}")
            errors += 1
    print(f"\n\nCopiados: {copied} | Errores: {errors}")
    if errors:
        print(f"Los archivos {PART_SUFFIX} que queden son copias incompletas: no se borran, revísalos tú.")


# ---------------------------------------------------------------------------
# Entradas
# ---------------------------------------------------------------------------

def _ask_subdir(root: Path, label: str, default: str, must_exist: bool) -> Path:
    """Ask for a folder inside the disk root, defaulting to a known name."""
    while True:
        folder = root / ask(f"{label} (dentro de {root})", default).strip('"')
        if not must_exist or folder.is_dir():
            return folder
        print(f"  [!] No existe: {folder}")


def analyze(disk_root: Path, organized: Path) -> list[ImportItem]:
    """Scan phone and disk and classify every phone file."""
    print("\n[1/3] Listando el teléfono (solo lectura)...")
    phone_files = scan_phone()
    print(f"      {len(phone_files)} fotos/vídeos")
    print(f"\n[2/3] Escaneando el disco: {disk_root}")
    disk_files = scan_disk(disk_root)
    print(f"      {len(disk_files)} archivos")
    print("\n[3/3] Comparando por nombre y tamaño...")
    return mark_phone_duplicates(classify(phone_files, disk_files, organized))


def interactive_import() -> None:
    """Guided flow: analyze, confirm destinations per folder, write the plan and optionally copy."""
    print("\n" + "=" * 55)
    print("  IMPORTAR DEL TELÉFONO (solo lectura en el teléfono)")
    print("=" * 55)
    ensure_device()
    disk_root = ask_dir("\nRaíz del disco externo (p.ej. E:\\)")
    organized = _ask_subdir(disk_root, "Carpeta organizada", DEFAULT_ORGANIZED, must_exist=True)
    inbox = _ask_subdir(disk_root, "Bandeja de pendientes", DEFAULT_INBOX, must_exist=False)
    today = date.today().isoformat()

    try:
        items = analyze(disk_root, organized)
    except RuntimeError as e:
        print(f"\n[ERROR] {e}")
        sys.exit(1)
    decisions = confirm_folders(items, choose_folders(items, organized, inbox, today), disk_root)
    items = assign_destinations(items, decisions)

    plan, _ = _unique_dest(disk_root, f"{PLAN_PREFIX}{today}.csv", set())
    write_plan(items, plan)
    print_summary(items)
    print(f"\n  Plan: {plan}")
    if ask("\n¿Copiar ahora? En el teléfono no se modifica nada. [s/N]", "N").lower() == "s":
        execute_import(plan, confirm=False)
    else:
        print(f'\nCuando quieras: python phone_import.py --execute "{plan}"')


def main() -> None:
    parser = argparse.ArgumentParser(description="Importa al disco las fotos del teléfono que faltan.")
    parser.add_argument("--execute", type=Path, metavar="CSV", help="Copia las filas COPIAR de un plan")
    args = parser.parse_args()
    if args.execute:
        execute_import(args.execute)
    else:
        interactive_import()


if __name__ == "__main__":
    main()
