import { Icon } from '../components/Icon'
import { changelog } from '../content/changelog'
import { site } from '../content/site'
import { useReveal } from '../hooks/useReveal'

export function ChangelogPage() {
  useReveal()

  return (
    <main className="subpage changelog-page" id="main-content">
      <header className="subpage-hero">
        <div className="container" data-reveal>
          <span className="eyebrow">{site.stage}</span>
          <h1>更新日志</h1>
          <p>首次使用？请先阅读 <a href="/docs#release">Windows 上手指南</a>。</p>
        </div>
      </header>
      <div className="container changelog-list">
        {changelog.map((entry) => (
          <article key={`${entry.date}-${entry.version}`} data-reveal>
            <div className="changelog-list__date">
              <time dateTime={entry.date}>{entry.date}</time>
              <span>{entry.status}</span>
            </div>
            <div className="changelog-list__content">
              <span className="eyebrow">{entry.version}</span>
              <h2>{entry.title}</h2>
              <p>{entry.summary}</p>
              <ul>
                {entry.items.map((item) => (
                  <li key={item}>
                    <Icon name="circle-check" size={17} />
                    <span>{item}</span>
                  </li>
                ))}
              </ul>
            </div>
          </article>
        ))}
      </div>
      <section className="changelog-cta">
        <div className="container" data-reveal>
          <div>
            <span className="eyebrow">{site.stage}</span>
            <h2>下载便携 ZIP，解压即用</h2>
          </div>
          <a className="button button--primary" href={site.windowsDownloadUrl}>
            下载 Windows 版 · 约 74 MB <Icon name="download" size={17} />
          </a>
        </div>
      </section>
    </main>
  )
}
