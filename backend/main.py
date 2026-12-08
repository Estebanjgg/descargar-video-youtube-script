"""
Backend FastAPI para el descargador de YouTube.

Endpoints:
    GET  /                       -> health check
    POST /api/info               -> lista videos de una URL (video o playlist)
    POST /api/download           -> descarga un video y lo devuelve como stream

Usa yt-dlp + ffmpeg (debe estar instalado en el sistema).
"""

import os
import re
import shutil
import tempfile
from typing import List, Optional

import yt_dlp
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

# ── Configuración ─────────────────────────────────────────────────────────────

# Player clients de yt-dlp: por defecto los elige yt-dlp. Una lista fija (android, ios,
# web) lo dejaba solo con formatos de 360p, así que solo se fuerzan si se define:
#   export YTDLP_PLAYER_CLIENTS=web,tv
YTDLP_PLAYER_CLIENTS = [
    c.strip() for c in os.getenv("YTDLP_PLAYER_CLIENTS", "").split(",") if c.strip()
]

# Cookies (opcional, como respaldo si los player clients no alcanzan).
# Opción 1: ruta a un archivo Netscape cookies.txt
#   export YTDLP_COOKIES_FILE=/ruta/cookies.txt
# Opción 2: extraer cookies del navegador (solo máquina local con navegador instalado)
#   export YTDLP_COOKIES_FROM_BROWSER=chrome
YTDLP_COOKIES_FILE = os.getenv("YTDLP_COOKIES_FILE", "").strip()
YTDLP_COOKIES_FROM_BROWSER = os.getenv("YTDLP_COOKIES_FROM_BROWSER", "").strip().lower()


def _cookie_opts() -> dict:
    """Devuelve las opciones de cookies para yt-dlp según las variables de entorno."""
    if YTDLP_COOKIES_FILE and os.path.isfile(YTDLP_COOKIES_FILE):
        return {"cookiefile": YTDLP_COOKIES_FILE}
    if YTDLP_COOKIES_FROM_BROWSER:
        return {"cookiesfrombrowser": (YTDLP_COOKIES_FROM_BROWSER,)}
    return {}


def _bypass_opts() -> dict:
    """Fuerza los player clients de YTDLP_PLAYER_CLIENTS; sin la variable, no toca nada."""
    if not YTDLP_PLAYER_CLIENTS:
        return {}
    return {"extractor_args": {"youtube": {"player_client": YTDLP_PLAYER_CLIENTS}}}


# Orígenes permitidos para CORS (frontend en GitHub Pages + desarrollo local).
# En producción, sobrescribir con la variable de entorno ALLOWED_ORIGINS.
_default_origins = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "https://estebanjgg.github.io",
]
ALLOWED_ORIGINS = [
    o.strip()
    for o in os.getenv("ALLOWED_ORIGINS", ",".join(_default_origins)).split(",")
    if o.strip()
]

