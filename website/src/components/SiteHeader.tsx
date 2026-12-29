import { useRef } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { Brand } from './Brand'
import { Icon } from './Icon'
import { site } from '../content/site'

function Navigation({ onSelect }: { onSelect?: () => void }) {
  const { pathname } = useLocation()
  return (
    <nav aria-label={onSelect ? '手机导航' : '主导航'}>
      {site.navigation.map(({ href, label }) => (
        <Link key={href} to={href} aria-current={pathname === href ? 'page' : undefined} onClick={onSelect}>
          {label}{onSelect && <Icon name="arrow-right" size={16} />}
        </Link>
      ))}
    </nav>
  )
}

export function SiteHeader() {
  const menu = useRef<HTMLDialogElement>(null)
  const close = () => menu.current?.close()
  return (
    <header className="site-header">
      <div className="container header-row">
        <Brand />
        <Navigation />
        <div className="header-actions">
          <a className="github-link" href={site.externalLinks.repository} target="_blank" rel="noreferrer">
            GitHub <Icon name="external-link" size={14} />
          </a>
          <Link className="button compact-download" to="/#download">免费下载</Link>
          <button className="icon-button mobile-menu-trigger" aria-label="打开导航" aria-haspopup="dialog"
            onClick={() => menu.current?.showModal()}>
            <Icon name="menu" size={22} />
          </button>
        </div>
      </div>
      <dialog ref={menu} className="mobile-menu" aria-label="移动端导航"
        onClick={(e) => { if (e.target === menu.current) close() }}>
        <div>
          <div className="menu-heading">
            <Brand compact onClick={close} />
            <button className="icon-button" aria-label="关闭导航" onClick={close}><Icon name="x" size={22} /></button>
          </div>
          <Navigation onSelect={close} />
          <a className="github-link" href={site.externalLinks.repository} onClick={close}>
            GitHub <Icon name="external-link" size={15} />
          </a>
          <Link to="/#download" className="button button--primary" onClick={close}>选择安装方式</Link>
        </div>
      </dialog>
    </header>
  )
}
