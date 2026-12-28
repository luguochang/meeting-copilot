import { useEffect } from 'react'
import { Outlet, useLocation } from 'react-router-dom'
import { SiteFooter } from './SiteFooter'
import { SiteHeader } from './SiteHeader'
import { site } from '../content/site'

const pageMetadata: Record<string, { title: string; description: string }> = {
  '/': {
    title: '言迹 Talktrace · 免费本地转写与 AI 会议纪要',
    description: site.description,
  },
  '/docs': {
    title: '产品文档 · 言迹 Talktrace',
    description: '言迹 v1.1.0 使用指南，涵盖 Windows 便携 ZIP 校验、安装语音模型、导入录音、AI 设置、归档和备份。',
  },
  '/changelog': {
    title: '更新日志 · 言迹 Talktrace',
    description: '查看言迹 Talktrace 的产品、体验与官网更新。',
  },
}

function PageMetadata() {
  const { pathname } = useLocation()

  useEffect(() => {
    const metadata = pageMetadata[pathname] || {
      title: '页面未找到 · 言迹 Talktrace',
      description: '言迹 Talktrace 产品网站。',
    }
    const canonicalPath = pageMetadata[pathname] ? pathname : '/'
    const canonicalUrl = new URL(canonicalPath, site.publicUrl).toString()
    document.title = metadata.title
    document.querySelector('meta[name="description"]')?.setAttribute('content', metadata.description)
    document.querySelector('link[rel="canonical"]')?.setAttribute('href', canonicalUrl)
    document.querySelector('meta[property="og:url"]')?.setAttribute('content', canonicalUrl)
    document.querySelector('meta[property="og:title"]')?.setAttribute('content', metadata.title)
    document.querySelector('meta[property="og:description"]')?.setAttribute('content', metadata.description)
    document.querySelector('meta[name="twitter:title"]')?.setAttribute('content', metadata.title)
    document.querySelector('meta[name="twitter:description"]')?.setAttribute('content', metadata.description)
  }, [pathname])

  return null
}

function ScrollManager() {
  const { pathname, hash } = useLocation()

  useEffect(() => {
    if (!hash) {
      window.scrollTo({ top: 0, behavior: 'instant' })
      return
    }
    function scrollToTarget() {
      const target = document.getElementById(hash.slice(1))
      if (!target) return false
      target.scrollIntoView({ block: 'start', behavior: 'instant' })
      return true
    }
    if (scrollToTarget() || !document.querySelector('.route-loading')) return
    // A deep link can arrive before the lazily loaded guide has mounted.
    const observer = new MutationObserver(() => {
      if (scrollToTarget() || !document.querySelector('.route-loading')) observer.disconnect()
    })
    observer.observe(document.getElementById('root')!, { childList: true, subtree: true })
    return () => observer.disconnect()
  }, [pathname, hash])

  return null
}

export function SiteLayout() {
  return (
    <div className="site-shell">
      <ScrollManager />
      <PageMetadata />
      <a className="skip-link" href="#main-content">
        跳到主要内容
      </a>
      <SiteHeader />
      <Outlet />
      <SiteFooter />
    </div>
  )
}
