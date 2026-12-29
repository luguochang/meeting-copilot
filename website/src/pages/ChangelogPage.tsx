import { Link } from 'react-router-dom'
import { changelog } from '../content/changelog'
import { site } from '../content/site'
import { useReveal } from '../hooks/useReveal'
import './DocsPage.css'

export function ChangelogPage() {
  useReveal()

  return (
    <main className="container docs-page" id="main-content">
      <header className="docs-intro">
        <h1 className="enter">更新日志</h1>
        <p className="enter enter-1">第一次用言迹？先看看<Link to="/docs#release">安装与使用指南</Link>。</p>
      </header>

      {changelog.map((entry, index) => (
        <article key={entry.date + entry.title} className="docs-columns change-entry" data-reveal={index ? '' : undefined}>
          <div className={index ? 'change-date' : 'change-date enter enter-2'}>
            <time dateTime={entry.date}>{entry.date}</time>
            <span>{entry.version && `v${entry.version} · `}{entry.status}</span>
          </div>
          <div className={index ? 'docs-copy' : 'docs-copy enter enter-3'}>
            <h2>{entry.title}</h2>
            <p>{entry.summary}</p>
            <ul>
              {entry.items.map((item) => <li key={item}>{item}</li>)}
            </ul>
            {!index && <a className="button button--primary" href={site.windowsDownloadUrl}>下载 Windows 版 v{site.version}</a>}
          </div>
        </article>
      ))}
    </main>
  )
}
