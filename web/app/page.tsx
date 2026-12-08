"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  checkExists,
  downloadVideo,
  fetchInfo,
  friendlyError,
  triggerBrowserDownload,
  type VideoEntry,
} from "@/lib/api";
import styles from "./page.module.css";

type Formato = "video" | "audio";
type LogTag = "info" | "success" | "error" | "warning" | "dim";
type ItemStatus = "queued" | "downloading" | "done" | "error";
type ServerState = "checking" | "waking" | "online" | "offline";
type Summary = { ok: number; err: number };
type Job = { entryIdx: number | null; entry: VideoEntry };

const CALIDADES: { value: string; label: string }[] = [
  { value: "144",  label: "144p" },
  { value: "240",  label: "240p" },
  { value: "360",  label: "360p" },
  { value: "480",  label: "480p" },
  { value: "720",  label: "720p" },
  { value: "1080", label: "1080p" },
  { value: "mp5",  label: "📼 MP5 (720p 30fps H.264+AAC)" },
];

const cx = (...c: (string | false | null | undefined)[]) => c.filter(Boolean).join(" ");

function formatDur(secs: number | null): string {
  if (!secs) return "";
  const s = Math.floor(secs);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  return h
    ? `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`
    : `${m}:${String(r).padStart(2, "0")}`;
}

