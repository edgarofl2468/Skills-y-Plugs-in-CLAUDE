---
name: media-extract
description: Descarga videos de YouTube, TikTok, Instagram (reels, posts, carruseles) y otros 1800 sitios con yt-dlp/gallery-dl, y extrae su contenido para que Claude pueda "verlo" y "escucharlo" - audio MP3, transcripción con marcas de tiempo (subtítulos o Whisper local), fotogramas clave, hoja de contactos y metadatos (título, autor, vistas, likes, descripción). Úsala cuando el usuario pegue un enlace de video o pida ver, resumir, analizar, transcribir, sacar el audio, sacar imágenes o capturas de un video de YouTube, TikTok, Instagram, Facebook, X o un archivo local.
---

# media-extract: ver y escuchar videos de YouTube, TikTok e Instagram

Claude no reproduce video, pero con esta habilidad lo "ve": descarga el video, saca
fotogramas que Claude mira con la herramienta Read (las imágenes se ven), extrae el audio
y lo transcribe. Con eso puedes describir, resumir y analizar cualquier video.

## Ejecutar

Desde la raíz del repositorio (si falta `.venv`, ejecuta primero `scripts/setup.sh`):

```bash
.venv/bin/python .claude/skills/media-extract/scripts/media_extract.py "URL" [URL2 …] -o media
```

Acepta varias URLs o rutas de archivos locales. Por cada una crea
`media/<plataforma>-<id>/` con:

| Archivo | Contenido |
|---|---|
| `manifest.json` | título, autor, fecha, vistas, likes, comentarios, descripción, duración, rutas y la marca de tiempo de cada fotograma |
| `video.mp4` | el video (máx. 720p; `--no-keep-video` lo borra al final) |
| `audio.mp3` | pista de audio |
| `transcript.txt` / `.srt` | transcripción con marcas `[m:ss]` |
| `frames/frame_NNN.jpg` | fotogramas clave |
| `contact_sheet.jpg` | cuadrícula con todos los fotogramas en una sola imagen |
| `images/` | fotos de publicaciones de imágenes (carrusel de Instagram, fotos de TikTok) |
| `video.jpg`/`.webp` | miniatura |

## Opciones según la petición

| El usuario quiere | Opciones |
|---|---|
| resumen / análisis general | por defecto (12 fotogramas + transcripción) |
| ver todas las escenas, cortes, diapositivas | `--mode scene --frames 24` |
| solo el audio o la transcripción | `--frames 0` |
| solo imágenes, sin transcribir | `--transcript none` |
| transcripción más precisa | `--model medium` o `--model large-v3` (más lento) |
| idioma conocido | `--lang es` (evita errores de detección) |
| ahorrar disco | `--no-keep-video` |
| Instagram/TikTok privado o que pide login | `--cookies-from-browser chrome` (o `firefox`, `edge`, `safari`, `brave`) |

Transcripción (`--transcript auto`): usa los subtítulos de YouTube si existen (rápido y
exacto); si no, transcribe el audio con **faster-whisper** en local. La primera vez
descarga el modelo (`small` ≈ 480 MB, desde huggingface.co); después funciona sin red.

## Cómo "ver" el resultado

1. Lee `manifest.json` (metadatos, duración, marcas de tiempo de los fotogramas).
2. Mira `contact_sheet.jpg` con Read para una vista general; abre fotogramas sueltos de
   `frames/` cuando haga falta detalle (texto en pantalla, gráficos, rostros, productos).
3. Lee `transcript.txt` para lo que se dice.
4. Combina ambos: relaciona lo que se ve en cada fotograma con lo que se dice en esa
   marca de tiempo. Cita marcas `m:ss` en tu respuesta.

Muestra al usuario una línea por video (plataforma, título, duración, fotogramas, fuente
de la transcripción) y la carpeta de resultados. No inventes contenido que no aparezca en
los fotogramas o en la transcripción; si la transcripción falló, dilo.

## Errores frecuentes

- **"pide sesión" / login / private** (Instagram casi siempre, TikTok a veces): repetir
  con `--cookies-from-browser chrome`. Usa la sesión del navegador del usuario; nunca
  pidas su contraseña.
- **403 / CONNECT tunnel failed** en una sesión en la nube: la política de red del entorno
  no permite el sitio. Hay que permitir `youtube.com`, `googlevideo.com`, `tiktok.com`,
  `tiktokcdn.com`, `instagram.com`, `cdninstagram.com`, `fbcdn.net` y `huggingface.co`
  (para el modelo Whisper), o usar Claude Code en el equipo local.
- **yt-dlp desactualizado** (los sitios cambian a menudo): `scripts/setup.sh` lo actualiza.
- **ffmpeg no encontrado**: Mac `brew install ffmpeg`, Windows `winget install Gyan.FFmpeg`,
  Linux `sudo apt install ffmpeg`.

Descarga solo contenido que el usuario tenga derecho a usar (análisis, estudio, uso
personal); no redistribuyas videos ajenos.

## Encadenar con otras habilidades

- Videos encontrados con `yt-research`: pasa sus URLs
  (`jq -r '.videos[].url' research/<slug>/videos.json`).
- Para NotebookLM: `notebooklm source add media/<carpeta>/transcript.txt -n <cuaderno> --json`
  (útil para TikTok/Instagram, que NotebookLM no acepta como URL).
