# Pipeline de investigación: YouTube → NotebookLM

Este repositorio contiene tres habilidades de proyecto en `.claude/skills/`:

- `yt-research`: busca videos de YouTube con yt-dlp y extrae título, vistas, autor,
  duración y URL.
- `notebooklm`: crea cuadernos de NotebookLM, sube URLs como fuentes, pide análisis y
  genera entregables (infografías, presentaciones, tarjetas de estudio…) con
  notebooklm-py.
- `media-extract`: extrae el contenido de videos y grabaciones (TikTok y sus colecciones,
  YouTube, Instagram -incluidos carruseles de fotos-, enlaces web, clases grabadas locales): metadatos, audio, transcripción con marcas
  de tiempo y fotogramas clave; luego Claude redacta apuntes ampliados (`ampliado.md`).

Dependencias en `.venv` (se crean con `scripts/setup.sh`). Ejecuta todo desde la raíz del
repositorio.

## Regla: sin tema no hay investigación

Si el usuario pide una investigación sin indicar el tema (por ejemplo, deja literal
`[TU TEMA]` o no menciona ninguno), **pregúntale qué tema quiere investigar y espera su
respuesta** antes de ejecutar cualquier paso.

## Pipeline completo

Cuando el usuario pida "usa yt-research para encontrar N videos sobre X, envíalos a
NotebookLM, dame el análisis y crea una infografía…":

1. `slug` = tema en minúsculas con guiones; `mkdir -p research/<slug>`.
2. **yt-research**: busca los videos (para "recientes y en tendencia":
   `--period month --sort trending`), guarda `research/<slug>/videos.json` y muestra la
   tabla.
3. **notebooklm**: comprueba la sesión (`auth check --test --json`); si no hay sesión,
   detente y pide al usuario que ejecute `notebooklm login` en otra terminal.
4. **notebooklm**: `nlm_ingest.py` crea el cuaderno "Investigación: <tema>" con los
   videos; informa cuántas fuentes quedaron listas.
5. **notebooklm**: pide el análisis de hallazgos principales con `ask`, muéstralo y
   guárdalo en `research/<slug>/analisis.md`.
6. **notebooklm**: genera el entregable pedido usando el análisis como descripción
   (infografía manuscrita / pizarrón → `--style sketch-note`), espera y descárgalo en
   `research/<slug>/`.
7. Resume: videos encontrados, fuentes listas/fallidas, análisis, rutas de los archivos y
   enlace al cuaderno.

Mantén al usuario informado entre pasos con una línea breve; la generación puede tardar
varios minutos.

## Pipeline de extracción y ampliación (media-extract)

Cuando el usuario pida extraer, transcribir, resumir o ampliar videos (su colección de
TikTok, videos de YouTube, reels o posts de Instagram, enlaces, clases grabadas):

1. Si no indicó qué procesar, pregúntale. `slug` = nombre corto; salida en `media/<slug>/`.
2. Colecciones o listas: primero `--list-only` y di cuántos videos hay.
3. Ejecuta `media_extract.py` (TikTok privado o Instagram: cookies del navegador o
   `~/.config/media-extract/cookies.txt`; nunca pidas contraseñas ni leas las cookies).
4. Por cada video: lee `ficha.md` y `transcript.md`, mira `contact_sheet_*.jpg` (y los
   fotogramas con texto) y escribe `ampliado.md` con la plantilla de la habilidad.
5. Con varios videos, escribe `media/<slug>/informe.md`. Opcional: sube las
   transcripciones a NotebookLM como archivos.
6. Resume: procesados/fallidos, rutas de los archivos y hallazgos principales.
