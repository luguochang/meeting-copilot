import { useEffect } from 'react'
import { Outlet, useLocation } from 'react-router-dom'
import { SiteFooter } from './SiteFooter'
import { SiteHeader } from './SiteHeader'
import { getMetadata } from '../content/metadata'

function PageMetadata() {
  const { pathname } = useLocation()

  useEffect(() => {
    const { title, canonical, meta, jsonLd } = getMetadata(pathname)
    document.title = title
    const link = document.head.querySelector('link[rel="canonical"]') ?? document.createElement('link')
    link.setAttribute('rel', 'canonical')
    link.setAttribute('href', canonical)
    if (!link.isConnected) document.head.append(link)
    for (const { attribute, key, content } of meta) {
      const tag = document.head.querySelector(`meta[${attribute}="${key}"]`) ?? document.createElement('meta')
      tag.setAttribute(attribute, key)
      tag.setAttribute('content', content)
      if (!tag.isConnected) document.head.append(tag)
    }
    const schema = document.head.querySelector('script[type="application/ld+json"]') ?? document.createElement('script')
    schema.setAttribute('type', 'application/ld+json')
    schema.textContent = jsonLd
    if (!schema.isConnected) document.head.append(schema)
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
    document.getElementById(hash.slice(1))?.scrollIntoView({ block: 'start' })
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
