---
name: media-extract
description: Extrae y amplía el contenido de videos y grabaciones: descarga (TikTok, colecciones de TikTok, YouTube, Instagram -reels, posts y carruseles de fotos-, listas, enlaces web con video, archivos locales), saca metadatos, audio, transcripción con marcas de tiempo (subtítulos de la plataforma o Whisper local) y fotogramas clave con hojas de contacto, y luego Claude redacta apuntes ampliados. Úsala cuando el usuario quiera ver, resumir, transcribir, analizar o ampliar videos de su colección o favoritos de TikTok, videos de YouTube, reels o publicaciones de Instagram, enlaces de internet, clases o grabaciones de clase, o pida "extraer la información", "el audio", "las imágenes" o "apuntes" de un video.
---

# media-extract: del video a apuntes ampliados

Dos fases: **(1) extracción** con el script (descarga, audio, transcripción, fotogramas)
y **(2) ampliación**, que haces tú leyendo lo extraído y mirando los fotogramas.

Script (desde la raíz del repositorio; si falta `.venv`, ejecuta `scripts/setup.sh`):

```bash
.venv/bin/python .claude/skills/media-extract/scripts/media_extract.py ENTRADAS... -o media/<slug>
```

En Windows: `.venv\Scripts\python .claude\skills\media-extract\scripts\media_extract.py ...`

## 0. Qué procesar

Si el usuario no dio ningún enlace, archivo ni colección, **pregúntale** qué quiere
procesar antes de ejecutar nada. `slug` = nombre corto en minúsculas con guiones (tema,
nombre de la colección o de la materia).

| Entrada | Cómo pasarla |
|---|---|
| Video de TikTok | `https://www.tiktok.com/@usuario/video/123…` (también enlaces cortos `vm.tiktok.com/…`) |
| Colección de TikTok | `https://www.tiktok.com/@usuario/collection/<nombre>-<id>` |
| Perfil de TikTok | `https://www.tiktok.com/@usuario` (usa `-n` para limitar) |
| YouTube | video, Short o lista de reproducción (`-n` limita la lista) |
| Instagram | reel, video o post: `https://www.instagram.com/reel/…` o `/p/…` (casi siempre pide sesión: ver §1) |
| Publicación de fotos | carrusel de Instagram o fotos de TikTok: si yt-dlp no encuentra video, el script usa **gallery-dl** solo; las fotos quedan en `images/` y cuentan como fotogramas |
| Otro enlace de internet | cualquier página con video que yt-dlp reconozca (Vimeo, Facebook, Instagram, X, Drive público, `.mp4` directo, ~1800 sitios) |
| Clase grabada / archivo local | ruta a `.mp4 .mkv .mov .webm .mp3 .m4a .wav …` o a una carpeta (procesa todos) |
| Lista mixta | un `.txt` con una URL o ruta por línea (`#` = comentario) |
| Favoritos o "Me gusta" de TikTok | JSON de "Descargar tus datos" de TikTok + `--json-section "Favorite Videos"` (o `"Like List"`) |

