import { useEffect, useState } from 'react'
import { site } from '../content/site'
import { Icon } from './Icon'

type ReleaseManifest = typeof import('../../public/releases/latest.json')

function publicWindows(manifest: ReleaseManifest) {
  if (manifest.status !== 'public' || manifest.version !== site.version) return
  return manifest.platforms.find((entry) =>
    entry.id === 'windows-x64' && entry.availability === 'public' && entry.signatureStatus === 'unsigned' &&
    entry.url === site.windowsDownloadUrl && entry.sha256Url === site.windowsChecksumUrl,
  )
}

export function ReleasePanel() {
  const [manifest, setManifest] = useState<ReleaseManifest>()
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    fetch(`${import.meta.env.BASE_URL}releases/latest.json`, { signal: controller.signal, cache: 'no-cache' })
      .then(async (response) => {
        if (!response.ok) throw new Error()
        const data: ReleaseManifest = await response.json()
        if (!publicWindows(data)) throw new Error()
        setManifest(data)
      })
      .catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [])

  const windows = manifest && publicWindows(manifest)
  return (
    <div className="release-panel">
      <div className="release-panel__icon">
        <img src="/brand/app-icon.png" width="112" height="112" alt="言迹 Talktrace 应用图标" />
      </div>
      <div className="release-panel__copy">
        <span className="eyebrow">{windows?.minimumOs ?? 'Windows 10/11 (x64)'}</span>
        <h2>下载言迹 Talktrace</h2>
        {windows && manifest ? (
          <>
            <p>{manifest.note}</p>
            <div className="release-panel__meta">
              <span>版本 {manifest.version}</span>
              <span>更新于 <time dateTime={manifest.updatedAt}>{manifest.updatedAt}</time></span>
              <span>未签名</span>
            </div>
          </>
        ) : (
          <p role="status">{failed ? '暂时无法核实下载清单，请在 GitHub 发布页确认版本与校验文件。' : '正在读取下载清单…'}</p>
        )}
      </div>
      <div className="release-panel__action">
        {windows?.url && windows.sha256Url ? (
          <>
            <a className="button button--primary" href={windows.url}>
              <Icon name="download" size={18} /> 下载 {windows.label} · ZIP
            </a>
            <a className="text-link" href={windows.sha256Url}>SHA-256 校验文件 (.sha256)</a>
          </>
        ) : failed && (
          <a className="button button--primary" href={site.externalLinks.repository + '/releases'}>前往 GitHub 发布页</a>
        )}
        <a className="text-link" href="/docs#release">如何校验与启动 <Icon name="arrow-right" size={16} /></a>
      </div>
    </div>
  )
}
