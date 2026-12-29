import { useEffect, useState } from 'react'
import { site } from '../content/site'

type ReleaseManifest = typeof import('../../public/releases/latest.json')

async function verifyRelease() {
  const response = await fetch('/releases/latest.json', { cache: 'no-cache' })
  if (!response.ok) return false
  const manifest: ReleaseManifest = await response.json()
  return manifest.status === 'public' && manifest.version === site.version &&
    manifest.platforms.some((p) => p.id === 'windows-x64' && p.availability === 'public' &&
      p.signatureStatus === 'unsigned' && p.url === site.windowsDownloadUrl && p.sha256Url === site.windowsChecksumUrl &&
      Number.isSafeInteger(p.sizeBytes) && (p.sizeBytes ?? 0) > 0 && /^[a-f0-9]{64}$/.test(p.sha256 ?? ''))
}

let request: Promise<boolean> | undefined
export function ReleasePanel() {
  const [ready, setReady] = useState<boolean>()
  useEffect(() => {
    request ??= verifyRelease().catch(() => false)
    void request.then(setReady)
  }, [])

  return (
    <>
      <a className="button button--primary install-download" href={ready === false ? site.externalLinks.repository + '/releases' : site.windowsDownloadUrl}>
        <svg aria-hidden="true" viewBox="0 0 20 20" width="18" height="18" fill="currentColor">
          <path d="M1 1h8.3v8.3H1zM10.7 1H19v8.3h-8.3zM1 10.7h8.3V19H1zM10.7 10.7H19V19h-8.3z" />
        </svg>
        {ready === false ? '前往 GitHub 发布页' : '免费下载 Windows 版'}
      </a>
      <p className="install-hint">{ready === false ? '暂时无法核对版本，请在发布页选择便携包。' : `v${site.version} · Windows 10/11 x64 · 约 74 MiB`}</p>
    </>
  )
}
