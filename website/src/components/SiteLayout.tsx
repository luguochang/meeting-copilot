import { useEffect } from 'react'
import { Outlet, useLocation } from 'react-router-dom'
import { SiteFooter } from './SiteFooter'
import { SiteHeader } from './SiteHeader'
import { site } from '../content/site'

const pageMetadata: Record<string, { title: string; description: string }> = {
  '/': {
    title: `言迹 Talktrace v${site.version} · 免费本地 AI 会议助手`,
    description: site.description,
  },
  '/docs': {
    title: `使用指南 · 言迹 Talktrace v${site.version}`,
    description: `言迹 v${site.version} 使用指南。了解如何安装语音模型、共享电脑声音、分别回放两路录音，以及使用实时副驾、笔记和项目资料库。`,
  },
  '/changelog': {
    title: `更新日志 · 言迹 Talktrace v${site.version}`,
    description: `查看言迹 Talktrace v${site.version} 的分轨录音、实时转写和回放更新，以及历次版本变化。`,
  },
}

function PageMetadata() {
  const { pathname } = useLocation()

  useEffect(() => {
    const path = pathname.replace(/\/+$/, '') || '/'
    const metadata = pageMetadata[path] || {
      title: `页面未找到 · 言迹 Talktrace v${site.version}`,
      description: site.description,
    }
    const canonicalPath = pageMetadata[path] ? path : '/'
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
  const { pathname, hash, key } = useLocation()

  useEffect(() => {
    if (!hash) {
      window.scrollTo({ top: 0, behavior: 'instant' })
      return
    }
    function scrollToTarget() {
      const target = document.getElementById(hash.slice(1))
      if (!target) return false
      target.scrollIntoView({ block: 'start' })
      return true
    }
    if (scrollToTarget() || !document.querySelector('.route-loading')) return
    // A deep link can arrive before the lazily loaded guide has mounted.
    const observer = new MutationObserver(() => {
      if (scrollToTarget() || !document.querySelector('.route-loading')) observer.disconnect()
    })
    observer.observe(document.getElementById('root')!, { childList: true, subtree: true })
    return () => observer.disconnect()
  }, [pathname, hash, key])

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
