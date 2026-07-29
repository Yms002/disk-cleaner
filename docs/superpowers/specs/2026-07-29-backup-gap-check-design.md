# Modo `missing`: comprobar qué falta respaldar

## Objetivo

`cleaner.py` ya compara una carpeta *referencia* (backup bien organizado) contra
una carpeta *destino*, pero solo en un sentido: marca para cuarentena los
archivos del destino que **ya** están en la referencia (para limpiar el
destino). Se añade el caso inverso: dado un backup existente (`ref`) y una
carpeta a analizar (`target`), detectar qué archivos de `target` **no** están
respaldados en `ref`, para decidir qué copiar al backup.

## Alcance

Tercer modo (`--mode missing`) dentro del mismo `cleaner.py`, reutilizando
`scan_dir`, `sha256`, `fmt_size`, `ask_dir`, `write_csv`/`write_html` (con
extensiones) y el patrón de ejecución en dos fases (informe → confirmación →
acción) que ya usan `mode_ref` y `mode_dedup`.

No se toca la lógica ni el comportamiento de `mode_ref` ni `mode_dedup`.

## Diseño

### 1. `mode_missing(target, ref, stage_dir) -> (rows, folder_totals)`

Misma mecánica que `mode_ref` (prefiltro por nombre/tamaño + confirmación por
SHA-256), pero con el conjunto de salida invertido:

- Un archivo de `target` se considera "ya respaldado" si su hash SHA-256
  coincide con el de **cualquier** archivo de `ref`, sin importar nombre ni
  ruta relativa (mismo criterio de matching que `mode_ref`).
- Se genera una fila con `action = "RESPALDAR"` por cada archivo de `target`
  sin match en `ref`.
- Por cada `folder_group` (carpeta relativa dentro de `target`), si el 100%
  de sus archivos no tienen match en `ref`, se marca `folder_fully_missing =
  true` en todas sus filas. Si falta solo una parte, se marca `false` y esa
  carpeta se trata archivo por archivo (sin ambigüedad ni umbrales
  configurables).

### 2. Informe (CSV + HTML)

**CSV** — mismas columnas que los modos existentes
(`action, path, name_orig, size_bytes, size_fmt, hash, quarantine_path,
ref_path, folder_group`) más dos nuevas:

- `stage_path`: ruta destino en la carpeta de staging (`to_backup/<ruta
  relativa a target>`).
- `folder_fully_missing`: `"true"` / `"false"`.

Para este modo, `quarantine_path` y `ref_path` quedan vacíos (no aplican).

**HTML** — mismo formato de grupos colapsables por carpeta (`<details>`),
ordenados por tamaño sin respaldar de mayor a menor. Cambios específicos del
modo `missing`:

- Las carpetas con `folder_fully_missing = true` se muestran primero, con un
  badge distinto ("📦 MOVER CARPETA ENTERA") y el texto "Toda la carpeta
  falta en referencia — considera moverla entera al backup".
- El resumen superior incluye: total de archivos sin respaldar, tamaño total
  pendiente de respaldo, y número de carpetas candidatas a mover enteras.

### 3. Ejecución (staging)

- Nueva función `stage_missing(csv_path)`, análoga a `execute_quarantine`
  pero:
  - Filtra filas con `action == "RESPALDAR"`.
  - Usa `shutil.copy2` (copia, preserva metadata) en vez de `shutil.move`.
  - Destino: `stage_path` de cada fila, dentro de `target.parent /
    "to_backup"` (mismo patrón que `target.parent / "quarantine"` ya usado
    para cuarentena).
  - **Ni `target` ni `ref` se modifican nunca.** Solo se crea/llena la
    carpeta de staging. El usuario mueve manualmente esa carpeta a su backup
    real cuando quiera.
- Nuevo flag CLI: `--execute-backup CSV` (paralelo a `--execute` existente).
- Modo interactivo: nueva opción 4 — "Comprobar qué falta respaldar (modo
  missing)", que pide `ref` y `target` (igual que la opción 1), genera el
  informe, y al final pregunta "¿Copiar a la carpeta de staging ahora?
  [s/N]" igual que las opciones 1/2 preguntan por la cuarentena.

## Fuera de alcance

- No hay copia automática directa a `ref` (el backup real) — solo a
  staging, para evitar cualquier riesgo de escribir en el backup por error.
- No hay umbral configurable para "carpeta completa" — es estrictamente
  100% o tratamiento archivo por archivo.
- No se modifica el comportamiento de `mode_ref` ni `mode_dedup`.
