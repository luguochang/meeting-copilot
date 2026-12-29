import { useEffect, useRef, useState, type RefObject } from "react";

const AUDIO_METADATA_TIMEOUT_MS = 3_500;

interface MeetingAudioPlayerProps {
  audioRef: RefObject<HTMLAudioElement>;
  sourceUrl: string;
  onLoadedMetadata(): void;
}

function useAudioSource(sourceUrl: string) {
  const [resolvedSource, setResolvedSource] = useState(sourceUrl);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [retryGeneration, setRetryGeneration] = useState(0);
  const metadataLoadedRef = useRef(false);
  const fallbackRef = useRef<() => void>(() => undefined);
  const timeoutRef = useRef<number | null>(null);
  return { resolvedSource, setResolvedSource, status, setStatus, retryGeneration, setRetryGeneration,
    metadataLoadedRef, fallbackRef, timeoutRef };
}

function useMetadataFallback(sourceUrl: string, player: ReturnType<typeof useAudioSource>) {
  const { retryGeneration, fallbackRef, metadataLoadedRef, timeoutRef, setResolvedSource, setStatus } = player;
  useEffect(() => {
    const controller = new AbortController();
    let disposed = false;
    let fallbackStarted = false;
    let blobUrl: string | null = null;

    metadataLoadedRef.current = false;
    setResolvedSource(sourceUrl);
    setStatus("loading");

    const loadBlobFallback = async () => {
      if (fallbackStarted || disposed) return;
      fallbackStarted = true;
      try {
        const response = await fetch(sourceUrl, {
          headers: { Accept: "audio/wav" },
          credentials: "same-origin",
          signal: controller.signal,
        });
        if (!response.ok) throw new Error(`录音读取失败（${response.status}）`);
        const blob = await response.blob();
        if (blob.size < 44) throw new Error("录音文件不完整");
        if (disposed) return;
        blobUrl = URL.createObjectURL(blob);
        setResolvedSource(blobUrl);
      } catch {
        if (!disposed && !controller.signal.aborted) {
          setStatus("error");
        }
      }
    };

    fallbackRef.current = () => {
      void loadBlobFallback();
    };
    timeoutRef.current = window.setTimeout(() => {
      if (!metadataLoadedRef.current) fallbackRef.current();
    }, AUDIO_METADATA_TIMEOUT_MS);

    return () => {
      disposed = true;
      controller.abort();
      fallbackRef.current = () => undefined;
      if (timeoutRef.current !== null) window.clearTimeout(timeoutRef.current);
      timeoutRef.current = null;
      if (blobUrl) URL.revokeObjectURL(blobUrl);
    };
  }, [retryGeneration, sourceUrl, fallbackRef, metadataLoadedRef, timeoutRef, setResolvedSource, setStatus]);
}

export function MeetingAudioPlayer({ audioRef, sourceUrl, onLoadedMetadata }: MeetingAudioPlayerProps) {
  const player = useAudioSource(sourceUrl);
  useMetadataFallback(sourceUrl, player);
  const { resolvedSource, status, setStatus, setRetryGeneration, metadataLoadedRef, fallbackRef, timeoutRef } = player;
  const handleLoadedMetadata = () => {
    const duration = audioRef.current?.duration ?? 0;
    if (!Number.isFinite(duration) || duration <= 0) {
      fallbackRef.current();
      return;
    }
    metadataLoadedRef.current = true;
    if (timeoutRef.current !== null) window.clearTimeout(timeoutRef.current);
    timeoutRef.current = null;
    setStatus("ready");
    onLoadedMetadata();
  };

  const handleError = () => {
    if (resolvedSource === sourceUrl) {
      fallbackRef.current();
      return;
    }
    setStatus("error");
  };

  return (
    <>
      <audio
        ref={audioRef}
        controls
        preload="metadata"
        src={resolvedSource}
        onLoadedMetadata={handleLoadedMetadata}
        onError={handleError}
      >
        当前环境不支持音频播放。
      </audio>
      {status === "loading" ? <p className="rail-empty" role="status">正在准备录音回放...</p> : null}
      {status === "error" ? (
        <div className="inline-error" role="alert">
          <span>录音已保存，但播放器加载失败。</span>
          <button className="secondary-button" type="button" onClick={() => setRetryGeneration((value) => value + 1)}>
            重试播放
          </button>
        </div>
      ) : null}
    </>
  );
}
