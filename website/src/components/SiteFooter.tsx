import { ArrowUpRight } from 'lucide-react'
import { Link } from 'react-router-dom'
import { Brand } from './Brand'
import { site } from '../content/site'

const { repository, blog } = site.externalLinks

export function SiteFooter() {
  return (
    <footer className="site-footer">
      <div className="container">
        <div className="footer-row">
          <Brand inverse />
          <nav aria-label="页脚">
            <Link to="/docs">使用指南</Link>
            <Link to="/changelog">更新日志</Link>
            <a href={repository}>GitHub</a>
            <a href={blog}>CSDN 博客</a>
            <a href={site.trialUrl}>{site.trialLabel}</a>
          </nav>
        </div>
        <div className="site-footer__creator" style={{ marginTop: 32 }}>
          <codexai-creator-bar mode="footer" theme="dark" current="talktrace" />
        </div>
        <div className="footer-small">
          <div className="footer-legal">
            <span>© 2026 言迹 Talktrace v{site.version} · 陆国昌 · 不止于模型</span>
            <a href={repository + '/blob/main/LICENSE'}>源码许可</a>
            <a href={repository + '/blob/main/NOTICE'}>第三方声明</a>
          </div>
          <nav className="footer-friends" aria-label="友情链接">
            <span>友情链接</span>
            {site.friendLinks.map(({ href, label }) => (
              <a key={href} href={href} target="_blank" rel="noopener noreferrer">
                {label}<ArrowUpRight size={14} aria-hidden="true" />
              </a>
            ))}
          </nav>
        </div>
      </div>
    </footer>
  )
}
