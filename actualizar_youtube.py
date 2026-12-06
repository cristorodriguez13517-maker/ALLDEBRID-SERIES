import json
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
    for entrada in info.get("entries") or []:
        if not isinstance(entrada, dict):
            continue

        video_id = str(entrada.get("id") or "").strip()
        if not video_id:
            continue

        thumbnails = entrada.get("thumbnails") or []
        thumbnail = entrada.get("thumbnail") or ""
        if not thumbnail and thumbnails:
            thumbnail = next(
                (
                    x.get("url", "")
                    for x in reversed(thumbnails)
                    if isinstance(x, dict) and x.get("url")
                ),
                "",
            )
        if not thumbnail:
            thumbnail = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"

        videos.append({
            "id": video_id,
            "title": entrada.get("title") or f"Vídeo {video_id}",
            "url": entrada.get("webpage_url") or f"https://www.youtube.com/watch?v={video_id}",
            "thumbnail": thumbnail,
            "channel": entrada.get("channel") or entrada.get("uploader") or "",
            "duration": entrada.get("duration"),
            "playlist_index": entrada.get("playlist_index"),
        })

    if not videos:
        raise RuntimeError(
            "La lista no devolvió vídeos. Se conserva youtube.json anterior "
            "(comprueba que la lista sea pública o no listada)."
        )

    return {
        "playlist_id": "PLAeNuSpPHAsk",
        "playlist_title": info.get("title") or "Series de YouTube",
        "playlist_url": PLAYLIST_URL,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "videos": videos,
    }


def main():
    datos = extraer_playlist()
    temporal = OUTPUT.with_suffix(".json.tmp")
    temporal.write_text(
        json.dumps(datos, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporal.replace(OUTPUT)
    print(f"Lista sincronizada: {len(datos['videos'])} vídeos.")
    print(f"Nombre de la lista: {datos['playlist_title']}")


if __name__ == "__main__":
    main()
