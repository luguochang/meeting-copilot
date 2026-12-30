import { Link } from 'react-router-dom'
import { Brand } from './Brand'
import { site } from '../content/site'

const { repository, sponsor } = site.externalLinks

export function SiteFooter() {
  return (
    <footer className="site-footer">
      <div className="container">
        <div className="footer-row">
          <Brand inverse />
          <nav aria-label="页脚">
            <Link to="/docs">使用指南</Link>
            <Link to="/changelog">更新日志</Link>
            <a href={repository}>GitHub 仓库</a>
            <a href={sponsor}>AI 赞助商</a>
          </nav>
        </div>
        <div className="site-footer__creator">
          <codexai-creator-bar mode="footer" theme="dark" current="talktrace" />
        </div>
        <div className="footer-small">
          <span>© 2026 言迹 Talktrace</span>
          <a href={site.trialUrl}>{site.trialLabel}</a>
          <a href={repository + '/blob/main/LICENSE'}>源码许可</a>
          <a href={repository + '/blob/main/NOTICE'}>第三方声明</a>
        </div>
      </div>
    </footer>
  )
}
