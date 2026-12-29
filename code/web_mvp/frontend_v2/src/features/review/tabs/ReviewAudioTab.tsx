import { AlertCircle, FileAudio, LoaderCircle, Mic2, Play, Plus, RefreshCw } from "lucide-react";
import { audioTrackLabel, audioTrackStatusLabel, audioErrorMessage, formatAudioDuration } from "../audioLabels";
import { MeetingAudioPlayer } from "../MeetingAudioPlayer";
import type { ReviewModel } from "../useReviewModel";

type AudioProps = Pick<ReviewModel, "props" | "audio" | "navigation">;

function TrackWarnings({ audio }: AudioProps) {
  const { partialAudioFailure, completeAudioFailure, hasContinuousReplay,
    continuationTrack, audioDetail, selectedAudio, playAudioTrack } = audio;
  return (
    <>
      {partialAudioFailure ? (
        <div className="audio-review-notice audio-review-notice--warning" role="status">
          <AlertCircle size={17} aria-hidden="true" />
          <div>
            <strong>本次录音不完整</strong>
            <p>可播放已保存的轨道，但这不是完整会议回放。</p>
          </div>
        </div>
      ) : null}
      {completeAudioFailure ? (
        <div className="audio-review-notice audio-review-notice--error" role="alert">
          <AlertCircle size={17} aria-hidden="true" />
          <div>
            <strong>本次会议没有可用录音</strong>
            <p>会议文字和复盘仍然保留，你可以继续查看其他内容。</p>
          </div>
        </div>
      ) : null}
      {hasContinuousReplay && continuationTrack && audioDetail?.playbackUrl ? (
        <div className={`audio-mixed-row ${selectedAudio?.key === "continuous" ? "is-selected" : ""}`}>
          <div>
            <strong>会议全程</strong>
            <span>
              已按时间顺序串联 {continuationTrack.epochCount} 段续录 · {formatAudioDuration(continuationTrack.durationMs)}
            </span>
          </div>
          <button
            className="secondary-button compact-button"
            type="button"
            title="播放会议全程"
            aria-label="播放会议全程"
            onClick={() => playAudioTrack("continuous")}
          >
            <Play size={14} />
            播放
          </button>
        </div>
      ) : null}
    </>
  );
}

