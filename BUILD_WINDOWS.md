# Construir el ejecutable para Windows (.exe)

Este documento explica cómo generar `YouTubeDownloader.exe` a partir de
`youtube_downloader_gui.py`.

---

## 1) Requisitos en la máquina Windows

1. **Python 3.10 o superior** desde <https://www.python.org/downloads/windows/>
   - Durante la instalación, marcá la casilla **“Add Python to PATH”**.
2. **Node.js 22 o superior** desde <https://nodejs.org/>.
   - yt-dlp lo usa para resolver los desafíos JavaScript de YouTube.
   - Tiene que estar instalado y en el `PATH` en cada PC donde se ejecute el `.exe`.
   - Verificá la instalación con `node --version`.
3. **(Opcional) Tu propio FFmpeg.** El `.exe` ya incluye uno gracias al paquete
   `imageio-ffmpeg` (se instala con `requirements.txt`), así que no hace falta
   hacer nada. Solo si preferís una build completa:
   - Descargar el zip *“ffmpeg-release-essentials”* desde
     <https://www.gyan.dev/ffmpeg/builds/>.
   - Extraerlo y copiar los dos archivos siguientes a una carpeta llamada
     `bin\` dentro del proyecto:
     - `ffmpeg.exe`
     - `ffprobe.exe`
   - Estructura final esperada:

     ```
     descargar-video-youtube-script\
         bin\
             ffmpeg.exe
             ffprobe.exe
         youtube_downloader_gui.py
         build_windows.bat
         youtube_downloader.spec
     ```

   > Si agregás `bin\`, la app usa ese ffmpeg; si no, usa el de `imageio-ffmpeg`
   > (o el que haya en el PATH del sistema). Si no encuentra ninguno, avisa al
   > abrir y no deja descargar.

---

## 2) Pasos para construir el `.exe`

Opción A — **automática** (lo más fácil):

1. Hacé **doble clic** en `build_windows.bat`.
2. Esperá a que termine (la primera vez tarda unos minutos: crea el entorno
   virtual, instala dependencias y empaqueta).
3. Cuando termine vas a ver el ejecutable en:

   ```
   dist\YouTubeDownloader.exe
   ```

   Ese archivo en la raíz de `dist` es siempre el resultado actual del build.
   Las carpetas adicionales que ya existan dentro de `dist` son copias de builds
   anteriores y no se usan como salida. El build las conserva y no crea carpetas
   nuevas para versiones de prueba.

Opción B — **manual** (PowerShell o `cmd`):

```bat
python -m venv .venv
.venv\Scripts\activate
pip install --upgrade pip
pip install -r requirements.txt
pip install --upgrade "yt-dlp[default]>=2026.12.6"
pyinstaller --noconfirm --clean youtube_downloader.spec
```

El resultado queda en `dist\YouTubeDownloader.exe`. Si ya existe, PyInstaller
lo reemplaza; cerrá el programa antes de construir si está abierto.

---

## 3) Distribuir el ejecutable

- El archivo `dist\YouTubeDownloader.exe` es **un único archivo** para Windows
  10/11 (64-bit), pero el equipo donde se ejecute también necesita Node.js 22+
  instalado y en el `PATH`.
- El `.exe` incluye ffmpeg (el de `bin\` si lo agregaste, o el de
  `imageio-ffmpeg`): el usuario final no necesita instalar nada.
- El primer arranque puede tardar 3-5 segundos (PyInstaller descomprime).
- Al abrirse, la app comprueba si hay una release más nueva de yt-dlp y ofrece
  abrir su página de descarga. Descargá el nuevo `.exe` y cerrá la app antes de
  reemplazar el anterior.
- GitHub Actions revisa PyPI diariamente y publica un `.exe` nuevo cuando detecta
  una versión de yt-dlp que todavía no tiene release en este repositorio.
  La primera release se crea al integrar estos cambios en `main`, o al ejecutar
  manualmente el workflow **Build latest yt-dlp release** desde GitHub Actions.

---

## 4) Problemas comunes

| Problema | Solución |
|---|---|
| `python` no se reconoce como comando | Reinstalar Python y marcar “Add Python to PATH”. |
| Windows Defender / SmartScreen bloquea el .exe | Es normal en ejecutables sin firma. Clic en **“Más información” → “Ejecutar de todas formas”**. Para distribuir oficialmente, hay que firmar el binario. |
| La app avisa «No se encontró ffmpeg» | Comprobar que `pip install -r requirements.txt` terminó sin errores (instala `imageio-ffmpeg`) y volver a construir; o copiar `ffmpeg.exe` y `ffprobe.exe` a `bin\`. |
| El `.exe` pesa mucho (~70-100 MB) | Es esperado: incluye Python + Tcl/Tk + yt-dlp + ffmpeg. |

---

## 5) (Opcional) Ícono personalizado

Si querés un ícono propio:

1. Creá la carpeta `assets\` en la raíz del proyecto.
2. Poné ahí un archivo `icon.ico` (256×256, formato `.ico`).
3. Volvé a construir: el spec lo detecta automáticamente.
