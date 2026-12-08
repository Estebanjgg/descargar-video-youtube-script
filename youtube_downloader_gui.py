import json
import os
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
import urllib.error
import urllib.request
import webbrowser
from tkinter import filedialog, messagebox, scrolledtext, ttk

import yt_dlp

# Una lista fija de clients dejaba a yt-dlp solo con formatos de 360p: solo se
# fuerzan si el usuario lo pide con YTDLP_PLAYER_CLIENTS.
_player_clients = [
    client.strip()
    for client in os.getenv("YTDLP_PLAYER_CLIENTS", "").split(",")
    if client.strip()
]
_cookie_file = os.getenv("YTDLP_COOKIES_FILE", "").strip()
_cookies_from_browser = os.getenv("YTDLP_COOKIES_FROM_BROWSER", "").strip().lower()
_UPDATE_API_URL = "https://api.github.com/repos/Estebanjgg/descargar-video-youtube-script/releases/latest"


def _version_tuple(version: str) -> tuple[int, ...] | None:
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError:
        return None


def _youtube_access_opts():
    options = {}
    node = shutil.which("node")
    if node:
        options["js_runtimes"] = {"node": {"path": node}}
    if _player_clients:
        options["extractor_args"] = {"youtube": {"player_client": _player_clients}}
    if _cookie_file and os.path.isfile(_cookie_file):
        options["cookiefile"] = _cookie_file
    elif _cookies_from_browser:
        options["cookiesfrombrowser"] = (_cookies_from_browser,)
    return options


def _find_ffmpeg():
    """ffmpeg empaquetado en el .exe, el del sistema o el que trae imageio-ffmpeg."""
    name = "ffmpeg.exe" if sys.platform.startswith("win") else "ffmpeg"
    bundled = os.path.join(getattr(sys, "_MEIPASS", ""), name)
    if getattr(sys, "frozen", False) and os.path.isfile(bundled):
        return bundled
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


_FFMPEG = _find_ffmpeg()

try:
    # En Windows, python-vlc a veces no encuentra libvlc.dll si VLC no está en PATH.
    # Añadimos SÓLO la ruta cuya arquitectura coincide con la del intérprete Python,
    # para evitar [WinError 193] "no es una aplicación Win32 válida".
    if sys.platform.startswith("win"):
        import struct
        _is_64bit_python = struct.calcsize("P") * 8 == 64
        _candidate = (
            r"C:\Program Files\VideoLAN\VLC"
            if _is_64bit_python
            else r"C:\Program Files (x86)\VideoLAN\VLC"
        )
        if os.path.isdir(_candidate):
            try:
                os.add_dll_directory(_candidate)  # type: ignore[attr-defined]
            except Exception:
                pass
            if _candidate not in os.environ.get("PATH", ""):
                os.environ["PATH"] = _candidate + os.pathsep + os.environ.get("PATH", "")
    elif sys.platform == "darwin":
        _vlc_lib = "/Applications/VLC.app/Contents/MacOS/lib"
        if os.path.isdir(_vlc_lib):
            os.environ.setdefault("PYTHON_VLC_LIB_PATH",
                                  os.path.join(_vlc_lib, "libvlc.dylib"))
            os.environ.setdefault("PYTHON_VLC_MODULE_PATH",
                                  "/Applications/VLC.app/Contents/MacOS/plugins")

    import vlc  # type: ignore
    _VLC_AVAILABLE = True
    _VLC_IMPORT_ERROR = ""
except Exception as _e:  # ImportError o OSError si libvlc no está instalado
    vlc = None  # type: ignore
    _VLC_AVAILABLE = False
    _VLC_IMPORT_ERROR = f"{type(_e).__name__}: {_e}"


# ── Colores y estilos ──────────────────────────────────────────────────────────
BG        = "#1e1e2e"
BG2       = "#2a2a3e"
BG3       = "#0f0f1a"
ACCENT    = "#7c3aed"
ACCENT_H  = "#6d28d9"
FG        = "#e2e8f0"
FG_DIM    = "#94a3b8"
GREEN     = "#22c55e"
RED       = "#ef4444"
YELLOW    = "#f59e0b"
FONT_MAIN = ("Segoe UI", 10)
FONT_BIG  = ("Segoe UI", 12, "bold")
FONT_MONO = ("Courier New", 9)

_DARK_THEME  = {"BG": "#1e1e2e", "BG2": "#2a2a3e", "BG3": "#0f0f1a", "FG": "#e2e8f0", "FG_DIM": "#94a3b8"}
_LIGHT_THEME = {"BG": "#f1f5f9", "BG2": "#e2e8f0", "BG3": "#ffffff", "FG": "#1e293b", "FG_DIM": "#5b6475"}

# Colores del registro por tema: el verde, amarillo y rojo vivos no se leen sobre fondo blanco
_LOG_COLORS = {
    "dark":  {"success": GREEN,     "warning": YELLOW,    "error": RED,       "progress": ACCENT},
    "light": {"success": "#15803d", "warning": "#b45309", "error": "#b91c1c", "progress": "#6d28d9"},
}