function RecordingTracks({ audio }: AudioProps) {
  const { audioTrackRows, selectedAudio, playAudioTrack, separateSystemAudio } = audio;
  return (
    <div className="audio-track-list" aria-label="会议录音轨道">
      {audioTrackRows.map(({ trackId, track, epochCount, durationMs }) => {
        const ready = track?.status === "ready" && Boolean(track.playbackUrl);
        const key = track ? `track:${track.trackId}:${track.epoch}` : null;
        const selected = key !== null && selectedAudio?.key === key;
        const label = audioTrackLabel(trackId, separateSystemAudio);
        return (
          <div key={trackId} className={`audio-track-row ${selected ? "is-selected" : ""}`}>
            <div className="audio-track-icon" aria-hidden="true">
              {trackId === "microphone" && separateSystemAudio ? <Mic2 size={18} /> : <FileAudio size={18} />}
            </div>
            <div className="audio-track-copy">
              <div className="audio-track-title">
                <strong>{label}</strong>
                <span className={`audio-track-status audio-track-status--${track?.status ?? "missing"}`}>
                  {audioTrackStatusLabel(track?.status ?? "missing")}
                </span>
              </div>
              <div className="audio-track-meta">
                <span>{formatAudioDuration(durationMs)}</span>
                {epochCount > 1 ? <span>{epochCount} 段续录</span> : null}
                {track?.errorClass ? <span>{audioErrorMessage(track.errorClass)}</span> : null}
                {!track ? <span>没有发现这条录音</span> : null}
              </div>
            </div>
            {ready && key ? (
              <button
                className="secondary-button compact-button audio-track-play"
                type="button"
                title={`播放${label}`}
                aria-label={`播放${label}`}
                onClick={() => playAudioTrack(key)}
              >
                <Play size={14} />
                播放
              </button>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

function MixedReplay({ audio }: AudioProps) {
  const { bothTracksReady, mixedReady, createMixedReplay, creatingMixed, mixedError,
    mixedNotice, mixedAsset, selectedAudio, playAudioTrack } = audio;
  return (
    <>
      {bothTracksReady && !mixedReady ? (
        <button
          className="secondary-button audio-mixed-action"
          type="button"
          onClick={() => void createMixedReplay()}
          disabled={creatingMixed}
          title="只在两条录音都保存后生成一份新的混合回放"
        >
          {creatingMixed ? <LoaderCircle className="spin" size={15} /> : <Plus size={15} />}
          {creatingMixed ? "正在生成混合回放" : "生成混合回放"}
        </button>
      ) : null}
      {mixedError ? <p className="inline-error" role="alert">{mixedError}</p> : null}
      {mixedNotice ? <p className="inline-success" role="status">{mixedNotice}</p> : null}
      {mixedReady && mixedAsset?.playbackUrl ? (
        <div className={`audio-mixed-row ${selectedAudio?.key === `mixed:${mixedAsset.assetId}` ? "is-selected" : ""}`}>
          <div>
            <strong>混合回放</strong>
            <span>新生成的本地文件，不会覆盖上面两条录音</span>
          </div>
          <button
            className="secondary-button compact-button"
            type="button"
            title="播放混合回放"
            aria-label="播放混合回放"
            onClick={() => playAudioTrack(`mixed:${mixedAsset.assetId}`)}
          >
            <Play size={14} />
            播放
          </button>
        </div>
      ) : null}
    </>
  );
}

function Playback({ props, audio, navigation }: AudioProps) {
  const { state } = props;
  const { selectedAudio, playbackError, audioRef, audioDetail, readyAudioTracks, audioTrackRows } = audio;
  return (
    <>
      {selectedAudio?.sourceUrl ? (
        <div className="audio-current-replay">
          {playbackError && <p role="alert">{playbackError}</p>}
          <div className="audio-current-replay-heading">
            <span>当前回放</span>
            <strong>{selectedAudio.label}</strong>
          </div>
          <MeetingAudioPlayer
            key={selectedAudio.key}
            audioRef={audioRef}
            sourceUrl={selectedAudio.sourceUrl}
            onLoadedMetadata={navigation.seekPending}
          />
        </div>
      ) : state.audioLoadState === "error" ? null : (
        <p className="review-empty">录音还没有可播放的文件。</p>
      )}
      <dl className="audio-facts">
        <div><dt>会议时长</dt><dd>{formatAudioDuration(audioDetail?.durationMs ?? 0)}</dd></div>
        <div><dt>录音分片</dt><dd>{audioDetail?.chunkCount ?? 0} 个</dd></div>
        <div><dt>已保存轨道</dt><dd>{readyAudioTracks.length} / {audioTrackRows.length}</dd></div>
      </dl>
    </>
  );
}

export function ReviewAudioTab(model: AudioProps) {
  const { state, onReloadAudio } = model.props;
  const { audioHasTrackData, audioRef } = model.audio;
  const { navigation } = model;
  return (
    <div className="audio-review">
      <div className="review-section-heading">
        <div>
          <span className="section-kicker">本地保存</span>
          <h2>会议录音</h2>
        </div>
        <button className="icon-button" type="button" onClick={onReloadAudio} title="重新加载录音" aria-label="重新加载录音">
          <RefreshCw size={17} />
        </button>
      </div>
      {state.audioError ? <p className="inline-error">{state.audioError}</p> : null}
      {audioHasTrackData ? (
        <>
          <TrackWarnings {...model} />
          <RecordingTracks {...model} />
          <MixedReplay {...model} />
          <Playback {...model} />
        </>
      ) : state.audioDetail?.assembled && state.audioDetail.playbackUrl ? (
        <>
          <MeetingAudioPlayer
            audioRef={audioRef}
            sourceUrl={state.audioDetail.playbackUrl}
            onLoadedMetadata={navigation.seekPending}
          />
          <dl className="audio-facts">
            <div><dt>时长</dt><dd>{formatAudioDuration(state.audioDetail.durationMs)}</dd></div>
            <div><dt>录音分片</dt><dd>{state.audioDetail.chunkCount} 个</dd></div>
            <div><dt>音轨</dt><dd>{state.audioDetail.tracks.map((track) =>
              audioTrackLabel(track, model.audio.separateSystemAudio)).join("、") || "会议录音"}</dd></div>
          </dl>
        </>
      ) : state.audioLoadState === "error" ? null : (
        <p className="review-empty">录音正在安全组装，会议文字不受影响。</p>
      )}
    </div>
  );
}