function formatTotal(secs: number): string {
  const h = Math.floor(secs / 3600);
  const m = Math.floor((secs % 3600) / 60);
  return h ? `${h} h ${String(m).padStart(2, "0")} min` : `${m} min`;
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

const thumbUrl = (e: VideoEntry) =>
  e.id ? `https://i.ytimg.com/vi/${e.id}/mqdefault.jpg` : e.thumbnail;

function Icon({ name, className }: { name: "check" | "x" | "play" | "chev"; className?: string }) {
  const p = { fill: "none", stroke: "currentColor", strokeWidth: 2, strokeLinecap: "round", strokeLinejoin: "round" } as const;
  return (
    <svg className={className} viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false">
      {name === "check" && <path d="M3 8.6l3.2 3.2L13 4.8" {...p} />}
      {name === "x" && <path d="M4 4l8 8M12 4l-8 8" {...p} />}
      {name === "chev" && <path d="M6 3.5L10.5 8 6 12.5" {...p} />}
      {name === "play" && <path d="M5.5 3.5v9l7-4.5z" fill="currentColor" stroke="none" />}
    </svg>
  );
}

export default function Home() {
  const [url, setUrl] = useState("");
  const [formato, setFormato] = useState<Formato>("video");
  const [calidad, setCalidad] = useState<string>("720");
  const [folderPath, setFolderPath] = useState<string>(() =>
    typeof window !== "undefined" ? (localStorage.getItem("folderPath") ?? "") : ""
  );
  const [existingIndices, setExistingIndices] = useState<Set<number>>(new Set());

  const [entries, setEntries] = useState<VideoEntry[]>([]);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [playlistTitle, setPlaylistTitle] = useState<string>("");
  const [listLabel, setListLabel] = useState<string>("");

  const [loading, setLoading] = useState(false);
  const [downloading, setDownloading] = useState(false);

  const [currentIdx, setCurrentIdx] = useState(0);
  const [currentTotal, setCurrentTotal] = useState(0);
  const [currentTitle, setCurrentTitle] = useState<string>("");
  const [progress, setProgress] = useState(0);   // 0-100
  const [downloadedBytes, setDownloadedBytes] = useState(0);
  const [totalBytes, setTotalBytes] = useState<number | null>(null);

  const [statuses, setStatuses] = useState<Record<number, ItemStatus>>({});
  const [reasons, setReasons] = useState<Record<number, string>>({});
  const [activeIdx, setActiveIdx] = useState<number | null>(null);
  const [summary, setSummary] = useState<Summary | null>(null);

  const [logs, setLogs] = useState<{ msg: string; tag: LogTag }[]>([]);
  const [logOpen, setLogOpen] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [cancelToken, setCancelToken] = useState<AbortController | null>(null);

  const [server, setServer] = useState<ServerState>("checking");
  const [healthTick, setHealthTick] = useState(0);
  const logRef = useRef<HTMLDivElement>(null);

  const apiUrl = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

  const log = (msg: string, tag: LogTag = "info", openOnError = true) => {
    setLogs((prev) => [...prev, { msg, tag }]);
    if (tag === "error" && openOnError) setLogOpen(true);
  };

  // Estado del servidor: avisa si está apagado o «despertando» (planes gratuitos que se duermen)
  useEffect(() => {
    let alive = true;
    const ac = new AbortController();
    const wake = setTimeout(() => alive && setServer((s) => (s === "checking" ? "waking" : s)), 3500);
    const kill = setTimeout(() => ac.abort(), 60000);
    fetch(`${apiUrl}/`, { signal: ac.signal })
      .then((r) => alive && setServer(r.ok ? "online" : "offline"))
      .catch(() => alive && setServer("offline"))
      .finally(() => {
        clearTimeout(wake);
        clearTimeout(kill);
      });
    return () => {
      alive = false;
      ac.abort();
      clearTimeout(wake);
      clearTimeout(kill);
    };
  }, [apiUrl, healthTick]);

  // Persiste la carpeta entre sesiones
  useEffect(() => {
    if (typeof window !== "undefined") localStorage.setItem("folderPath", folderPath);
  }, [folderPath]);

  // El registro baja solo al último mensaje
  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [logs, logOpen]);

  const toggleAll = (value: boolean) => {
    setSelected(value ? new Set(entries.map((_, i) => i)) : new Set());
  };

  const toggleOne = (i: number) => {
    setSelected((prev) => {
      const next = new Set(prev);
      next.has(i) ? next.delete(i) : next.add(i);
      return next;
    });
  };

  const handleListar = async () => {
    if (!url.trim()) {
      log("⚠ Ingresá una URL primero.", "warning");
      return;
    }
    setLoading(true);
    setEntries([]);
    setSelected(new Set());
    setExistingIndices(new Set());
    setPlaylistTitle("");
    setStatuses({});
    setReasons({});
    setSummary(null);
    setListError(null);
    log(`🔍 Listando: ${url}`, "info");
    try {
      const info = await fetchInfo(url.trim());

      // Si hay carpeta definida, verificar cuáles ya existen
      let existingSet: Set<number> = new Set();
      if (folderPath.trim()) {
        const existing = await checkExists(folderPath.trim(), info.entries.map((e) => e.title));
        if (existing.length > 0) {
          const titleSet = new Set(existing);
          existingSet = new Set(info.entries.map((e, i) => titleSet.has(e.title) ? i : -1).filter((i) => i >= 0));
          setExistingIndices(existingSet);
          log(`📂 ${existingSet.size} ya existe(n) en la carpeta → deseleccionado(s).`, "info");
        }
      }

      setEntries(info.entries);
      setSelected(new Set(info.entries.map((_, i) => i).filter((i) => !existingSet.has(i))));
      setPlaylistTitle(info.title);
      setListLabel(info.type === "playlist" ? "Lista de reproducción" : "Video");
      log(`✓ ${info.count} elemento(s) listados.`, "success");
    } catch (e) {
      const reason = friendlyError(e);
      setListError(reason);
      log(`✗ ${reason}`, "error", false);
    } finally {
      setLoading(false);
    }
  };

  const runDownload = async (indices: number[] | null) => {
    const jobs: Job[] =
      indices !== null
        ? indices.map((i) => ({ entryIdx: i, entry: entries[i] }))
        : url.trim()
        ? [{ entryIdx: null, entry: { id: null, title: url.trim(), url: url.trim(), duration: null, thumbnail: null } }]
        : [];

    if (jobs.length === 0) {
      log("⚠ Seleccioná al menos un video (o pegá una URL).", "warning");
      return;
    }

    const ac = new AbortController();
    setCancelToken(ac);
    setSummary(null);
    setDownloading(true);
    setCurrentTotal(jobs.length);
    setStatuses((prev) => {
      const next = { ...prev };
      for (const j of jobs) if (j.entryIdx !== null) next[j.entryIdx] = "queued";
      return next;
    });
    setReasons((prev) => {
      const next = { ...prev };
      for (const j of jobs) if (j.entryIdx !== null) delete next[j.entryIdx];
      return next;
    });
    log("─".repeat(34), "dim");
    log(`📋 Iniciando ${jobs.length} descarga(s)`, "info");
    log(`🎞 Formato: ${formato === "video" ? (calidad === "mp5" ? "Video MP4 — preset MP5 (720p)" : `Video MP4 ${calidad}p`) : "Audio MP3"}`, "info");
    log("─".repeat(34), "dim");

    const mark = (idx: number | null, status: ItemStatus) => {
      if (idx === null) return;
      setStatuses((prev) => ({ ...prev, [idx]: status }));
    };

    let ok = 0;
    let err = 0;

    for (let n = 0; n < jobs.length; n++) {
      if (ac.signal.aborted) break;
      const { entryIdx, entry } = jobs[n];
      setCurrentIdx(n + 1);
      setCurrentTitle(entry.title);
      setProgress(0);
      setDownloadedBytes(0);
      setTotalBytes(null);
      setActiveIdx(entryIdx);
      mark(entryIdx, "downloading");
      log(`\n[${n + 1}/${jobs.length}] ▶ ${entry.title}`, "info");
      try {
        const { blob, filename } = await downloadVideo(
          { url: entry.url, formato, calidad },
          (received, total) => {
            setDownloadedBytes(received);
            setTotalBytes(total);
            if (total) setProgress((received / total) * 100);
          },
          ac.signal,
        );
        triggerBrowserDownload(blob, filename);
        log(`  ✓ Descargado: ${filename}`, "success");
        mark(entryIdx, "done");
        ok++;
      } catch (e) {
        if (ac.signal.aborted) {
          log("⚠ Descarga cancelada por el usuario.", "warning");
          break;
        }
        const reason = friendlyError(e);
        log(`  ✗ ${reason}`, "error");
        mark(entryIdx, "error");
        if (entryIdx !== null) setReasons((prev) => ({ ...prev, [entryIdx]: reason }));
        err++;
      }
    }

    // Lo que quedó en cola o a medias por cancelar vuelve a estado neutro
    setStatuses((prev) => {
      const next = { ...prev };
      for (const k of Object.keys(next)) {
        const s = next[Number(k)];
        if (s === "queued" || s === "downloading") delete next[Number(k)];
      }
      return next;
    });
    setDownloading(false);
    setCancelToken(null);
    setProgress(0);
    setCurrentTitle("");
    setActiveIdx(null);
    if (!ac.signal.aborted) {
      setSummary({ ok, err });
      log(`\n${"═".repeat(34)}`, "dim");
      log(`Resultado: ${ok} ok / ${err} con error`, err === 0 ? "success" : "warning");
      log("═".repeat(34), "dim");
    }
  };

  const handleCancelar = () => {
    if (cancelToken) {
      cancelToken.abort();
      log("⚠ Cancelando…", "warning");
    }
  };

  const selectedCount = selected.size;
  const failed = useMemo(
    () => Object.keys(statuses).filter((k) => statuses[Number(k)] === "error").map(Number).sort((a, b) => a - b),
    [statuses],
  );
  const totalSecs = useMemo(
    () => [...selected].reduce((acc, i) => acc + (entries[i]?.duration || 0), 0),
    [selected, entries],
  );
  const hasError = logs.some((l) => l.tag === "error");

  const progressLabel = useMemo(() => {
    if (!downloading) return "";
    if (progress === 0 && downloadedBytes === 0) return "El servidor está preparando el archivo…";
    const pct = progress.toFixed(1);
    const bytes = totalBytes
      ? `${formatBytes(downloadedBytes)} / ${formatBytes(totalBytes)}`
      : `${formatBytes(downloadedBytes)} (tamaño desconocido)`;
    return `${pct}%  ·  ${bytes}`;
  }, [downloading, progress, downloadedBytes, totalBytes]);

  const canDownload = !downloading && (entries.length > 0 ? selectedCount > 0 : url.trim().length > 0);
  const primaryLabel = downloading
    ? `Descargando ${currentIdx} de ${currentTotal}…`
    : entries.length > 0
    ? `⬇ Descargar ${selectedCount} ${selectedCount === 1 ? "video" : "videos"}`
    : "⬇ Descargar";

  return (
    <main className={styles.main}>
      <header className={styles.header}>
        <h1>▶ Descargador de YouTube</h1>
      </header>

      <section className={styles.card}>
        <label className={styles.label} htmlFor="url">URL del video / playlist</label>
        <form
          className={styles.row}
          onSubmit={(e) => {
            e.preventDefault();
            handleListar();
          }}
        >
          <input
            id="url"
            type="text"
            value={url}
            onChange={(e) => {
              setUrl(e.target.value);
              if (listError) setListError(null);
            }}
            placeholder="https://www.youtube.com/watch?v=…"
            className={styles.urlInput}
            disabled={loading || downloading}
            autoComplete="off"
            spellCheck={false}
          />
          <button
            type="submit"
            disabled={loading || downloading}
            className={styles.btnSecondary}
          >
            {loading ? "Buscando…" : "🔍 Listar"}
          </button>
        </form>
        {listError && (
          <p className={styles.fieldError} role="alert">
            <Icon name="x" />
            {listError}
          </p>
        )}

        <div>
          <label className={styles.label} htmlFor="folder">
            Carpeta local (opcional — omite los que ya están)
          </label>
          <input
            id="folder"
            type="text"
            value={folderPath}
            onChange={(e) => setFolderPath(e.target.value)}
            placeholder="C:\Music\MP5   o   /Users/tu/Musica"
            className={styles.urlInput}
            disabled={loading || downloading}
            spellCheck={false}
            autoComplete="off"
          />
        </div>

        <div className={styles.grid2}>
          <div>
            <label className={styles.label}>Formato</label>
            <div className={styles.radioRow}>
              <label className={styles.radio}>
                <input
                  type="radio"
                  checked={formato === "video"}
                  onChange={() => setFormato("video")}
                  disabled={downloading}
                />
                🎬 Video MP4
              </label>
              <label className={styles.radio}>
                <input
                  type="radio"
                  checked={formato === "audio"}
                  onChange={() => setFormato("audio")}
                  disabled={downloading}
                />
                🎵 Audio MP3
              </label>
            </div>
          </div>

          <div>
            <label className={styles.label}>Calidad (video)</label>
            <select
              value={calidad}
              onChange={(e) => setCalidad(e.target.value)}
              disabled={formato === "audio" || downloading}
              className={styles.select}
            >
              {CALIDADES.map((c) => (
                <option key={c.value} value={c.value}>{c.label}</option>
              ))}
            </select>
          </div>
        </div>
      </section>

      {entries.length === 0 && !loading && !downloading && (
        <section className={cx(styles.card, styles.empty)}>
          <span className={styles.emptyIcon}><Icon name="play" /></span>
          <p className={styles.emptyTitle}>Pegá un enlace de YouTube y tocá Listar</p>
          <p className={styles.emptyText}>
            Funciona con un video suelto o con una lista de reproducción; en las listas elegís cuáles bajar.
          </p>
          <div className={styles.chips}>
            <span className={styles.chip}>MP4 H.264 + AAC</span>
            <span className={styles.chip}>MP3 192k</span>
            <span className={styles.chip}>Preset MP5 para radios de auto</span>
          </div>
        </section>
      )}

      {loading && (
        <section className={styles.card} aria-busy="true" aria-label="Buscando videos">
          <div className={styles.videoList}>
            {[0, 1, 2, 3].map((i) => (
              <div key={i} className={styles.skel}>
                <span />
                <span className={styles.skelBox} />
                <span className={styles.skelLine} style={{ width: `${70 - i * 9}%` }} />
              </div>
            ))}
          </div>
        </section>
      )}

      {entries.length > 0 && (
        <section className={styles.card}>
          <div className={styles.listHeader}>
            <div className={styles.listTitle}>
              <strong title={playlistTitle}>{playlistTitle}</strong>
              <span className={styles.listMeta}>
                {listLabel} · {entries.length} {entries.length === 1 ? "video" : "videos"} · {selectedCount} marcados
                {totalSecs > 0 && ` · ${formatTotal(totalSecs)}`}
              </span>
            </div>
            <div>
              <button onClick={() => toggleAll(true)}  className={styles.btnGhost} disabled={downloading}>☑ Todos</button>
              <button onClick={() => toggleAll(false)} className={styles.btnGhost} disabled={downloading}>☐ Ninguno</button>
            </div>
          </div>
          <div className={styles.videoList}>
            {entries.map((e, i) => {
              const st = statuses[i];
              const thumb = thumbUrl(e);
              return (
                <label key={i} className={cx(styles.videoItem, activeIdx === i && styles.videoActive)}>
                  <input
                    type="checkbox"
                    checked={selected.has(i)}
                    onChange={() => toggleOne(i)}
                    disabled={downloading}
                  />
                  <span className={styles.thumb}>
                    {thumb && (
                      <img
                        src={thumb}
                        alt=""
                        loading="lazy"
                        decoding="async"
                        referrerPolicy="no-referrer"
                        onError={(ev) => {
                          ev.currentTarget.style.display = "none";
                        }}
                      />
                    )}
                    {e.duration ? <span className={styles.thumbDur}>{formatDur(e.duration)}</span> : null}
                  </span>
                  <span className={styles.videoMain}>
                    <span className={styles.videoTitle} title={e.title}>{e.title}</span>
                    <span className={styles.videoSub}>#{i + 1}</span>
                    {st === "error" && reasons[i] && <span className={styles.videoErr}>{reasons[i]}</span>}
                  </span>
                  <span className={styles.state}>
                    {existingIndices.has(i) && st !== "done" && st !== "downloading" && (
                      <span className={cx(styles.badge, styles.badgeExists)}>📂 Ya existe</span>
                    )}
                    {st === "queued" && <span>En cola</span>}
                    {st === "downloading" && (
                      <>
                        <span>{progress > 0 ? `${progress.toFixed(0)} %` : "Preparando…"}</span>
                        <span className={styles.miniBar}><i style={{ width: `${progress}%` }} /></span>
                      </>
                    )}
                    {st === "done" && (
                      <span className={cx(styles.badge, styles.badgeDone)}><Icon name="check" />Listo</span>
                    )}
                    {st === "error" && (
                      <span className={cx(styles.badge, styles.badgeErr)}><Icon name="x" />Error</span>
                    )}
                  </span>
                </label>
              );
            })}
          </div>
        </section>
      )}

      <section className={styles.actions}>
        <button
          onClick={() => runDownload(entries.length > 0 ? [...selected].sort((a, b) => a - b) : null)}
          disabled={!canDownload}
          className={styles.btnPrimary}
        >
          {primaryLabel}
        </button>
        {downloading && (
          <button onClick={handleCancelar} className={styles.btnDanger}>
            ✕ Cancelar
          </button>
        )}
      </section>

      {downloading && (
        <section className={styles.statusCard}>
          <div className={styles.statusTitle}>
            ⬇ ({currentIdx}/{currentTotal}) {currentTitle}
          </div>
          <div className={styles.statusSub}>{progressLabel}</div>
          <div className={styles.progressBar}>
            <div className={styles.progressFill} style={{ width: `${progress}%` }} />
          </div>
        </section>
      )}

      {summary && !downloading && (
        <div
          className={cx(styles.summary, summary.err === 0 ? styles.summaryOk : styles.summaryWarn)}
          role="status"
        >
          <div className={styles.summaryText}>
            <span className={styles.okText}>
              ✓ {summary.ok} {summary.ok === 1 ? "descargado" : "descargados"}
            </span>
            {summary.err > 0 && <span className={styles.errText}>✗ {summary.err} con error</span>}
          </div>
          {failed.length > 0 && (
            <button className={styles.btnRetry} onClick={() => runDownload(failed)}>
              ↻ Reintentar {failed.length === 1 ? "el fallido" : `los ${failed.length} fallidos`}
            </button>
          )}
        </div>
      )}

      <details
        className={styles.logCard}
        open={logOpen}
        onToggle={(e) => setLogOpen((e.currentTarget as HTMLDetailsElement).open)}
      >
        <summary>
          <Icon name="chev" className={styles.chev} />
          <span>Registro</span>
          <span className={styles.logCount}>{logs.length}</span>
          {hasError && <span className={styles.logErrDot} title="Hubo errores" />}
          <span className={styles.logSpacer} />
        </summary>
        <div className={styles.logBody}>
          <div ref={logRef} className={styles.log} role="log">
            {logs.length === 0
              ? "Todavía no hay mensajes."
              : logs.map((l, i) => (
                  <div key={i} className={styles[`log_${l.tag}`]}>{l.msg}</div>
                ))}
          </div>
          <div>
            <button className={styles.btnGhost} onClick={() => setLogs([])}>🗑 Limpiar</button>
          </div>
        </div>
      </details>

      <footer className={styles.footer}>
        <span className={styles.server} title={apiUrl}>
          <span
            className={cx(
              styles.dot,
              server === "online" && styles.dotOnline,
              server === "offline" && styles.dotOffline,
              server === "waking" && styles.dotWaking,
            )}
          />
          {server === "checking" && "Conectando con el servidor…"}
          {server === "waking" && "Despertando el servidor…"}
          {server === "online" && "Servidor conectado"}
          {server === "offline" && "Sin conexión con el servidor"}
        </span>
        {server === "offline" && (
          <button
            className={styles.linkBtn}
            onClick={() => {
              setServer("checking");
              setHealthTick((t) => t + 1);
            }}
          >
            Reintentar
          </button>
        )}
        <a href="https://github.com/Estebanjgg/descargar-video-youtube-script" target="_blank" rel="noopener noreferrer">
          GitHub
        </a>
      </footer>
    </main>
  );
}
