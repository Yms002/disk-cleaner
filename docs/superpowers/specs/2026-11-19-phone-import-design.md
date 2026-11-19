# Phone import (modo `import`) — diseño (BORRADOR, pendiente de revisión)

Estado: **implementado** (`phone_import.py`), pendiente de prueba real con el teléfono conectado.

## Objetivo

Copiar del teléfono Android (Xiaomi 15T Pro, HyperOS) al disco externo (`E:`) solo las fotos/vídeos que no estén ya en el disco, colocándolas en la carpeta correcta. **Nunca escribir ni borrar nada en el teléfono. Nunca sobrescribir ni borrar nada en el disco.**

## Decisiones tomadas

| Tema | Decisión |
|---|---|
| Ubicación | Nuevo modo `import` en este repo. Sacar utilidades comunes (`scan_dir`, `hash_candidates`, `fmt_size`, `ask`…) a un módulo para no superar 800 líneas en `cleaner.py` (hoy 732). |
| Acceso al teléfono | `adb` (platform-tools 37.0.3 instalado vía winget). Sin copia previa al PC (falta espacio). |
| Seguridad teléfono | Un único wrapper de adb con lista blanca: `shell` solo `find`, `stat`, `sha256sum`, `xargs`; más `pull`. Cualquier otro comando → excepción antes de ejecutar. |
| Seguridad disco | Solo crea archivos. Copia a `.part`, verifica tamaño (y hash si se calculó), renombra. Colisión de nombre con contenido distinto → `nombre (2).ext`, marcado en el informe. Comprobar espacio libre antes. |
| Orígenes | `Pictures/Gallery/owner/` (álbumes, espejo de `E:\Fotos_Organizadas`), `DCIM/Camera`, WhatsApp imágenes/vídeo (`Android/media/com.whatsapp/WhatsApp/Media/`), Screenshots y otros de `Pictures/` + `Movies/`. Excluir `.thumbnails`, `.globalTrash`, `.trashed-*`, `.nomedia`, `.Statuses`, `.Links`. Lista en constante. |
| "Ya está en el disco" | Mismo nombre + tamaño ⇒ igual (sin hash). Hash SHA-256 solo para mismo tamaño y distinto nombre (renombradas). Hash en el teléfono con `adb shell sha256sum`, en el disco local. |
| Foto ya en el disco en otra carpeta | Saltar y listar en el informe (no preguntar, no mover). |
| Destino de archivos nuevos (álbumes y otros) | Por carpeta del teléfono: (1) carpeta de `Fotos_Organizadas` donde ya está la mayoría de su contenido; (2) álbumes: misma ruta relativa bajo `Fotos_Organizadas` (exista o no). Otros orígenes (WhatsApp, Screenshots…) sin mayoría → `ToREVIEWFotos\Import_AAAA-MM-DD\<origen>\<carpeta>` para no llenar las organizadas. Plan revisable por carpeta antes de copiar. "Ya está en el disco" se busca en todo `E:` (salvo `$RECYCLE.BIN` y `System Volume Information`). |
| Destino `DCIM/Camera` | Bandeja `E:\ToREVIEWFotos\Camera_AAAA-MM-DD\` (fecha del import). |
| Flujo | Analizar → confirmación por carpeta en terminal → plan CSV (`E:\import_plan_AAAA-MM-DD.csv`) → copiar ahora o luego con `python phone_import.py --execute PLAN.csv`. Sin HTML: los archivos están en el teléfono y no hay miniaturas locales. |
| Implementación | `phone_import.py` (importa utilidades de `cleaner.py`); opción 5 del menú de `cleaner.py`. adb desde `$ADB_PATH` o PATH. |

## Casos contemplados

1. Carpeta nueva → se crea con sus archivos.
2. Archivos nuevos en carpeta existente → a esa carpeta.
3. Ya respaldada en otra carpeta → saltar + listar.
4. Mismo nombre, contenido distinto → copia con sufijo, marcada.
5. Mismo contenido en varias carpetas del teléfono → copiar una vez.
6. Live photos / ráfagas (`MVIMG_`, `IMG_..._1`) → mismo destino que su grupo.
7. Copia interrumpida → `.part` nunca cuenta como respaldada.
8. Recomprimidas (WhatsApp) → NO detectables por hash; se copiarán como nuevas (limitación aceptada).

## Datos de entorno (2026-11-19)

- adb: `C:\Users\yeray\AppData\Local\Microsoft\WinGet\Packages\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe\platform-tools\adb.exe` (alias `adb` en shells nuevos). Dispositivo `2506BPN68G` (klimt_eea).
- Teléfono: Gallery/owner ~47,5k archivos / 317 GB; DCIM/Camera 5.938 / 36 GB; WhatsApp ~25 GB. Toybox con `sha256sum`, `stat`, `find`, `xargs`. `find -exec stat {} +` falla por "Argument list too long" → usar `xargs -0 -n 500`.
- Disco `E:`: `Fotos_Organizadas` 52.480 archivos / 306 GB; `ToREVIEWFotos` 5.623 / 28 GB. 251 GB libres.

## Pendiente antes de implementar

- Yeray reorganiza el teléfono (checklist en la conversación del 2026-11-19).
- Revisar y aprobar este spec → `writing-plans`.
- `cleaner.py` tiene cambios sin commitear (IGNORED_DIRS, miniaturas, textos de ayuda) que conviene commitear antes de empezar.