app = FastAPI(title="YouTube Downloader API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


# ── Modelos ──────────────────────────────────────────────────────────────────

class InfoRequest(BaseModel):
    url: str


class VideoEntry(BaseModel):
    id: Optional[str] = None
    title: str
    url: str
    duration: Optional[float] = None
    thumbnail: Optional[str] = None


class InfoResponse(BaseModel):
    type: str  # "video" | "playlist"
    title: str
    count: int
    entries: List[VideoEntry]


class DownloadRequest(BaseModel):
    url: str
    formato: str = "video"   # "video" | "audio"
    calidad: str = "720"     # "144" | "240" | "360" | "480" | "720" | "1080" | "mp5"
                              # "mp5" = preset compatible reproductores MP5 (H.264 + AAC, 720p 30fps)


class ExistsRequest(BaseModel):
    folder: str
    titles: List[str]


# ── Helpers ──────────────────────────────────────────────────────────────────

def _normalizar_url_playlist(url: str) -> str:
    m = re.search(r"[?&]list=([^&]+)", url)
    if m and not m.group(1).startswith(("RD", "UL", "OL")):
        return f"https://www.youtube.com/playlist?list={m.group(1)}"
    return url


def _safe_filename(name: str) -> str:
    name = re.sub(r"[<>:\"/\\|?*\x00-\x1f]", "_", name or "video")
    return name[:120].strip() or "video"


def _fmt_chain_mp5() -> list:
    """Cadena de formatos para preset MP5, del más compatible al más genérico."""
    return [
        # HTTPS DASH — avc1 <=720 (ideal para MP5, sin PO token en la mayoría)
        "bestvideo[vcodec^=avc1][height<=720]+bestaudio[acodec^=mp4a]",
        "bestvideo[vcodec^=avc1][height<=720]+bestaudio",
        # HLS (m3u8) <=720 — CDN distinta, no requiere PO token
        "bestvideo[protocol^=m3u8][vcodec^=avc1][height<=720]+bestaudio",
        "bestvideo[protocol^=m3u8][height<=720]+bestaudio",
        # HTTPS DASH — cualquier codec <=720
        "bestvideo[ext=mp4][height<=720]+bestaudio[ext=m4a]",
        "bestvideo[height<=720]+bestaudio",
        # HLS sin límite de altura
        "bestvideo[protocol^=m3u8][vcodec^=avc1]+bestaudio",
        "bestvideo[protocol^=m3u8]+bestaudio",
        # Progresivos combinados clásicos — no usan DASH ni PO token
        "22",   # 720p mp4 progresivo combinado
        "18",   # 360p mp4 progresivo combinado
        # Sin restricciones
        "bestvideo+bestaudio",
        "best[ext=mp4]",
        "best",
    ]


def _fmt_chain_quality(calidad: int) -> list:
    """Cadena de formatos para una calidad específica."""
    return [
        f"bestvideo[vcodec^=avc1][height<={calidad}]+bestaudio[acodec^=mp4a]",
        f"bestvideo[vcodec^=avc1][height<={calidad}]+bestaudio",
        # HLS (m3u8) — no requiere PO token
        f"bestvideo[protocol^=m3u8][vcodec^=avc1][height<={calidad}]+bestaudio",
        f"bestvideo[protocol^=m3u8][height<={calidad}]+bestaudio",
        f"bestvideo[ext=mp4][height<={calidad}]+bestaudio[ext=m4a]",
        f"bestvideo[height<={calidad}]+bestaudio",
        # HLS sin límite de altura
        "bestvideo[protocol^=m3u8][vcodec^=avc1]+bestaudio",
        "bestvideo[protocol^=m3u8]+bestaudio",
        # Progresivos combinados clásicos — no usan DASH ni PO token
        "22",   # 720p mp4 progresivo combinado
        "18",   # 360p mp4 progresivo combinado
        # Sin restricciones
        "bestvideo+bestaudio",
        "best[ext=mp4]",
        "best",
    ]


def _is_retryable(msg: str) -> bool:
    """True si el error podría resolverse probando otro formato."""
    low = msg.lower()
    for fatal in ("video unavailable", "this video is not available", "copyright",
                  "has been removed", "private video"):
        if fatal in low:
            return False
    for retryable in ("403", "forbidden", "format is not available",
                      "unable to download video data", "http error 4"):
        if retryable in low:
            return True
    return False


# ── Endpoints ────────────────────────────────────────────────────────────────

@app.get("/")
def root():
    return {"status": "ok", "service": "youtube-downloader-api"}


@app.post("/api/exists")
def exists(req: ExistsRequest):
    """Devuelve qué títulos de la lista ya existen como archivo en la carpeta dada."""
    folder = req.folder.strip()
    if not folder or not os.path.isdir(folder):
        return {"existing": []}
    result = []
    for title in req.titles:
        safe = _safe_filename(title)
        for ext in (".mp4", ".mp3"):
            if os.path.isfile(os.path.join(folder, safe + ext)):
                result.append(title)
                break
    return {"existing": result}


@app.post("/api/info", response_model=InfoResponse)
def info(req: InfoRequest):
    if not req.url.strip():
        raise HTTPException(status_code=400, detail="URL vacía")

    url = _normalizar_url_playlist(req.url.strip())

    opts = {
        "quiet":              True,
        "no_warnings":        True,
        "skip_download":      True,
        "ignoreerrors":       True,
        "extract_flat":       "in_playlist",
        "nocheckcertificate": True,
        **_bypass_opts(),
        **_cookie_opts(),
    }

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            data = ydl.extract_info(url, download=False)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error extrayendo info: {e}")

    if not data:
        raise HTTPException(status_code=404, detail="No se pudo obtener información")

    entries: List[VideoEntry] = []
    raw = data.get("entries")

    if raw is not None:
        for e in list(raw):
            if not e:
                continue
            vid_id = e.get("id")
            u = e.get("url") or e.get("webpage_url")
            if u and not u.startswith("http"):
                u = f"https://www.youtube.com/watch?v={vid_id or u}"
            elif not u and vid_id:
                u = f"https://www.youtube.com/watch?v={vid_id}"
            if not u:
                continue
            entries.append(VideoEntry(
                id=vid_id,
                title=e.get("title") or vid_id or "(sin título)",
                url=u,
                duration=e.get("duration"),
                thumbnail=(e.get("thumbnails") or [{}])[-1].get("url") if e.get("thumbnails") else None,
            ))
        return InfoResponse(
            type="playlist",
            title=data.get("title", "Playlist"),
            count=len(entries),
            entries=entries,
        )

    vid_id = data.get("id")
    entries.append(VideoEntry(
        id=vid_id,
        title=data.get("title") or vid_id or "(sin título)",
        url=data.get("webpage_url") or url,
        duration=data.get("duration"),
        thumbnail=(data.get("thumbnails") or [{}])[-1].get("url") if data.get("thumbnails") else None,
    ))
    return InfoResponse(
        type="video",
        title=data.get("title", "Video"),
        count=1,
        entries=entries,
    )


@app.post("/api/download")
def download(req: DownloadRequest):
    if not req.url.strip():
        raise HTTPException(status_code=400, detail="URL vacía")

    solo_audio = req.formato == "audio"
    es_mp5 = (req.calidad or "").lower() == "mp5"
    try:
        calidad = int(req.calidad)
    except ValueError:
        calidad = 720
    if calidad not in (144, 240, 360, 480, 720, 1080):
        calidad = 720

    tmp_dir = tempfile.mkdtemp(prefix="ytdl_")
    out_tmpl = os.path.join(tmp_dir, "%(title).80s.%(ext)s")

    base = {
        "outtmpl":            out_tmpl,
        "ignoreerrors":       False,
        "no_warnings":        True,
        "quiet":              True,
        "noprogress":         True,
        "windowsfilenames":   True,
        "noplaylist":         True,
        "nocheckcertificate": True,
        **_bypass_opts(),
        **_cookie_opts(),
    }

    if solo_audio:
        formatos = ["bestaudio/best"]
        extra = {
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }],
        }
    elif es_mp5:
        formatos = _fmt_chain_mp5()
        extra = {
            "merge_output_format": "mp4",
            "postprocessors": [{"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}],
            "postprocessor_args": [
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-pix_fmt", "yuv420p", "-vf", "scale='min(1280,iw)':-2",
                "-r", "30", "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
                "-movflags", "+faststart",
            ],
        }
    else:
        formatos = _fmt_chain_quality(calidad)
        extra = {
            "merge_output_format": "mp4",
            "postprocessors": [{"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}],
            "postprocessor_args": [
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-pix_fmt", "yuv420p", "-vf", f"scale='min({calidad*16//9},iw)':-2",
                "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
                "-movflags", "+faststart",
            ],
        }

    # ── Retry loop: prueba cada formato hasta que uno funcione ───────────────
    info_dict = None
    ultimo_error = "No se intentó ningún formato"

    for fmt in formatos:
        # Limpiar archivos parciales del intento anterior
        for f in os.listdir(tmp_dir):
            fp = os.path.join(tmp_dir, f)
            if os.path.isfile(fp):
                try:
                    os.remove(fp)
                except OSError:
                    pass

        try:
            with yt_dlp.YoutubeDL({**base, "format": fmt, **extra}) as ydl:
                info_dict = ydl.extract_info(req.url.strip(), download=True)
            if info_dict:
                break  # descarga exitosa
        except yt_dlp.utils.DownloadError as e:
            ultimo_error = str(e)
            if _is_retryable(ultimo_error):
                continue  # probar siguiente formato
            # Error fatal (video bloqueado, copyright, etc.) → no reintentar
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise HTTPException(status_code=500, detail=f"yt-dlp: {e}")
        except Exception as e:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise HTTPException(status_code=500, detail=f"Error: {e}")
    else:
        # Se agotaron todos los formatos sin éxito
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"yt-dlp: {ultimo_error}")

    if not info_dict:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail="No se pudo descargar")

    # ── Buscar el archivo generado ───────────────────────────────────────────
    archivos = [f for f in os.listdir(tmp_dir) if os.path.isfile(os.path.join(tmp_dir, f))]
    if not archivos:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail="Archivo no generado")

    ext_preferida = ".mp3" if solo_audio else ".mp4"
    archivos.sort(key=lambda f: (0 if f.endswith(ext_preferida) else 1, len(f)))
    ruta = os.path.join(tmp_dir, archivos[0])

    titulo = _safe_filename(info_dict.get("title", "video"))
    nombre_descarga = f"{titulo}{ext_preferida}"
    media_type = "audio/mpeg" if solo_audio else "video/mp4"

    response = FileResponse(ruta, media_type=media_type, filename=nombre_descarga, background=None)
    response.background = BackgroundTask(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
    return response
