export interface VideoEntry {
  id: string | null;
  title: string;
  url: string;
  duration: number | null;
  thumbnail: string | null;
}

export interface InfoResponse {
  type: "video" | "playlist";
  title: string;
  count: number;
  entries: VideoEntry[];
}

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

/** Texto del error de la API: usa `detail` si viene en JSON; si no, el cuerpo o el código HTTP. */
async function errorText(res: Response): Promise<string> {
  const txt = await res.text();
  try {
    const detail = JSON.parse(txt)?.detail;
    if (typeof detail === "string" && detail) return detail;
  } catch {
    /* el cuerpo no era JSON */
  }
  return txt || `Error ${res.status}`;
}

/** Traduce los errores más comunes de yt-dlp y de la red a un mensaje que se entienda. */
export function friendlyError(raw: unknown): string {
  const msg = raw instanceof Error ? raw.message : String(raw ?? "");
  const rules: [RegExp, string][] = [
    [/Failed to fetch|NetworkError|Load failed/i, "No se pudo conectar con el servidor. ¿Está encendido?"],
    [/Private video/i, "El video es privado."],
    [/Video unavailable|no longer available|has been removed/i, "El video no está disponible."],
    [/confirm you.?re not a bot|Sign in to confirm/i, "YouTube pidió verificación anti-bot: el servidor necesita cookies o salir por otra red."],
    [/age.restricted|confirm your age/i, "El video tiene restricción de edad."],
    [/HTTP Error 429|Too Many Requests/i, "YouTube limitó las solicitudes; espera unos minutos."],
    [/ffmpeg/i, "El servidor no tiene ffmpeg instalado."],
  ];
  for (const [rx, text] of rules) if (rx.test(msg)) return text;
  return msg.replace(/^yt-dlp:\s*/i, "").replace(/^ERROR:\s*/i, "").slice(0, 220);
}

/**
 * Pregunta al backend qué títulos de la lista ya existen como archivo
 * en la carpeta local indicada. Devuelve array vacío si falla (no bloquea).
 */
export async function checkExists(folder: string, titles: string[]): Promise<string[]> {
  try {
    const res = await fetch(`${API_URL}/api/exists`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ folder, titles }),
    });
    if (!res.ok) return [];
    const data = await res.json();
    return data.existing ?? [];
  } catch {
    return [];
  }
}

export async function fetchInfo(url: string): Promise<InfoResponse> {
  const res = await fetch(`${API_URL}/api/info`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url }),
  });
  if (!res.ok) throw new Error(await errorText(res));
  return res.json();
}

export interface DownloadParams {
  url: string;
  formato: "video" | "audio";
  calidad: string;
}

/**
 * Descarga un único video. Devuelve un Blob y el nombre sugerido del archivo.
 * onProgress recibe (bytesRecibidos, bytesTotales|null).
 */
export async function downloadVideo(
  params: DownloadParams,
  onProgress?: (received: number, total: number | null) => void,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string }> {
  const res = await fetch(`${API_URL}/api/download`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
    signal,
  });

  if (!res.ok) throw new Error(await errorText(res));

  // Extraer nombre desde Content-Disposition
  const cd = res.headers.get("content-disposition") || "";
  let filename = "video";
  const m = cd.match(/filename\*?=(?:UTF-8'')?["]?([^";]+)["]?/i);
  if (m) filename = decodeURIComponent(m[1]);

  const totalHeader = res.headers.get("content-length");
  const total = totalHeader ? parseInt(totalHeader, 10) : null;

  if (!res.body || !onProgress) {
    const blob = await res.blob();
    return { blob, filename };
  }

  const reader = res.body.getReader();
  const chunks: Uint8Array[] = [];
  let received = 0;

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    if (value) {
      chunks.push(value);
      received += value.length;
      onProgress(received, total);
    }
  }

  const blob = new Blob(chunks as BlobPart[]);
  return { blob, filename };
}

export function triggerBrowserDownload(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