# MB estimados por minuto de video según resolución (re-encoded H.264 CRF23 + AAC 128k)
_MB_PER_MIN = {"144p": 2.0, "360p": 5.0, "480p": 8.0, "720p": 15.0, "audio": 1.5}


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _clean(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


class GUILogger:
    """Redirige los mensajes de yt-dlp al widget de log."""

    def __init__(self, app: "DownloaderApp"):
        self.app = app

    def debug(self, msg):
        msg = _clean(msg)
        if msg.startswith("[download]"):
            self.app.log_async(msg, "dim")
        elif msg.startswith("[info]") or msg.startswith("[youtube]"):
            self.app.log_async(msg, "info")
        else:
            self.app.log_async(msg, "dim")

    def info(self, msg):
        self.app.log_async(_clean(msg), "info")

    def warning(self, msg):
        self.app.log_async(f"⚠  {_clean(msg)}", "warning")

    def error(self, msg):
        cleaned = _clean(msg)
        try:
            self.app._last_error_msg = cleaned
        except Exception:
            pass
        self.app.log_async(f"✗  {cleaned}", "error")


class PreviewWindow(tk.Toplevel):
    """Ventana modal con reproductor VLC embebido para previsualizar un video."""

    def __init__(self, master: "DownloaderApp", entry: dict):
        super().__init__(master)
        self.master_app = master
        self.entry = entry
        self.title(f"▶ Previsualización — {entry.get('title') or 'video'}")
        self.configure(bg=BG)
        self.geometry("900x560")
        self.minsize(560, 360)
        self.transient(master)

        # Estado
        self._instance = None
        self._player = None
        self._dragging_seek = False
        self._closed = False
        self._stream_url = None

        # ── Layout ───────────────────────────────────────────────────────────
        self.video_panel = tk.Frame(self, bg="black", bd=0, highlightthickness=0)
        self.video_panel.pack(fill="both", expand=True)

        info = tk.Label(
            self, text="Cargando stream…",
            font=("Segoe UI", 9), bg=BG, fg=FG_DIM, anchor="w",
        )
        info.pack(fill="x", padx=10, pady=(6, 0))
        self.lbl_info = info

        # Barra de progreso (seek)
        seek_frame = tk.Frame(self, bg=BG)
        seek_frame.pack(fill="x", padx=10, pady=(4, 0))

        self.lbl_time = tk.Label(
            seek_frame, text="0:00 / 0:00",
            font=("Segoe UI", 9), bg=BG, fg=FG_DIM, width=14, anchor="w",
        )
        self.lbl_time.pack(side="left")

        self.seek_var = tk.DoubleVar(value=0.0)
        self.seek_scale = ttk.Scale(
            seek_frame, from_=0, to=1000, orient="horizontal",
            variable=self.seek_var,
            command=self._on_seek_drag,
        )
        self.seek_scale.pack(side="left", fill="x", expand=True, padx=8)
        self.seek_scale.bind("<ButtonPress-1>",   lambda e: setattr(self, "_dragging_seek", True))
        self.seek_scale.bind("<ButtonRelease-1>", self._on_seek_release)

        # Controles
        ctrl_frame = tk.Frame(self, bg=BG)
        ctrl_frame.pack(fill="x", padx=10, pady=8)

        self.btn_play = tk.Button(
            ctrl_frame, text="⏸  Pausa", font=FONT_MAIN,
            bg=ACCENT, fg="white", activebackground=ACCENT_H, activeforeground="white",
            relief="flat", cursor="hand2", padx=12, pady=4,
            command=self._toggle_play,
        )
        self.btn_play.pack(side="left")

        tk.Button(
            ctrl_frame, text="⏹  Detener", font=FONT_MAIN,
            bg=BG2, fg=FG, activebackground=RED, activeforeground="white",
            relief="flat", cursor="hand2", padx=10, pady=4,
            command=self._stop,
        ).pack(side="left", padx=(6, 0))

        tk.Label(ctrl_frame, text="🔊", font=FONT_MAIN, bg=BG, fg=FG).pack(side="left", padx=(16, 4))
        self.vol_var = tk.IntVar(value=80)
        ttk.Scale(
            ctrl_frame, from_=0, to=100, orient="horizontal",
            variable=self.vol_var, command=self._on_volume,
            length=120,
        ).pack(side="left")

        tk.Button(
            ctrl_frame, text="🌐 Abrir en navegador", font=FONT_MAIN,
            bg=BG2, fg=FG, activebackground=ACCENT, activeforeground="white",
            relief="flat", cursor="hand2", padx=10, pady=4,
            command=self._abrir_navegador,
        ).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Centrar respecto al padre
        self.update_idletasks()
        try:
            px, py = master.winfo_rootx(), master.winfo_rooty()
            pw, ph = master.winfo_width(), master.winfo_height()
            w, h = self.winfo_width(), self.winfo_height()
            self.geometry(f"+{px + (pw - w)//2}+{py + (ph - h)//2}")
        except Exception:
            pass

        # Cargar stream en background
        threading.Thread(target=self._cargar_stream, daemon=True).start()

    # ── Carga de stream ─────────────────────────────────────────────────────
    def _cargar_stream(self):
        url = self.entry.get("url")
        try:
            opts = {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                # Preferimos un formato liviano y combinado (audio+video)
                "format": "best[height<=480][ext=mp4]/best[ext=mp4]/best",
                **_youtube_access_opts(),
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
            if not info:
                raise RuntimeError("yt-dlp no devolvió información del video.")
            stream_url = info.get("url")
            if not stream_url and info.get("requested_formats"):
                # En caso de formato separado, tomamos el primero
                stream_url = info["requested_formats"][0].get("url")
            if not stream_url:
                raise RuntimeError("No se encontró una URL de stream reproducible.")
            self._stream_url = stream_url
            self.after(0, self._iniciar_player)
        except Exception as e:
            self.after(0, lambda err=e: self._error_carga(err))

    def _iniciar_player(self):
        if self._closed:
            return
        try:
            self._instance = vlc.Instance("--no-xlib", "--quiet")
            self._player = self._instance.media_player_new()
            media = self._instance.media_new(self._stream_url)
            self._player.set_media(media)

            self.update_idletasks()
            handle = self.video_panel.winfo_id()
            if sys.platform.startswith("win"):
                self._player.set_hwnd(handle)
            elif sys.platform == "darwin":
                # En macOS Tkinter pasa un NSView*
                try:
                    self._player.set_nsobject(handle)
                except Exception:
                    pass
            else:
                self._player.set_xwindow(handle)

            self._player.audio_set_volume(self.vol_var.get())
            self._player.play()
            self.lbl_info.configure(text=self.entry.get("title") or self.entry.get("url") or "")
            self._tick()
        except Exception as e:
            self._error_carga(e)

    def _error_carga(self, e: Exception):
        self.lbl_info.configure(text=f"✗ No se pudo reproducir: {e}", fg=RED)
        self.master_app._log(f"✗  Reproductor: {e}", "error")

    # ── Controles ───────────────────────────────────────────────────────────
    def _toggle_play(self):
        if not self._player:
            return
        if self._player.is_playing():
            self._player.pause()
            self.btn_play.configure(text="▶  Reproducir")
        else:
            self._player.play()
            self.btn_play.configure(text="⏸  Pausa")

    def _stop(self):
        if self._player:
            self._player.stop()
        self.btn_play.configure(text="▶  Reproducir")

    def _on_volume(self, _val):
        if self._player:
            try:
                self._player.audio_set_volume(int(float(self.vol_var.get())))
            except Exception:
                pass

    def _on_seek_drag(self, _val):
        # Mientras el usuario arrastra, no actualizamos desde el player
        self._dragging_seek = True

    def _on_seek_release(self, _event):
        if self._player:
            try:
                pos = float(self.seek_var.get()) / 1000.0
                pos = max(0.0, min(1.0, pos))
                self._player.set_position(pos)
            except Exception:
                pass
        self._dragging_seek = False

    def _tick(self):
        if self._closed or not self._player:
            return
        try:
            length_ms  = self._player.get_length() or 0
            current_ms = self._player.get_time() or 0
            if length_ms > 0:
                if not self._dragging_seek:
                    self.seek_var.set(current_ms / length_ms * 1000)
                self.lbl_time.configure(text=f"{_fmt_ms(current_ms)} / {_fmt_ms(length_ms)}")
        except Exception:
            pass
        self.after(500, self._tick)

    def _abrir_navegador(self):
        url = self.entry.get("url")
        if url:
            try:
                webbrowser.open(url)
            except Exception:
                pass

    def _on_close(self):
        self._closed = True
        try:
            if self._player:
                self._player.stop()
                self._player.release()
            if self._instance:
                self._instance.release()
        except Exception:
            pass
        self.destroy()


def _fmt_ms(ms: int) -> str:
    if not ms or ms < 0:
        return "0:00"
    total = int(ms / 1000)
    h, rem = divmod(total, 3600)
    m, s   = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:d}:{s:02d}"


class DownloaderApp(tk.Tk):
    def __init__(self):
        super().__init__()

        self.title("Descargador de YouTube")
        self.resizable(True, True)
        self.minsize(440, 320)
        self.configure(bg=BG)

        # Estado
        self.playlist_entries = []
        self.check_vars       = []
        self.current_total    = 0
        self.current_index    = 0
        self.cancel_flag      = False
        self.theme_name       = "dark"
        self._colors          = _DARK_THEME.copy()
        self._last_error_msg  = ""
        self._partials        = set()

        self._build_ui()
        self._center_window(880, 740)
        # Tema claro por defecto al abrir el aplicativo
        self._toggle_theme()
        self.after(1200, self._start_update_check)

        if not _FFMPEG:
            self._log(
                "✗  No se encontró ffmpeg: sin él no se unen video y audio ni se genera MP3. "
                "Instalalo (macOS: brew install ffmpeg · Windows: copiá ffmpeg.exe a la "
                "carpeta bin\\) o corré: pip install imageio-ffmpeg",
                "error",
            )

    def _start_update_check(self):
        threading.Thread(target=self._check_for_updates, daemon=True).start()

    def _check_for_updates(self):
        request = urllib.request.Request(
            _UPDATE_API_URL,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "YouTubeDownloader",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                release = json.load(response)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                self.log_async(f"⚠  No se pudo comprobar si hay actualizaciones: {e}", "warning")
            return
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            self.log_async(f"⚠  No se pudo comprobar si hay actualizaciones: {e}", "warning")
            return

        if not isinstance(release, dict):
            self.log_async("⚠  GitHub devolvió una respuesta de actualización no válida.", "warning")
            return

        tag = release.get("tag_name")
        release_url = release.get("html_url")
        prefix = "yt-dlp-v"
        if not isinstance(tag, str) or not tag.startswith(prefix) or not isinstance(release_url, str):
            self.log_async("⚠  La última release no tiene el formato esperado.", "warning")
            return

        latest_version = _version_tuple(tag[len(prefix):])
        current_version = _version_tuple(yt_dlp.version.__version__)
        if latest_version is None or current_version is None:
            self.log_async("⚠  No se pudo interpretar la versión de yt-dlp.", "warning")
            return

        if latest_version > current_version:
            self.after(0, self._offer_update, tag[len(prefix):], release_url)

    def _offer_update(self, version: str, release_url: str):
        update = messagebox.askyesno(
            "Actualización disponible",
            f"Hay una versión nueva ({version}) de yt-dlp.\n\n"
            "¿Quieres abrir la página para descargarla? Cierra esta app antes "
            "de reemplazar el ejecutable.",
        )
        if update and not webbrowser.open(release_url):
            self._log(f"Abre esta página para descargar la actualización: {release_url}", "warning")

    # ── UI ────────────────────────────────────────────────────────────────────

    def _build_ui(self):
        header = tk.Frame(self, bg=ACCENT, pady=12)
        header.pack(fill="x")
        tk.Label(
            header, text="▶  Descargador de YouTube",
            font=("Segoe UI", 14, "bold"), bg=ACCENT, fg="white",
        ).pack(side="left", padx=16, fill="x", expand=True)
        self.btn_theme = tk.Button(
            header, text="☀  Claro", font=("Segoe UI", 9),
            bg=ACCENT_H, fg="white",
            activebackground=ACCENT_H, activeforeground="white",
            relief="flat", cursor="hand2", padx=10,
            command=self._toggle_theme,
        )
        self.btn_theme.pack(side="right", padx=12)

        # ── Contenedor scrollable principal ──────────────────────────────────
        outer_wrap = tk.Frame(self, bg=BG)
        outer_wrap.pack(fill="both", expand=True)

        self.outer_canvas = tk.Canvas(outer_wrap, bg=BG, highlightthickness=0, bd=0)
        outer_scroll = ttk.Scrollbar(outer_wrap, orient="vertical", command=self.outer_canvas.yview)
        self.outer_canvas.configure(yscrollcommand=outer_scroll.set)

        self.outer_canvas.pack(side="left", fill="both", expand=True)
        outer_scroll.pack(side="right", fill="y")

        body = tk.Frame(self.outer_canvas, bg=BG)
        self._body = body
        body_id = self.outer_canvas.create_window((0, 0), window=body, anchor="nw")

        def _on_body_configure(_e):
            self.outer_canvas.configure(scrollregion=self.outer_canvas.bbox("all"))
        def _on_canvas_configure(e):
            # que el body siga el ancho disponible
            self.outer_canvas.itemconfigure(body_id, width=e.width)
        body.bind("<Configure>", _on_body_configure)
        self.outer_canvas.bind("<Configure>", _on_canvas_configure)

        form = tk.Frame(body, bg=BG)
        form.pack(fill="x", padx=16, pady=(10, 4))

        tk.Label(form, text="URL del video / playlist:", font=FONT_MAIN, bg=BG, fg=FG).grid(
            row=0, column=0, sticky="w", pady=(0, 2)
        )
        self.url_var = tk.StringVar()
        url_entry = tk.Entry(
            form, textvariable=self.url_var, font=FONT_MAIN,
            bg=BG2, fg=FG, insertbackground=FG, relief="flat", bd=6,
        )
        url_entry.grid(row=1, column=0, sticky="ew", ipady=5)

        self.btn_listar = tk.Button(
            form, text="🔍  Listar playlist", font=FONT_MAIN,
            bg=BG2, fg=FG, activebackground=ACCENT, activeforeground="white",
            relief="flat", cursor="hand2", padx=12,
            command=self._iniciar_listar,
        )
        self.btn_listar.grid(row=1, column=1, padx=(8, 0), sticky="ns")
        form.columnconfigure(0, weight=1)

        tk.Label(form, text="Formato:", font=FONT_MAIN, bg=BG, fg=FG).grid(
            row=2, column=0, sticky="w", pady=(10, 2)
        )
        self.formato_var = tk.StringVar(value="video")
        fmt_frame = tk.Frame(form, bg=BG)
        fmt_frame.grid(row=3, column=0, columnspan=2, sticky="w")

        for label, val in [("🎬  Video MP4 (H.264 + AAC)", "video"),
                           ("🎵  Solo Audio (MP3 192k)",   "audio")]:
            tk.Radiobutton(
                fmt_frame, text=label, variable=self.formato_var, value=val,
                font=FONT_MAIN, bg=BG, fg=FG,
                activebackground=BG, activeforeground=ACCENT,
                selectcolor=BG2, relief="flat",
            ).pack(side="left", padx=(0, 20))

        tk.Label(form, text="Resolución (solo video):", font=FONT_MAIN, bg=BG, fg=FG).grid(
            row=4, column=0, sticky="w", pady=(10, 2)
        )
        self.resolucion_var = tk.StringVar(value="720p")
        res_frame = tk.Frame(form, bg=BG)
        res_frame.grid(row=5, column=0, columnspan=2, sticky="w")

        for label, val in [("144p", "144p"), ("360p", "360p"), ("480p", "480p"), ("720p", "720p")]:
            tk.Radiobutton(
                res_frame, text=label, variable=self.resolucion_var, value=val,
                font=FONT_MAIN, bg=BG, fg=FG,
                activebackground=BG, activeforeground=ACCENT,
                selectcolor=BG2, relief="flat",
            ).pack(side="left", padx=(0, 12))

        # ⚡ Modo rápido: NO recomprime el video (mucho más veloz, calidad original)
        self.fast_mode_var = tk.BooleanVar(value=True)
        fast_frame = tk.Frame(form, bg=BG)
        fast_frame.grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))
        tk.Checkbutton(
            fast_frame,
            text="⚡  Modo rápido (sin recomprimir — mucho más veloz, calidad original)",
            variable=self.fast_mode_var,
            font=FONT_MAIN, bg=BG, fg=FG,
            activebackground=BG, activeforeground=ACCENT,
            selectcolor=BG2, relief="flat",
        ).pack(side="left")

        tk.Label(
            form,
            text="     ↳ Resolución = tope máximo. A menor resolución → archivos más chicos → más videos en el pendrive.",
            font=("Segoe UI", 8), bg=BG, fg=FG_DIM, anchor="w", justify="left",
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=(2, 0))

        tk.Label(form, text="Carpeta de destino:", font=FONT_MAIN, bg=BG, fg=FG).grid(
            row=8, column=0, sticky="w", pady=(10, 2)
        )
        dest_row = tk.Frame(form, bg=BG)
        dest_row.grid(row=9, column=0, columnspan=2, sticky="ew")
        dest_row.columnconfigure(0, weight=1)

        self.carpeta_var = tk.StringVar(value=os.path.join(os.path.expanduser("~"), "descargas"))
        tk.Entry(
            dest_row, textvariable=self.carpeta_var, font=FONT_MAIN,
            bg=BG2, fg=FG, insertbackground=FG, relief="flat", bd=6,
        ).grid(row=0, column=0, sticky="ew", ipady=5)

        tk.Button(
            dest_row, text="📁 Examinar", font=FONT_MAIN,
            bg=BG2, fg=FG, activebackground=ACCENT, activeforeground="white",
            relief="flat", cursor="hand2", padx=8,
            command=self._elegir_carpeta,
        ).grid(row=0, column=1, padx=(6, 0))
        # ── Lista de videos ───────────────────────────────────────────────────
        list_header = tk.Frame(body, bg=BG)
        list_header.pack(fill="x", padx=16, pady=(12, 2))

        self.lbl_playlist = tk.Label(
            list_header, text="Videos encontrados: (pegá una URL y hacé clic en 'Listar playlist')",
            font=FONT_MAIN, bg=BG, fg=FG_DIM, anchor="w",
        )
        self.lbl_playlist.pack(side="left", fill="x", expand=True)

        tk.Button(
            list_header, text="☑ Todos", font=("Segoe UI", 9),
            bg=BG2, fg=FG, activebackground=ACCENT, activeforeground="white",
            relief="flat", cursor="hand2", padx=8,
            command=lambda: self._marcar_todos(True),
        ).pack(side="left", padx=(6, 0))

        tk.Button(
            list_header, text="☐ Ninguno", font=("Segoe UI", 9),
            bg=BG2, fg=FG, activebackground=ACCENT, activeforeground="white",
            relief="flat", cursor="hand2", padx=8,
            command=lambda: self._marcar_todos(False),
        ).pack(side="left", padx=(6, 0))

        tk.Button(
            list_header, text="🎯 Solo filtrados", font=("Segoe UI", 9),
            bg=BG2, fg=FG, activebackground=ACCENT, activeforeground="white",
            relief="flat", cursor="hand2", padx=8,
            command=self._marcar_solo_filtrados,
        ).pack(side="left", padx=(6, 0))

        # ── Filtro de búsqueda ─────────────────────────────────────────────
        filter_row = tk.Frame(body, bg=BG)
        filter_row.pack(fill="x", padx=16, pady=(2, 2))
        filter_row.columnconfigure(1, weight=1)

        tk.Label(
            filter_row, text="🔍  Filtrar:", font=FONT_MAIN, bg=BG, fg=FG,
        ).grid(row=0, column=0, sticky="w")

        self.filtro_var = tk.StringVar(value="")
        self.filtro_var.trace_add("write", lambda *_: self.after(0, self._render_lista))
        tk.Entry(
            filter_row, textvariable=self.filtro_var, font=FONT_MAIN,
            bg=BG2, fg=FG, insertbackground=FG, relief="flat", bd=6,
        ).grid(row=0, column=1, sticky="ew", padx=(8, 6), ipady=3)

        tk.Button(
            filter_row, text="✕", font=("Segoe UI", 9),
            bg=BG2, fg=FG_DIM, activebackground=RED, activeforeground="white",
            relief="flat", cursor="hand2", padx=6,
            command=lambda: self.filtro_var.set(""),
        ).grid(row=0, column=2)

        list_wrapper = tk.Frame(body, bg=BG3, bd=0)
        list_wrapper.pack(fill="both", expand=False, padx=16, pady=(0, 8))

        self.list_canvas = tk.Canvas(
            list_wrapper, bg=BG3, height=180, highlightthickness=0, bd=0,
        )
        scrollbar = ttk.Scrollbar(list_wrapper, orient="vertical", command=self.list_canvas.yview)
        self.list_inner = tk.Frame(self.list_canvas, bg=BG3)

        self.list_inner.bind(
            "<Configure>",
            lambda e: self.list_canvas.configure(scrollregion=self.list_canvas.bbox("all")),
        )
        self.list_canvas.create_window((0, 0), window=self.list_inner, anchor="nw")
        self.list_canvas.configure(yscrollcommand=scrollbar.set)

        self.list_canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # (la rueda del mouse se enruta globalmente en _on_mousewheel_global)
        # ── Resumen estimado ─────────────────────────────────────────────────────────────────────────────
        self.lbl_resumen = tk.Label(
            body, text="", font=("Segoe UI", 9, "bold"),
            bg=BG, fg=FG_DIM, anchor="w",
        )
        self.lbl_resumen.pack(fill="x", padx=16, pady=(2, 4))
        # ── Botones acción ────────────────────────────────────────────────────
        action_row = tk.Frame(body, bg=BG)
        action_row.pack(fill="x", padx=16, pady=(4, 4))

        self.btn_download = tk.Button(
            action_row, text="⬇  DESCARGAR SELECCIONADOS",
            font=("Segoe UI", 11, "bold"),
            bg=ACCENT, fg="white",
            activebackground=ACCENT_H, activeforeground="white",
            relief="flat", cursor="hand2", pady=10,
            command=self._iniciar_descarga,
        )
        self.btn_download.pack(side="left", fill="x", expand=True)

        self.btn_cancel = tk.Button(
            action_row, text="✕ Cancelar",
            font=FONT_MAIN, bg=BG2, fg=FG,
            activebackground=RED, activeforeground="white",
            relief="flat", cursor="hand2", padx=14,
            state="disabled",
            command=self._cancelar,
        )
        self.btn_cancel.pack(side="left", padx=(8, 0))

        self.btn_open = tk.Button(
            action_row, text="📁 Carpeta", font=FONT_MAIN,
            bg=BG2, fg=FG, activebackground=ACCENT, activeforeground="white",
            relief="flat", cursor="hand2", padx=14,
            command=self._abrir_carpeta,
        )
        self.btn_open.pack(side="left", padx=(8, 0))

        # ── Estado actual ─────────────────────────────────────────────────────
        status_frame = tk.Frame(body, bg=BG)
        status_frame.pack(fill="x", padx=16, pady=(8, 2))

        self.lbl_status = tk.Label(
            status_frame, text="Listo.", font=FONT_BIG,
            bg=BG, fg=FG, anchor="w",
        )
        self.lbl_status.pack(fill="x")

        self.lbl_status_sub = tk.Label(
            status_frame, text="", font=("Segoe UI", 9),
            bg=BG, fg=FG_DIM, anchor="w",
        )
        self.lbl_status_sub.pack(fill="x")

        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(
            "Custom.Horizontal.TProgressbar",
            troughcolor=BG2, background=ACCENT, thickness=14,
            bordercolor=BG2, lightcolor=ACCENT, darkcolor=ACCENT,
        )

        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress = ttk.Progressbar(
            body, style="Custom.Horizontal.TProgressbar",
            mode="determinate", maximum=100, variable=self.progress_var,
        )
        self.progress.pack(fill="x", padx=16, pady=(2, 4))

        self.lbl_global = tk.Label(
            body, text="", font=("Segoe UI", 9),
            bg=BG, fg=FG_DIM, anchor="w",
        )
        self.lbl_global.pack(fill="x", padx=16)

        # ── Log ───────────────────────────────────────────────────────────────
        tk.Label(body, text="Registro detallado:", font=FONT_MAIN, bg=BG, fg=FG_DIM).pack(
            anchor="w", padx=16, pady=(10, 0)
        )
        log_frame = tk.Frame(body, bg=BG)
        log_frame.pack(fill="both", expand=True, padx=16, pady=(2, 8))

        self.log = scrolledtext.ScrolledText(
            log_frame, font=FONT_MONO, bg=BG3, fg=FG,
            insertbackground=FG, relief="flat", bd=0,
            state="disabled", wrap="word", height=8,
        )
        self.log.pack(fill="both", expand=True)

        self.log.tag_config("info",     foreground=FG)
        self.log.tag_config("progress", foreground=ACCENT)
        self.log.tag_config("dim",      foreground=FG_DIM)
        self.log.tag_config("warning",  foreground=YELLOW)
        self.log.tag_config("error",    foreground=RED)
        self.log.tag_config("success",  foreground=GREEN)
        self.log.tag_config("normal",   foreground=FG)

        tk.Button(
            body, text="🗑  Limpiar registro", font=("Segoe UI", 9),
            bg=BG2, fg=FG_DIM, activebackground=BG2, activeforeground=FG,
            relief="flat", cursor="hand2",
            command=self._limpiar_log,
        ).pack(anchor="e", padx=16, pady=(0, 10))
        # Actualizar resumen cuando cambia formato o resolución
        self.formato_var.trace_add("write",    lambda *_: self.after(0, self._actualizar_resumen))
        self.resolucion_var.trace_add("write", lambda *_: self.after(0, self._actualizar_resumen))

        # Rueda del mouse: enrutada globalmente al canvas correcto
        self.bind_all("<MouseWheel>", self._on_mousewheel_global)
        self.bind_all("<Button-4>", lambda e: self._on_mousewheel_global(e, linux_dir=-1))
        self.bind_all("<Button-5>", lambda e: self._on_mousewheel_global(e, linux_dir=1))
    # ── Helpers ───────────────────────────────────────────────────────────────

    def _center_window(self, w, h):
        self.update_idletasks()
        # Limitar al tamaño de la pantalla para que no se corte la ventana
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        w = min(w, sw - 40)
        h = min(h, sh - 80)
        x = (sw - w) // 2
        y = (sh - h) // 2
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _on_mousewheel_global(self, event, linux_dir=None):
        """Enruta la rueda del mouse al canvas correcto:
        - si el cursor está sobre la lista de videos → scrollea la lista
        - si está sobre el log u otro Text → deja que el widget lo maneje
        - en cualquier otro caso → scrollea el contenedor principal
        """
        if linux_dir is not None:
            units = linux_dir
        else:
            d = getattr(event, "delta", 0)
            units = -1 if d > 0 else 1

        try:
            w = self.winfo_containing(event.x_root, event.y_root)
        except Exception:
            w = None

        cur = w
        while cur is not None and cur is not self:
            if isinstance(cur, tk.Text):
                return  # ScrolledText / Text manejan su propia rueda
            if cur is getattr(self, "list_canvas", None) or cur is getattr(self, "list_inner", None):
                try:
                    self.list_canvas.yview_scroll(units, "units")
                except tk.TclError:
                    pass
                return
            try:
                cur = cur.master
            except Exception:
                break

        try:
            self.outer_canvas.yview_scroll(units, "units")
        except tk.TclError:
            pass

    def _on_mousewheel(self, event):
        # Compatibilidad: redirige al enrutador global
        self._on_mousewheel_global(event)

    def _elegir_carpeta(self):
        carpeta = filedialog.askdirectory(title="Seleccionar carpeta de destino")
        if carpeta:
            self.carpeta_var.set(carpeta)

    def _abrir_carpeta(self):
        carpeta = self.carpeta_var.get().strip() or "descargas"
        try:
            os.makedirs(carpeta, exist_ok=True)
            if sys.platform.startswith("win"):
                os.startfile(carpeta)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.run(["open", carpeta], check=False)
            else:
                subprocess.run(["xdg-open", carpeta], check=False)
        except Exception as e:
            self._log(f"✗  No se pudo abrir la carpeta: {e}", "error")

    def _limpiar_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", tk.END)
        self.log.configure(state="disabled")

    def _toggle_theme(self):
        old = _DARK_THEME  if self.theme_name == "dark"  else _LIGHT_THEME
        new = _LIGHT_THEME if self.theme_name == "dark"  else _DARK_THEME
        self.theme_name = "light" if self.theme_name == "dark" else "dark"
        self._colors = new.copy()

        color_map = {old[k]: new[k] for k in old}
        self._remap_widget(self, color_map)

        # Actualizar tags del log que usan FG / FG_DIM
        self.log.tag_config("info",   foreground=new["FG"])
        self.log.tag_config("normal", foreground=new["FG"])
        self.log.tag_config("dim",    foreground=new["FG_DIM"])
        for tag, color in _LOG_COLORS[self.theme_name].items():
            self.log.tag_config(tag, foreground=color)

        # Actualizar estilo ttk de la barra de progreso
        ttk.Style(self).configure(
            "Custom.Horizontal.TProgressbar",
            troughcolor=new["BG2"],
            bordercolor=new["BG2"],
        )

        self.btn_theme.configure(
            text="🌙  Oscuro" if self.theme_name == "light" else "☀  Claro"
        )

    def _remap_widget(self, widget, color_map):
        """Recorre el árbol de widgets actualizando colores según color_map."""
        for opt in ("background", "foreground", "selectcolor",
                    "activebackground", "activeforeground",
                    "insertbackground", "highlightbackground"):
            try:
                current = widget.cget(opt)
                if current in color_map:
                    widget.configure(**{opt: color_map[current]})
            except tk.TclError:
                pass
        for child in widget.winfo_children():
            self._remap_widget(child, color_map)

    def _actualizar_resumen(self):
        if not self.playlist_entries or not self.check_vars:
            self.lbl_resumen.configure(text="")
            return

        seleccionados = [
            entry for entry, var in zip(self.playlist_entries, self.check_vars)
            if var.get()
        ]
        n = len(seleccionados)

        if n == 0:
            self.lbl_resumen.configure(text="⚠  Ningún video seleccionado.")
            return

        total_secs = sum(e.get("duration") or 0 for e in seleccionados)
        total_min  = total_secs / 60

        if self.formato_var.get() == "audio":
            mb_por_min = _MB_PER_MIN["audio"]
        else:
            mb_por_min = _MB_PER_MIN.get(self.resolucion_var.get(), 15.0)

        mb_est = total_min * mb_por_min
        size_str = f"~{mb_est / 1024:.2f} GB" if mb_est >= 1024 else f"~{mb_est:.0f} MB"

        h, rem  = divmod(int(total_secs), 3600)
        m, s    = divmod(rem, 60)
        dur_str = f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s"

        has_unknown = any(not e.get("duration") for e in seleccionados)
        nota = "  (estimado¹)" if has_unknown else "  (estimado)"

        self.lbl_resumen.configure(
            text=f"📊  {n} video(s) seleccionado(s)  ·  duración: {dur_str}  ·  tamaño aprox.: {size_str}{nota}"
        )

    def _log(self, msg: str, tag: str = "normal"):
        self.log.configure(state="normal")
        self.log.insert(tk.END, msg + "\n", tag)
        self.log.see(tk.END)
        self.log.configure(state="disabled")

    def log_async(self, msg: str, tag: str = "normal"):
        self.after(0, lambda: self._log(msg, tag))

    def _set_status(self, main: str, sub: str = ""):
        self.lbl_status.configure(text=main)
        self.lbl_status_sub.configure(text=sub)

    def _set_ui_descargando(self, descargando: bool):
        state_btn = "disabled" if descargando else "normal"
        self.btn_download.configure(state=state_btn, bg=BG2 if descargando else ACCENT)
        self.btn_listar.configure(state=state_btn)
        self.btn_cancel.configure(state="normal" if descargando else "disabled")
        if not descargando:
            self.progress_var.set(0)

    def _marcar_todos(self, valor: bool):
        # Solo afecta a los videos visibles (que coinciden con el filtro actual)
        filtro = self.filtro_var.get().strip().lower() if hasattr(self, "filtro_var") else ""
        for entry, v in zip(self.playlist_entries, self.check_vars):
            if not filtro or filtro in (entry.get("title") or "").lower():
                v.set(valor)

    def _marcar_solo_filtrados(self):
        """Selecciona ÚNICAMENTE los videos que coinciden con el filtro
        actual y deselecciona todos los demás. Si no hay filtro activo,
        equivale a 'Todos'."""
        filtro = self.filtro_var.get().strip().lower() if hasattr(self, "filtro_var") else ""
        if not filtro:
            self._marcar_todos(True)
            self._log("ℹ  No hay filtro activo: se marcaron todos los videos.", "info")
            self.after(0, self._actualizar_resumen)
            return

        seleccionados = 0
        for entry, v in zip(self.playlist_entries, self.check_vars):
            titulo = (entry.get("title") or "").lower()
            if filtro in titulo:
                v.set(True)
                seleccionados += 1
            else:
                v.set(False)

        self._log(
            f"🎯  Filtro '{filtro}': {seleccionados} video(s) marcados, el resto deseleccionado.",
            "success" if seleccionados > 0 else "warning",
        )
        self.after(0, self._actualizar_resumen)

    def _limpiar_lista(self):
        """Limpia sólo los widgets visuales (NO la lista de datos)."""
        for child in self.list_inner.winfo_children():
            child.destroy()

    def _format_dur(self, secs):
        if not secs:
            return ""
        secs = int(secs)
        h, rem = divmod(secs, 3600)
        m, s   = divmod(rem, 60)
        return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:d}:{s:02d}"

    def _abrir_preview(self, entry):
        url = entry.get("url")
        if not url:
            self._log("⚠  Este elemento no tiene URL para previsualizar.", "warning")
            return

        if _VLC_AVAILABLE:
            try:
                PreviewWindow(self, entry)
                return
            except Exception as e:
                self._log(f"⚠  No se pudo abrir el reproductor interno ({e}). Abriendo en el navegador…", "warning")
        else:
            self._log(
                "⚠  Reproductor interno no disponible. "
                f"Motivo: {_VLC_IMPORT_ERROR or 'módulo vlc no importable'}. "
                "Verificá que VLC esté instalado (misma arquitectura que Python, 64-bit) "
                "y que hayas hecho 'pip install python-vlc' en este venv. Abriendo en el navegador…",
                "warning",
            )

        try:
            webbrowser.open(url)
            self._set_status("Previsualización abierta en el navegador.", entry.get("title") or url)
        except Exception as e:
            self._log(f"✗  No se pudo abrir la previsualización: {e}", "error")

    def _render_lista(self):
        self._limpiar_lista()
        c = self._colors  # colores del tema activo

        if not self.playlist_entries:
            self.lbl_playlist.configure(text="No se encontraron videos.", fg=YELLOW)
            return

        # Crear check_vars una sola vez, sincronizados con playlist_entries
        if len(self.check_vars) != len(self.playlist_entries):
            self.check_vars.clear()
            for _ in self.playlist_entries:
                var = tk.BooleanVar(value=True)
                var.trace_add("write", lambda *_: self.after(0, self._actualizar_resumen))
                self.check_vars.append(var)

        filtro = self.filtro_var.get().strip().lower() if hasattr(self, "filtro_var") else ""
        visibles = 0

        for i, (entry, var) in enumerate(zip(self.playlist_entries, self.check_vars), start=1):
            titulo = entry.get("title") or entry.get("url") or "(sin título)"
            if filtro and filtro not in titulo.lower():
                continue
            visibles += 1

            row = tk.Frame(self.list_inner, bg=c["BG3"])
            row.pack(fill="x", padx=8, pady=1)
            row.columnconfigure(1, weight=1)

            dur = self._format_dur(entry.get("duration"))
            txt = f"{i:>3}.  {titulo}"
            if dur:
                txt += f"   [{dur}]"

            tk.Checkbutton(
                row, text="", variable=var,
                font=FONT_MAIN, bg=c["BG3"], fg=c["FG"],
                activebackground=c["BG3"], activeforeground=ACCENT,
                selectcolor=c["BG2"], anchor="w", relief="flat",
                justify="left",
            ).grid(row=0, column=0, sticky="nw", padx=(0, 6))

            tk.Button(
                row, text=txt, command=lambda e=entry: self._abrir_preview(e),
                font=FONT_MAIN, bg=c["BG3"], fg=ACCENT,
                activebackground=c["BG3"], activeforeground=ACCENT_H,
                relief="flat", bd=0, cursor="hand2", anchor="w",
                wraplength=680, justify="left",
            ).grid(row=0, column=1, sticky="ew")

        total = len(self.playlist_entries)
        if filtro:
            self.lbl_playlist.configure(
                text=f"Videos encontrados: {total}  ·  filtrados: {visibles}  (marcá los que querés descargar)",
                fg=c["FG"],
            )
        else:
            self.lbl_playlist.configure(
                text=f"Videos encontrados: {total}  (marcá los que querés descargar)",
                fg=c["FG"],
            )

        self.after(0, self._actualizar_resumen)

    def _cancelar(self):
        self.cancel_flag = True
        self._log("⚠  Cancelando… (terminará el archivo actual)", "warning")

    # ── Listar playlist ───────────────────────────────────────────────────────

    def _iniciar_listar(self):
        url = self.url_var.get().strip()
        if not url:
            self.log_async("⚠  Ingresá una URL primero.", "warning")
            return

        self.btn_listar.configure(state="disabled")
        self.btn_download.configure(state="disabled")
        self._set_status("Obteniendo información…", url)
        self._log(f"\n🔍  Listando: {url}", "info")

        threading.Thread(target=self._listar, args=(url,), daemon=True).start()

    def _extraer_entries(self, url: str, flat: bool):
        """Extrae la información de la URL. Devuelve (info_dict, entries_list)."""
        opts = {
            "quiet":         True,
            "no_warnings":   True,
            "skip_download": True,
            "ignoreerrors":  True,
            "retries":                 5,
            **_youtube_access_opts(),
        }
        if flat:
            opts["extract_flat"] = "in_playlist"

        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)

        entries = []
        if not info:
            return info, entries

        raw_entries = info.get("entries")

        # entries puede ser un generador en algunas versiones
        if raw_entries is not None:
            raw_list = list(raw_entries)
            self.log_async(f"   yt-dlp devolvió {len(raw_list)} entradas crudas", "dim")

            for e in raw_list:
                if not e:
                    continue
                vid_id = e.get("id")
                u = e.get("url") or e.get("webpage_url")
                if u and not u.startswith("http"):
                    # url puede venir como ID o como path
                    if "watch?v=" in u:
                        pass
                    elif vid_id:
                        u = f"https://www.youtube.com/watch?v={vid_id}"
                    else:
                        u = f"https://www.youtube.com/watch?v={u}"
                elif not u and vid_id:
                    u = f"https://www.youtube.com/watch?v={vid_id}"

                # Si no hay ni id ni url, lo descartamos
                if not u and not vid_id:
                    continue

                entries.append({
                    "title":    e.get("title") or e.get("fulltitle") or vid_id or "(sin título)",
                    "url":      u or f"https://www.youtube.com/watch?v={vid_id}",
                    "id":       vid_id,
                    "duration": e.get("duration"),
                })
        else:
            vid_id = info.get("id")
            entries.append({
                "title":    info.get("title") or vid_id or "(sin título)",
                "url":      info.get("webpage_url") or url,
                "id":       vid_id,
                "duration": info.get("duration"),
            })
        return info, entries

    def _normalizar_url_playlist(self, url: str) -> str:
        """Si la URL tiene list=XXX, devuelve la URL canónica de la playlist."""
        m = re.search(r"[?&]list=([^&]+)", url)
        if m:
            list_id = m.group(1)
            if list_id.startswith(("RD", "UL", "OL")):
                # Mix / Radio: hay que mantener el video v= para que YouTube
                # genere la mezcla. Devolvemos la URL tal cual.
                return url
            return f"https://www.youtube.com/playlist?list={list_id}"
        return url

    def _listar(self, url: str):
        try:
            url_pl = self._normalizar_url_playlist(url)
            if url_pl != url:
                self.log_async(f"   usando URL de playlist: {url_pl}", "dim")

            self.log_async("   intentando extracción rápida (flat)…", "dim")
            info, entries = self._extraer_entries(url_pl, flat=True)

            es_playlist = bool(info and (
                info.get("_type") in ("playlist", "multi_video")
                or "entries" in info
            ))

            # Fallback 1: playlist sin entries -> reintentar sin flat
            if es_playlist and not entries:
                self.log_async(
                    "   la extracción rápida no devolvió videos; "
                    "reintentando con extracción completa (más lenta)…",
                    "warning",
                )
                info, entries = self._extraer_entries(url_pl, flat=False)

            # Detectar Mix de YouTube y avisar limitación
            list_id = ""
            m = re.search(r"[?&]list=([^&]+)", url)
            if m:
                list_id = m.group(1)
            if list_id.startswith("RD"):
                self.log_async(
                    "ℹ  Detectado un Mix/Radio de YouTube (lista RD…). "
                    "Estos son generados dinámicamente y suelen mostrar "
                    "sólo unos pocos videos al inicio.",
                    "warning",
                )

            if info and es_playlist:
                titulo_pl = info.get("title", "Playlist")
                count = len(entries)
                self.after(0, lambda t=titulo_pl, c=count: self._set_status(
                    f"Playlist: {t}", f"{c} videos listados",
                ))
            elif entries:
                titulo_v = entries[0].get("title", "")
                self.after(0, lambda t=titulo_v: self._set_status("Video individual", t))
            else:
                self.after(0, lambda: self._set_status("Sin resultados.", ""))

            self.playlist_entries = entries
            self.check_vars.clear()
            self.after(0, self._render_lista)
            count_final = len(entries)
            self.after(0, lambda c=count_final: self._log(
                f"✓  {c} elemento(s) listados.",
                "success" if c > 0 else "warning",
            ))

            if count_final == 0:
                self.after(0, lambda: self._log(
                    "ℹ  Sugerencia: si es un Mix (RD…), probá copiando la URL "
                    "de una playlist creada por usuario (empieza con PL…), "
                    "o pegá el link directo del video que querés.",
                    "dim",
                ))
        except Exception as e:
            self.after(0, lambda err=e: self._log(f"✗  Error al listar: {err}", "error"))
            self.after(0, lambda err=e: self._set_status("Error al listar.", str(err)))
        finally:
            self.after(0, lambda: self.btn_listar.configure(state="normal"))
            self.after(0, lambda: self.btn_download.configure(state="normal"))

    # ── Descarga ──────────────────────────────────────────────────────────────

    def _iniciar_descarga(self):
        url     = self.url_var.get().strip()
        carpeta = self.carpeta_var.get().strip() or "descargas"
        formato = self.formato_var.get()

        if not url and not self.playlist_entries:
            self._log("⚠  Por favor ingresá una URL.", "warning")
            return

        if not _FFMPEG:
            messagebox.showerror(
                "Falta ffmpeg",
                "No se encontró ffmpeg, necesario para unir video y audio y para generar MP3.\n\n"
                "macOS: brew install ffmpeg\n"
                "Windows: copiá ffmpeg.exe y ffprobe.exe a la carpeta bin\\ y volvé a construir el .exe\n"
                "O instalá el paquete: pip install imageio-ffmpeg",
            )
            return

        urls_a_descargar = []
        if self.playlist_entries:
            for entry, var in zip(self.playlist_entries, self.check_vars):
                if var.get():
                    u = entry.get("url")
                    if u and not u.startswith("http"):
                        u = f"https://www.youtube.com/watch?v={u}"
                    urls_a_descargar.append((entry.get("title") or u, u))
            if not urls_a_descargar:
                self._log("⚠  No marcaste ningún video.", "warning")
                return
        else:
            urls_a_descargar = [(url, url)]

        self.cancel_flag = False
        self.current_total = len(urls_a_descargar)
        self.current_index = 0

        self._set_ui_descargando(True)
        self.progress_var.set(0)
        self._log(f"\n{'─'*70}", "dim")
        self._log(f"📁  Carpeta : {carpeta}", "info")
        resolucion   = self.resolucion_var.get()
        fmt_label = f"Video MP4 ({resolucion})" if formato == "video" else "Audio MP3"
        self._log(f"🎞  Formato : {fmt_label}", "info")
        self._log(f"📋  Total   : {self.current_total} archivo(s)", "info")
        fast_mode = bool(self.fast_mode_var.get()) and formato == "video"
        if formato == "video":
            modo = "ON (sin recomprimir)" if fast_mode else "OFF (recompresión libx264)"
            self._log(f"⚡  Modo rápido: {modo}", "info")
        self._log(f"{'─'*70}", "dim")

        threading.Thread(
            target=self._descargar_lote,
            args=(urls_a_descargar, carpeta, formato == "audio", resolucion, fast_mode),
            daemon=True,
        ).start()

    def _progress_hook(self, d):
        status = d.get("status")

        if status == "downloading":
            tmp = d.get("tmpfilename")
            if tmp:
                self._partials.add(tmp)
                self._partials.add(d.get("filename", tmp) + ".ytdl")
            if self.cancel_flag:
                # DownloadCancelled atraviesa ignoreerrors=True; DownloadError no.
                raise yt_dlp.utils.DownloadCancelled("Cancelado por el usuario.")

            downloaded = d.get("downloaded_bytes") or 0
            total      = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            percent    = (downloaded / total * 100) if total else 0
            speed      = (d.get("_speed_str") or "").strip()
            eta        = (d.get("_eta_str")   or "").strip()
            filename   = os.path.basename(d.get("filename", ""))

            def _update():
                self.progress_var.set(percent)
                self.lbl_status.configure(text=f"⬇  Descargando: {filename[:70]}")
                self.lbl_status_sub.configure(
                    text=f"{percent:5.1f}%   velocidad: {speed or '—'}   ETA: {eta or '—'}"
                )
                self.lbl_global.configure(
                    text=f"Archivo {self.current_index} de {self.current_total}"
                )
            self.after(0, _update)

        elif status == "finished":
            ruta = d.get("filename") or ""
            if re.search(r"\.f[\w-]+\.\w+$", ruta):
                # stream intermedio (Titulo.f137.mp4): si se cancela antes de mezclar, se borra
                self._partials.add(ruta)
            filename = os.path.basename(d.get("filename", "archivo"))
            self.after(0, lambda: self.progress_var.set(100))
            self.after(0, lambda: self.lbl_status_sub.configure(
                text=f"Procesando (convirtiendo formato)…  {filename[:60]}"
            ))
            self.log_async(f"  ✓  Descarga completa: {filename}", "success")

    def _borrar_parciales(self):
        """Borra los .part, .ytdl y streams intermedios que dejó el elemento cancelado."""
        for ruta in self._partials:
            try:
                os.remove(ruta)
            except OSError:
                pass
        self._partials.clear()

    _RES_MAP = {
        "144p": (144,  256),
        "360p": (360,  640),
        "480p": (480,  854),
        "720p": (720, 1280),
    }

    def _opciones_ydl(self, carpeta: str, solo_audio: bool, resolucion: str = "720p", fast_mode: bool = True):
        height, width = self._RES_MAP.get(resolucion, (720, 1280))
        base = {
            "outtmpl":          os.path.join(carpeta, "%(title).80s.%(ext)s"),
            "ignoreerrors":     True,
            "no_warnings":      False,
            "windowsfilenames": True,
            "logger":           GUILogger(self),
            "progress_hooks":   [self._progress_hook],
            "noprogress":       True,
            "retries":                  10,
            "fragment_retries":         10,
            # ⚡ Descarga de fragmentos en paralelo (acelera DASH/HLS)
            "concurrent_fragment_downloads": 8,
            # 📡 HTTP chunking más grande para mejor throughput en conexiones rápidas
            "http_chunk_size":            10 * 1024 * 1024,  # 10 MB
            **_youtube_access_opts(),
        }
        if _FFMPEG:
            base["ffmpeg_location"] = _FFMPEG

        if solo_audio:
            return {
                **base,
                "format": "bestaudio/best",
                "postprocessors": [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }],
            }

        # Modo rápido: bajamos directamente el mejor stream disponible hasta la
        # resolución elegida y NO recomprimimos. Preferimos H.264/AAC en MP4
        # (compatible con todo), pero si no existe a esa resolución (ej. 144p
        # suele venir solo en VP9), caemos al mejor disponible y dejamos que
        # yt-dlp lo muxee a MKV — todo con stream-copy (rapidísimo).
        if fast_mode:
            return {
                **base,
                "format": (
                    # 1) Ideal: H.264 + AAC en MP4 a la resolución pedida, hasta 30 fps
                    #    (los radios MP5 genéricos suelen no leer 60 fps)
                    f"bestvideo[vcodec^=avc1][height<={height}][fps<=?30][ext=mp4]+bestaudio[acodec^=mp4a][ext=m4a]/"
                    f"best[ext=mp4][vcodec^=avc1][acodec^=mp4a][height<={height}][fps<=?30]/"
                    # 2) Fallback: cualquier códec/contenedor a la resolución pedida
                    f"bestvideo[height<={height}]+bestaudio/"
                    f"best[height<={height}]/"
                    # 3) Último recurso: lo mejor disponible
                    f"best"
                ),
                # mp4 si los streams lo permiten, mkv como contenedor universal
                # cuando el video es VP9/AV1. Sin re-encode en ningún caso.
                "merge_output_format": "mp4/mkv",
            }

        # Modo compatibilidad: recomprime con libx264 + AAC (lento, pero garantiza
        # que cualquier reproductor lo lea exactamente con la resolución pedida).
        return {
            **base,
            "format": (
                f"bestvideo[vcodec^=avc1][height<={height}]+bestaudio[acodec^=mp4a]/"
                f"bestvideo[vcodec^=avc1][height<={height}]+bestaudio/"
                f"bestvideo[height<={height}]+bestaudio/"
                "best[ext=mp4]/"
                "best"
            ),
            "merge_output_format": "mp4",
            "postprocessors": [{
                "key": "FFmpegVideoConvertor",
                "preferedformat": "mp4",
            }],
            "postprocessor_args": [
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "23",
                "-pix_fmt", "yuv420p",
                "-vf", f"scale='min({width},iw)':-2",
                "-r", "30",
                "-c:a", "aac",
                "-b:a", "128k",
                "-ar", "44100",
                "-movflags", "+faststart",
            ],
        }

    def _descargar_lote(self, items, carpeta: str, solo_audio: bool, resolucion: str = "720p", fast_mode: bool = True):
        os.makedirs(carpeta, exist_ok=True)
        opciones = self._opciones_ydl(carpeta, solo_audio, resolucion, fast_mode)

        exitos = 0
        errores = 0
        fallidos = []  # lista de (titulo, url, motivo)

        for idx, (titulo, url) in enumerate(items, start=1):
            if self.cancel_flag:
                self.log_async("⚠  Descarga cancelada por el usuario.", "warning")
                break

            self.current_index = idx
            self.after(0, lambda t=titulo, i=idx: (
                self.progress_var.set(0),
                self.lbl_status.configure(text=f"⬇  ({i}/{self.current_total}) {t[:65]}"),
                self.lbl_status_sub.configure(text="Conectando…"),
                self.lbl_global.configure(text=f"Archivo {i} de {self.current_total}"),
            ))
            self.log_async(f"\n[{idx}/{self.current_total}] ▶  {titulo}", "info")

            # Reset del último error capturado por el logger para este ítem
            self._last_error_msg = ""
            self._partials.clear()
            cancelado = False

            try:
                with yt_dlp.YoutubeDL(opciones) as ydl:
                    ret = ydl.download([url])
                if ret == 0:
                    exitos += 1
                elif self.cancel_flag:
                    cancelado = True
                else:
                    errores += 1
                    motivo = self._last_error_msg or "Falló la descarga (motivo no reportado)"
                    fallidos.append((titulo, url, motivo))
                    self.log_async(f"✗  Falló la descarga de '{titulo}'", "error")
            except yt_dlp.utils.DownloadCancelled:
                cancelado = True
            except yt_dlp.utils.DownloadError as e:
                if self.cancel_flag:
                    cancelado = True
                else:
                    errores += 1
                    fallidos.append((titulo, url, str(e)))
                    self.log_async(f"✗  Error con '{titulo}': {e}", "error")
            except Exception as e:
                errores += 1
                fallidos.append((titulo, url, f"{type(e).__name__}: {e}"))
                self.log_async(f"✗  Error inesperado con '{titulo}': {e}", "error")

            if cancelado:
                self._borrar_parciales()
                self.log_async("⚠  Descarga cancelada por el usuario.", "warning")
                break

        def _finalizar():
            self.progress_var.set(0)
            if self.cancel_flag:
                self._set_status("Cancelado.", f"Descargados {exitos} antes de cancelar.")
            else:
                self._set_status(
                    f"✓ Terminado: {exitos} ok / {errores} errores",
                    f"Guardado en: {carpeta}",
                )
            self.lbl_global.configure(text="")
            self._set_ui_descargando(False)
            self._log(
                f"\n{'═'*70}\n"
                f"  Resultado: {exitos} descargados  |  {errores} con error\n"
                f"  Carpeta: {carpeta}\n"
                f"{'═'*70}",
                "success" if errores == 0 else "warning",
            )

            # Resumen detallado de los videos que fallaron
            if fallidos:
                self._log("\n⚠  Videos que NO se pudieron descargar:", "warning")
                lineas_dialog = []
                for i, (t, u, motivo) in enumerate(fallidos, start=1):
                    motivo_corto = (motivo or "").strip().splitlines()[0][:200] if motivo else "Sin detalle"
                    self._log(f"   {i:>2}. {t}", "error")
                    self._log(f"       URL   : {u}", "dim")
                    self._log(f"       Motivo: {motivo_corto}", "dim")
                    lineas_dialog.append(f"{i}. {t}\n   {u}\n   → {motivo_corto}")

                # Ventana emergente con el resumen para que sea fácil de ver
                try:
                    self._mostrar_resumen_fallidos(exitos, errores, fallidos, lineas_dialog)
                except Exception:
                    pass

        self.after(0, _finalizar)

    def _mostrar_resumen_fallidos(self, exitos, errores, fallidos, lineas_dialog):
        """Muestra una ventana modal con los videos que fallaron, con
        opción de copiar al portapapeles y reintentar la descarga."""
        win = tk.Toplevel(self)
        win.title("Resumen de descargas")
        win.configure(bg=self._colors["BG"])
        win.geometry("760x460")
        win.transient(self)

        c = self._colors
        tk.Label(
            win,
            text=f"✓  {exitos} descargado(s)    ✗  {errores} con error",
            font=FONT_BIG, bg=c["BG"], fg=c["FG"], anchor="w",
        ).pack(fill="x", padx=14, pady=(12, 4))

        tk.Label(
            win,
            text="Detalle de los videos que NO se pudieron descargar:",
            font=FONT_MAIN, bg=c["BG"], fg=c["FG_DIM"], anchor="w",
        ).pack(fill="x", padx=14, pady=(0, 6))

        txt = scrolledtext.ScrolledText(
            win, font=FONT_MONO, bg=c["BG3"], fg=c["FG"],
            relief="flat", bd=0, wrap="word",
        )
        txt.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        txt.insert("1.0", "\n\n".join(lineas_dialog))
        txt.configure(state="disabled")

        btns = tk.Frame(win, bg=c["BG"])
        btns.pack(fill="x", padx=14, pady=(0, 12))

        def _copiar():
            self.clipboard_clear()
            self.clipboard_append("\n\n".join(lineas_dialog))

        def _reintentar():
            items_retry = [(t, u) for (t, u, _m) in fallidos]
            win.destroy()
            self.cancel_flag = False
            self.current_total = len(items_retry)
            self.current_index = 0
            self._set_ui_descargando(True)
            self.progress_var.set(0)
            self._log(f"\n🔁  Reintentando {len(items_retry)} video(s) que fallaron…", "info")
            threading.Thread(
                target=self._descargar_lote,
                args=(
                    items_retry,
                    self.carpeta_var.get().strip() or "descargas",
                    self.formato_var.get() == "audio",
                    self.resolucion_var.get(),
                    bool(self.fast_mode_var.get()) and self.formato_var.get() == "video",
                ),
                daemon=True,
            ).start()

        tk.Button(
            btns, text="📋 Copiar lista", font=FONT_MAIN,
            bg=c["BG2"], fg=c["FG"], activebackground=ACCENT, activeforeground="white",
            relief="flat", cursor="hand2", padx=12, pady=4,
            command=_copiar,
        ).pack(side="left")

        tk.Button(
            btns, text="🔁 Reintentar fallidos", font=FONT_MAIN,
            bg=ACCENT, fg="white", activebackground=ACCENT_H, activeforeground="white",
            relief="flat", cursor="hand2", padx=12, pady=4,
            command=_reintentar,
        ).pack(side="left", padx=(8, 0))

        tk.Button(
            btns, text="Cerrar", font=FONT_MAIN,
            bg=c["BG2"], fg=c["FG"], activebackground=RED, activeforeground="white",
            relief="flat", cursor="hand2", padx=12, pady=4,
            command=win.destroy,
        ).pack(side="right")


if __name__ == "__main__":
    app = DownloaderApp()
    app.mainloop()
