import json
import re
from datetime import datetime, timezone
from pathlib import Path

import yt_dlp

PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLAeNuSpPHAsk"
OUTPUT = Path("youtube.json")


def extraer_playlist():
    opciones = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "ignoreerrors": True,
        "extractor_retries": 3,
        "socket_timeout": 30,
    }
    with yt_dlp.YoutubeDL(opciones) as ydl:
        info = ydl.extract_info(PLAYLIST_URL, download=False)
    if not isinstance(info, dict):
        raise RuntimeError("YouTube no devolvió información de la lista.")

    videos = []
    grupos = {}
    patron = re.compile(r"^(.*?)\s+S(\d{1,2})E(\d{1,2})\s*[-–—:]?\s*(.*)$", re.I)

    for entrada in info.get("entries") or []:
        if not isinstance(entrada, dict):
            continue
        video_id = str(entrada.get("id") or "").strip()
        if not video_id:
            continue

        titulo_original = str(entrada.get("title") or f"Vídeo {video_id}").strip()
        match = patron.match(titulo_original)
        if match:
            nombre_serie = match.group(1).strip(" -–—:")
            temporada = int(match.group(2))
            numero = int(match.group(3))
            titulo_episodio = match.group(4).strip() or f"Capítulo {numero:02d}"
        else:
            nombre_serie = str(info.get("title") or "Series de YouTube").strip()
            temporada = 1
            numero = len(videos) + 1
            titulo_episodio = titulo_original

        thumbnails = entrada.get("thumbnails") or []
        thumbnail = entrada.get("thumbnail") or ""
        if not thumbnail and thumbnails:
            thumbnail = next(
                (x.get("url", "") for x in reversed(thumbnails)
                 if isinstance(x, dict) and x.get("url")),
                "",
            )
        if not thumbnail:
            thumbnail = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"

        video = {
            "id": video_id,
            "title": titulo_original,
            "url": entrada.get("webpage_url") or f"https://www.youtube.com/watch?v={video_id}",
            "thumbnail": thumbnail,
            "channel": entrada.get("channel") or entrada.get("uploader") or "",
            "duration": entrada.get("duration"),
            "series_title": nombre_serie,
            "season": temporada,
            "episode": numero,
            "episode_title": titulo_episodio,
        }
        videos.append(video)

        key = nombre_serie.casefold()
        grupo = grupos.setdefault(key, {
            "id": "youtube-" + re.sub(r"[^a-z0-9]+", "-", nombre_serie.casefold()).strip("-"),
            "title": nombre_serie,
            "year": "",
            "genre": "YouTube",
            "overview": f"Serie importada desde la lista de YouTube · {video.get('channel') or 'YouTube'}",
            "poster": "",
            "backdrop": "",
            "seasons_map": {},
        })
        capitulos = grupo["seasons_map"].setdefault(temporada, [])
        capitulos.append({
            "youtube_video_id": video_id,
            "url": video["url"],
            "numero": numero,
            "titulo": titulo_episodio,
            "imagen": thumbnail,
            "duracion": round((video.get("duration") or 0) / 60) if video.get("duration") else None,
            "sinopsis": video.get("channel") or "Episodio de YouTube",
        })

    if not videos:
        raise RuntimeError(
            "La lista no devolvió vídeos. Se conserva youtube.json anterior "
            "(comprueba que la lista sea pública o no listada)."
        )

    series = []
    for grupo in grupos.values():
        temporadas = []
        todos = []
        for numero, capitulos in sorted(grupo["seasons_map"].items()):
            capitulos.sort(key=lambda ep: ep["numero"])
            temporadas.append({"numero": numero, "capitulos": capitulos})
            todos.extend(capitulos)
        # La miniatura del episodio más antiguo sirve como carátula de la serie.
        primero = todos[0] if todos else {}
        grupo["poster"] = primero.get("imagen", "")
        grupo["backdrop"] = primero.get("imagen", "")
        grupo["seasons"] = temporadas
        grupo["episode_count"] = len(todos)
        del grupo["seasons_map"]
        series.append(grupo)

    return {
        "playlist_id": "PLAeNuSpPHAsk",
        "playlist_title": info.get("title") or "Series de YouTube",
        "playlist_url": PLAYLIST_URL,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "videos": videos,
        "series": series,
    }


def main():
    datos = extraer_playlist()
    temporal = OUTPUT.with_suffix(".json.tmp")
    temporal.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
    temporal.replace(OUTPUT)
    print(f"Lista sincronizada: {len(datos['videos'])} vídeos en {len(datos['series'])} series.")
    for serie in datos["series"]:
        print(f"- {serie['title']}: {serie['episode_count']} episodios")


if __name__ == "__main__":
    main()