Si un enlace es un artículo o página **sin video** (el script falla con "Unsupported
URL"), léelo con la herramienta de lectura web en lugar de este script.

## 1. Cuenta de TikTok o Instagram (solo si hace falta)

Los videos públicos de TikTok y YouTube no necesitan sesión; Instagram casi siempre la pide. Las colecciones privadas, los videos con
restricción y TikTok cuando pide verificación sí. **Nunca pidas la contraseña ni las
cookies en el chat, y nunca leas, muestres ni copies el archivo de cookies**: el script
se lo pasa a yt-dlp directamente.

Dos formas de usar la sesión del usuario (explícale la que aplique):

- **Claude Code en su computadora:** `--cookies-from-browser firefox` (o `edge`,
  `chrome`, `brave`, `safari`) usando el navegador donde ya tiene abierto TikTok. En
  Windows, Chrome y Edge suelen fallar por su cifrado de cookies: Firefox es lo más
  fiable; si el navegador está abierto y da error, que lo cierre y reintente.
- **Archivo `cookies.txt`:** con la extensión "Get cookies.txt LOCALLY" en tiktok.com
  (con la sesión iniciada) exporta el archivo y guárdalo en
  `~/.config/media-extract/cookies.txt` (Windows:
  `C:\Users\<usuario>\.config\media-extract\cookies.txt`). El script lo usa solo si
  existe; también vale `--cookies RUTA` o la variable `MEDIA_EXTRACT_COOKIES`. Fuera del
  repositorio siempre. Es la llave de la cuenta: caduca y se puede revocar cerrando sesión.

Enlace de una colección: TikTok → Perfil → pestaña Favoritos (marcador) → Colecciones →
abrir la colección → Compartir → Copiar enlace. Los Favoritos que **no** están en una
colección, y los "Me gusta", no tienen URL de lista: usa el JSON de "Descargar tus datos"
(Ajustes → Cuenta → Descargar tus datos, formato JSON) o pide al usuario que los mueva a
una colección.

Si yt-dlp responde "login required", "requiring login" o un captcha: faltan cookies o
caducaron. Las publicaciones de fotos (carruseles) se descargan con gallery-dl automáticamente; si
también falla, dilo y muestra el error.

## 2. Ver antes de descargar (colecciones y listas)

```bash
.venv/bin/python .claude/skills/media-extract/scripts/media_extract.py "<URL colección>" -o media/<slug> --list-only
```

Di cuántos videos tiene y confirma con el usuario si son muchos (más de ~30) o si son
grabaciones largas, porque la transcripción local tarda.

## 3. Extraer

```bash
.venv/bin/python .claude/skills/media-extract/scripts/media_extract.py "<entrada>" [más…] -o media/<slug> [opciones]
```

| Situación | Opciones |
|---|---|
| Por defecto | transcripción: subtítulos del autor o automáticos del idioma original si existen; si no, Whisper `small` |
| Clase o grabación larga en español | `--language es` (evita errores de detección); `--model medium` si el audio es malo |
| Prisa / computadora lenta | `--model base` |
| Máxima calidad (o hay GPU) | `--model large-v3` o `--model turbo` |
| Diapositivas o pizarra que cambian seguido | `--frame-step 10` y, si hace falta, `--frames 60` |
| Solo el audio / podcast | `--no-frames` |
| Forzar Whisper aunque haya subtítulos | `--transcribe always` |
| Conservar el video descargado | `--keep-video` |
| Reprocesar algo ya extraído | `--force` (si no, lo ya hecho se omite y se puede reanudar) |

Tiempo aproximado de Whisper en CPU: `small` ≈ 1/3 de la duración del audio
(`base` ≈ 1/8, `medium` ≈ 1×). La primera vez se descarga el modelo (75 MB–3 GB). Ejecuta
grabaciones largas en segundo plano y avisa al usuario del avance con una línea breve.

Salida (`media/<slug>/`):

```
index.md / index.json          un renglón por video (y los fallidos con su error)
<plataforma>-<id>/  o  local-<nombre>/
  ficha.md                     título, autor, fecha, vistas, me gusta, descripción, etiquetas, música, capítulos, avisos
  metadata.json                todo lo anterior + lista de fotogramas
  transcript.md                transcripción en párrafos con [m:ss]; también .srt y .json
  audio.mp3                    pista de audio
  frames/NN_MMmSSs.jpg         fotogramas clave sin duplicados, nombrados por su tiempo
  contact_sheet_N.jpg          hojas con 12 fotogramas y su marca de tiempo
  images/                      fotos de publicaciones de fotos (carruseles), si las hay
```

Muestra `index.md` al usuario y menciona los fallidos con su motivo. No inventes
contenido de un video que falló.

## 4. Ampliar (tu parte)

Para cada video, en este orden:

1. Lee `ficha.md` y `transcript.md`.
2. **Mira las hojas de contacto** (y en publicaciones de fotos, cada imagen de `images/`) (`contact_sheet_*.jpg`) con la herramienta de lectura de
   imágenes. Abre los fotogramas individuales (`frames/…`) cuando haya texto en pantalla,
   diapositivas, fórmulas, diagramas o pizarra que leer con detalle.
3. Escribe `ampliado.md` en la carpeta del video, en el idioma del usuario:

```markdown
# <título>
> <autor> · <fecha> · <duración> · <enlace o archivo>

## Resumen
3–5 líneas: de qué trata y cuál es el mensaje principal.

## Ideas clave
- [m:ss] idea… (una viñeta por idea, con su marca de tiempo)

## Lo que se ve
Escenas, texto en pantalla, diapositivas, fórmulas, diagramas, gestos o demostraciones
relevantes, citando el fotograma ([m:ss]). Transcribe el texto importante de las imágenes.

## Ampliación
Desarrolla cada concepto con más profundidad que el video: contexto, explicación paso a
paso, ejemplos, fórmulas, datos y aplicaciones. Marca con **Complemento:** todo lo que
añades tú y no dice el video.

## Verificación
Afirmaciones dudosas, incompletas o incorrectas del video, con la corrección. Si no hay,
dilo.

## Glosario
## Preguntas de repaso
## Para profundizar
Solo fuentes reales (si buscas en la web, enlaces que hayas abierto); nunca inventes
referencias.
```

Reglas: distingue siempre lo que dice el video de lo que añades; no inventes citas; si un
tramo de la transcripción es ininteligible o Whisper parece haberse equivocado (nombres,
términos técnicos), corrígelo por contexto y señálalo. Si no hubo transcripción (video
sin voz, solo música), apóyate en los fotogramas, la descripción y la música de la ficha.

Con varios videos (una colección, un curso), escribe además `media/<slug>/informe.md`:
temas comunes, ideas principales por video (tabla con enlace), contradicciones, lo que
falta cubrir y una síntesis ampliada. Para clases, ordénalo como apuntes de la materia.

## 5. Encadenar con NotebookLM (opcional)

NotebookLM no acepta enlaces de TikTok ni archivos de video locales; súbele las
transcripciones (y los apuntes ampliados) como archivos, con la habilidad `notebooklm`:

```bash
.venv/bin/notebooklm source add media/<slug>/<item>/transcript.md --type file --title "<título>" -n <nb> --json
```

Los videos de YouTube se pueden subir también por URL (`nlm_ingest.py --url …`).

## Sesiones en la nube

En claude.ai/code la red del entorno suele bloquear TikTok, YouTube (`*.googlevideo.com`)
y huggingface.co (modelos de Whisper). Si ves `CONNECT tunnel failed, response 403`, es
la política de red del entorno: los archivos locales que el usuario suba sí se procesan
(salvo la primera descarga del modelo de Whisper), pero para TikTok y YouTube lo práctico
es usar esta habilidad en Claude Code en su computadora.
