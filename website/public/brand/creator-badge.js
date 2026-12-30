/**
 * Unified personal brand & contact Web Component for *.codexai.club
 * Author: 陆国昌 (公众号「不止于模型」)
 * Usage:
 *   <script src="/brand/creator-badge.js" defer></script>
 *   <codexai-creator-bar mode="footer" theme="auto" current="mbti"></codexai-creator-bar>
 *   <codexai-creator-bar mode="pill" theme="dark" current="image"></codexai-creator-bar>
 *   <codexai-creator-bar mode="card" theme="light" current="home"></codexai-creator-bar>
 */
(() => {
  if (typeof window === 'undefined' || customElements.get('codexai-creator-bar')) return

  const BRAND = {
    author: '陆国昌',
    brand: '不止于模型',
    subtitle: '后端与 Agent 工程 · 公众号「不止于模型」作者',
    email: 'luguochang9@gmail.com',
    homeUrl: 'https://home.codexai.club',
    githubUrl: 'https://github.com/luguochang',
    csdnUrl: 'https://blog.csdn.net/luguochang?type=blog',
    shopUrl: 'https://wzyp.cn/shop/codexai'
  }

  const detectAssetBase = () => {
    try {
      const script = document.currentScript ||
        Array.from(document.scripts).reverse().find(s => s.src && s.src.includes('creator-badge.js'))
      if (script && script.src) {
        return new URL('./', script.src).href.replace(/\/$/, '')
      }
    } catch {}
    return '/brand'
  }

  const DEFAULT_ASSET_BASE = detectAssetBase()

  const ICONS = {
    wechat: `<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M9.1 4.2C5.18 4.2 2 6.86 2 10.14c0 1.87 1.03 3.53 2.64 4.62l-.68 2.08 2.4-1.2c.86.25 1.78.38 2.74.38.3 0 .6-.02.89-.05a5.28 5.28 0 0 1-.27-1.67c0-3.04 2.86-5.5 6.38-5.5.22 0 .44.01.66.03C16.16 6.17 12.96 4.2 9.1 4.2Zm-2.37 4.7a.92.92 0 1 1 0-1.84.92.92 0 0 1 0 1.84Zm4.74 0a.92.92 0 1 1 0-1.84.92.92 0 0 1 0 1.84Z"/><path d="M16.1 9.8c-3.26 0-5.9 2.2-5.9 4.92 0 2.71 2.64 4.91 5.9 4.91.77 0 1.5-.12 2.18-.34l1.94.97-.55-1.68A4.74 4.74 0 0 0 22 14.72c0-2.72-2.64-4.92-5.9-4.92Zm-1.95 3.92a.78.78 0 1 1 0-1.56.78.78 0 0 1 0 1.56Zm3.9 0a.78.78 0 1 1 0-1.56.78.78 0 0 1 0 1.56Z"/></svg>`,
    mail: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2.5"/><path d="m4 7 8 6 8-6"/></svg>`,
    github: `<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 1.5C6.2 1.5 1.5 6.2 1.5 12c0 4.64 3.01 8.58 7.18 9.97.53.1.72-.23.72-.51 0-.25-.01-1.08-.01-1.96-2.92.63-3.54-1.24-3.54-1.24-.48-1.21-1.17-1.54-1.17-1.54-.95-.65.07-.64.07-.64 1.06.07 1.61 1.09 1.61 1.09.94 1.6 2.46 1.14 3.06.87.1-.68.37-1.14.67-1.4-2.33-.26-4.78-1.17-4.78-5.19 0-1.15.41-2.08 1.08-2.82-.11-.27-.47-1.33.1-2.78 0 0 .88-.28 2.89 1.08a10.1 10.1 0 0 1 2.63-.35c.89 0 1.79.12 2.63.35 2.01-1.36 2.89-1.08 2.89-1.08.57 1.45.21 2.51.1 2.78.67.74 1.08 1.67 1.08 2.82 0 4.03-2.46 4.92-4.8 5.18.38.33.72.97.72 1.96 0 1.41-.01 2.55-.01 2.9 0 .28.19.61.73.51A10.5 10.5 0 0 0 22.5 12c0-5.8-4.7-10.5-10.5-10.5Z"/></svg>`,
    csdn: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><rect x="2" y="2" width="20" height="20" rx="5.5" stroke="currentColor" stroke-width="1.85"/><path d="M15.4 9.15A4.65 4.65 0 0 0 12.1 7.8c-2.55 0-4.45 1.82-4.45 4.2s1.9 4.2 4.45 4.2c1.3 0 2.47-.48 3.3-1.35" stroke="currentColor" stroke-width="2.15" stroke-linecap="round"/></svg>`,
    home: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 10.5 12 3l9 7.5"/><path d="M5.5 9.5V20h13V9.5"/><path d="M9.5 20v-5.5h5V20"/></svg>`,
    ext: `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7.5 5.5h7v7m0-7L6 14"/></svg>`,
    copy: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`,
    close: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>`
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text)
        return true
      }
    } catch {}
    try {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      const ok = document.execCommand('copy')
      ta.remove()
      return ok
    } catch {
      return false
    }
  }

  class CodexaiCreatorBar extends HTMLElement {
    static get observedAttributes() {
      return ['mode', 'theme', 'current', 'asset-base']
    }

    constructor() {
      super()
      this.attachShadow({ mode: 'open' })
      this._modalOpen = false
      this._toastTimer = null
      this._onKeyDown = e => {
        if (e.key === 'Escape' && this._modalOpen) {
          this._closeModal()
        }
      }
    }

    connectedCallback() {
      this._render()
      window.addEventListener('keydown', this._onKeyDown)
    }

    disconnectedCallback() {
      window.removeEventListener('keydown', this._onKeyDown)
      if (this._toastTimer) clearTimeout(this._toastTimer)
    }

    attributeChangedCallback() {
      if (this.isConnected) this._render()
    }

    _resolveTheme() {
      const attr = (this.getAttribute('theme') || 'auto').toLowerCase()
      if (attr === 'dark' || attr === 'light') return attr
      const html = document.documentElement
      if (html.classList.contains('dark') || html.dataset.theme === 'dark') return 'dark'
      if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) return 'dark'
      return 'light'
    }

    _showToast(message, showMailto = false) {
      const toast = this.shadowRoot.querySelector('.cx-toast')
      if (!toast) return
      toast.innerHTML = showMailto
        ? `<span>${message}</span><a class="cx-toast-link" href="mailto:${BRAND.email}">发邮件 ↗</a>`
        : `<span>${message}</span>`
      toast.classList.add('open')
      if (this._toastTimer) clearTimeout(this._toastTimer)
      this._toastTimer = setTimeout(() => toast.classList.remove('open'), 3200)
    }

    _openModal() {
      this._modalOpen = true
      const overlay = this.shadowRoot.querySelector('.cx-overlay')
      if (overlay) overlay.classList.add('open')
    }

    _closeModal() {
      this._modalOpen = false
      const overlay = this.shadowRoot.querySelector('.cx-overlay')
      if (overlay) overlay.classList.remove('open')
    }

    _render() {
      const mode = (this.getAttribute('mode') || 'footer').toLowerCase()
      const theme = this._resolveTheme()
      const current = (this.getAttribute('current') || '').toLowerCase()
      const assetBase = (this.getAttribute('asset-base') || DEFAULT_ASSET_BASE).replace(/\/$/, '')
      const avatarUrl = `${assetBase}/avatar.webp`
      const qrUrl = `${assetBase}/wechat-qr.webp`
      const showHome = current !== 'home'

      const dark = theme === 'dark'
      const vars = dark
        ? `
          --bg: rgba(24, 24, 27, 0.92);
          --bg-card: #1c1c20;
          --bg-btn: rgba(255, 255, 255, 0.08);
          --bg-btn-hover: rgba(255, 255, 255, 0.16);
          --border: rgba(255, 255, 255, 0.11);
          --ink: #f4f4f5;
          --muted: #a1a1aa;
          --shadow: 0 20px 50px rgba(0, 0, 0, 0.55);
          --qr-frame: #ffffff;
        `
        : `
          --bg: rgba(255, 255, 255, 0.92);
          --bg-card: #ffffff;
          --bg-btn: #f4f4f5;
          --bg-btn-hover: #e4e4e7;
          --border: #e4e4e7;
          --ink: #18181b;
          --muted: #52525b;
          --shadow: 0 20px 50px rgba(15, 23, 42, 0.16);
          --qr-frame: #ffffff;
        `

      let bodyHtml = ''

      if (mode === 'pill') {
        bodyHtml = `
          <button type="button" class="cx-pill" data-action="open-modal" aria-label="联系作者 陆国昌（不止于模型）">
            <img class="cx-avatar" src="${avatarUrl}" alt="${BRAND.author}" width="24" height="24" />
            <span class="cx-pill-text"><strong>${BRAND.author}</strong><span class="cx-dot">·</span><span>${BRAND.brand}</span></span>
            <span class="cx-pill-wx" aria-hidden="true">${ICONS.wechat}</span>
          </button>
        `
      } else if (mode === 'card') {
        bodyHtml = `
          <div class="cx-card">
            <div class="cx-card-info">
              <div class="cx-card-head">
                <img class="cx-avatar-lg" src="${avatarUrl}" alt="${BRAND.author}" width="52" height="52" />
                <div>
                  <div class="cx-card-name">${BRAND.author} <span class="cx-tag">${BRAND.brand}</span></div>
                  <div class="cx-card-sub">${BRAND.subtitle}</div>
                </div>
              </div>
              <p class="cx-card-desc">欢迎交流企业级 Agent 落地、后端架构、AI 工具开发或产品合作。点击下方邮箱可直接复制，右侧微信扫码关注公众号「${BRAND.brand}」。</p>
              <div class="cx-card-actions">
                <button type="button" class="cx-chip-btn" data-action="copy-email" title="点击复制邮箱">
                  <span class="cx-ic">${ICONS.mail}</span>
                  <span>${BRAND.email}</span>
                  <span class="cx-ic-sm">${ICONS.copy}</span>
                </button>
                <a class="cx-chip-btn" href="${BRAND.githubUrl}" target="_blank" rel="noopener noreferrer">
                  <span class="cx-ic">${ICONS.github}</span><span>GitHub</span>
                </a>
                <a class="cx-chip-btn" href="${BRAND.csdnUrl}" target="_blank" rel="noopener noreferrer">
                  <span class="cx-ic">${ICONS.csdn}</span><span>CSDN</span>
                </a>
                ${showHome ? `<a class="cx-chip-btn" href="${BRAND.homeUrl}" target="_blank" rel="noopener noreferrer"><span class="cx-ic">${ICONS.home}</span><span>个人主页</span></a>` : ''}
              </div>
            </div>
            <div class="cx-card-qr">
              <div class="cx-qr-box"><img src="${qrUrl}" alt="微信公众号 不止于模型 二维码" width="148" height="148" /></div>
              <div class="cx-qr-cap">微信扫码关注「${BRAND.brand}」</div>
            </div>
          </div>
        `
      } else {
        bodyHtml = `
          <div class="cx-footer">
            <a class="cx-brand" href="${BRAND.homeUrl}" target="_blank" rel="noopener noreferrer" title="访问个人主页">
              <img class="cx-avatar" src="${avatarUrl}" alt="${BRAND.author}" width="24" height="24" />
              <span class="cx-brand-copy">
                <span class="cx-brand-main">由 <strong>${BRAND.author}</strong> · ${BRAND.brand} 构建</span>
                <span class="cx-ext">${ICONS.ext}</span>
              </span>
            </a>
            <div class="cx-icons" role="group" aria-label="作者联系方式">
              <button type="button" class="cx-icon-btn cx-wx" data-action="open-modal" title="公众号：${BRAND.brand}（点击扫码）" aria-label="公众号二维码">${ICONS.wechat}</button>
              <button type="button" class="cx-icon-btn" data-action="copy-email" title="复制邮箱：${BRAND.email}" aria-label="复制邮箱">${ICONS.mail}</button>
              <a class="cx-icon-btn" href="${BRAND.githubUrl}" target="_blank" rel="noopener noreferrer" title="GitHub" aria-label="GitHub">${ICONS.github}</a>
              <a class="cx-icon-btn" href="${BRAND.csdnUrl}" target="_blank" rel="noopener noreferrer" title="CSDN 博客" aria-label="CSDN 博客">${ICONS.csdn}</a>
              ${showHome ? `<a class="cx-icon-btn" href="${BRAND.homeUrl}" target="_blank" rel="noopener noreferrer" title="个人主页 home.codexai.club" aria-label="个人主页">${ICONS.home}</a>` : ''}
            </div>
          </div>
        `
      }

      const modalHtml = `
        <div class="cx-overlay" data-action="backdrop" role="dialog" aria-modal="true" aria-label="联系 ${BRAND.author} · ${BRAND.brand}">
          <div class="cx-modal">
            <button type="button" class="cx-close" data-action="close-modal" aria-label="关闭">${ICONS.close}</button>
            <div class="cx-modal-head">
              <img class="cx-avatar-lg" src="${avatarUrl}" alt="${BRAND.author}" width="46" height="46" />
              <div>
                <div class="cx-modal-name">${BRAND.author} <span class="cx-tag">${BRAND.brand}</span></div>
                <div class="cx-modal-sub">${BRAND.subtitle}</div>
              </div>
            </div>
            <div class="cx-modal-qr">
              <div class="cx-qr-box"><img src="${qrUrl}" alt="公众号 不止于模型 二维码" width="188" height="188" /></div>
              <div class="cx-qr-hint">微信扫一扫，关注公众号「<strong>${BRAND.brand}</strong>」</div>
              <button type="button" class="cx-copy-name" data-action="copy-wechat">
                <span class="cx-ic-sm">${ICONS.copy}</span><span>复制公众号名称</span>
              </button>
            </div>
            <div class="cx-modal-links">
              <button type="button" class="cx-chip-btn cx-grow" data-action="copy-email">
                <span class="cx-ic">${ICONS.mail}</span><span>${BRAND.email}</span><span class="cx-ic-sm">${ICONS.copy}</span>
              </button>
              <a class="cx-icon-btn" href="${BRAND.githubUrl}" target="_blank" rel="noopener noreferrer" title="GitHub" aria-label="GitHub">${ICONS.github}</a>
              <a class="cx-icon-btn" href="${BRAND.csdnUrl}" target="_blank" rel="noopener noreferrer" title="CSDN" aria-label="CSDN">${ICONS.csdn}</a>
              ${showHome ? `<a class="cx-icon-btn" href="${BRAND.homeUrl}" target="_blank" rel="noopener noreferrer" title="个人主页" aria-label="个人主页">${ICONS.home}</a>` : ''}
            </div>
          </div>
        </div>
        <div class="cx-toast" role="status" aria-live="polite"></div>
      `

      // The site CSP allows same-origin scripts and forbids inline style tags.
      const sheet = new CSSStyleSheet()
      sheet.replaceSync(`
          :host {
            display: block;
            font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif;
            ${vars}
          }
          :host([mode="pill"]) { display: inline-block; }
          * { box-sizing: border-box; }
          a { color: inherit; text-decoration: none; }
          button { font: inherit; color: inherit; background: none; border: none; cursor: pointer; }

          .cx-footer {
            display: flex; align-items: center; justify-content: space-between; gap: 12px 18px; flex-wrap: wrap;
            padding: 12px 16px; border-top: 1px solid var(--border); color: var(--muted); font-size: 13px;
          }
          .cx-brand {
            display: inline-flex; align-items: center; gap: 9px; color: var(--muted); transition: color .18s ease;
          }
          .cx-brand:hover { color: var(--ink); }
          .cx-brand strong { color: var(--ink); font-weight: 650; }
          .cx-brand-copy { display: inline-flex; align-items: center; gap: 4px; }
          .cx-ext { width: 14px; height: 14px; display: inline-flex; opacity: .65; }
          .cx-avatar { width: 24px; height: 24px; border-radius: 50%; object-fit: cover; border: 1px solid var(--border); flex: none; }
          .cx-avatar-lg { width: 48px; height: 48px; border-radius: 50%; object-fit: cover; border: 1px solid var(--border); flex: none; }

          .cx-icons { display: inline-flex; align-items: center; gap: 6px; }
          .cx-icon-btn {
            width: 32px; height: 32px; border-radius: 999px; background: var(--bg-btn); color: var(--muted);
            display: inline-flex; align-items: center; justify-content: center;
            transition: background-color .18s ease, color .18s ease, transform .18s ease;
          }
          .cx-icon-btn svg { width: 16px; height: 16px; }
          .cx-icon-btn:hover { background: var(--bg-btn-hover); color: var(--ink); transform: translateY(-1px); }
          .cx-icon-btn.cx-wx:hover { color: #07c160; }

          .cx-pill {
            display: inline-flex; align-items: center; gap: 8px; padding: 5px 11px 5px 6px;
            border-radius: 999px; background: var(--bg); border: 1px solid var(--border);
            color: var(--ink); font-size: 12.5px; backdrop-filter: blur(10px);
            box-shadow: 0 4px 16px rgba(0, 0, 0, .08); transition: transform .18s ease, border-color .18s ease;
          }
          .cx-pill:hover { transform: translateY(-1px); }
          .cx-pill-text { display: inline-flex; align-items: center; gap: 4px; white-space: nowrap; }
          .cx-pill-text strong { font-weight: 650; }
          .cx-dot { opacity: .45; }
          .cx-pill-wx { width: 15px; height: 15px; display: inline-flex; color: #07c160; }

          .cx-card {
            display: flex; align-items: center; justify-content: space-between; gap: 24px; flex-wrap: wrap;
            padding: 22px 24px; border-radius: 16px; background: var(--bg-card); border: 1px solid var(--border); color: var(--ink);
          }
          .cx-card-info { flex: 1 1 320px; min-width: 0; }
          .cx-card-head { display: flex; align-items: center; gap: 12px; }
          .cx-card-name { font-size: 17px; font-weight: 700; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
          .cx-tag {
            font-size: 11.5px; font-weight: 600; padding: 2px 8px; border-radius: 999px;
            background: rgba(7, 193, 96, .12); color: #07c160;
          }
          .cx-card-sub { margin-top: 3px; font-size: 12.5px; color: var(--muted); }
          .cx-card-desc { margin: 12px 0 14px; font-size: 13.5px; line-height: 1.65; color: var(--muted); }
          .cx-card-actions { display: flex; flex-wrap: wrap; gap: 8px; }
          .cx-card-qr { display: flex; flex-direction: column; align-items: center; gap: 8px; flex: none; margin: 0 auto; }
          .cx-qr-box {
            padding: 8px; border-radius: 12px; background: var(--qr-frame);
            border: 1px solid #e4e4e7; display: inline-flex;
          }
          .cx-qr-box img { display: block; border-radius: 6px; image-rendering: pixelated; }
          .cx-qr-cap { font-size: 12px; color: var(--muted); }

          .cx-chip-btn {
            display: inline-flex; align-items: center; gap: 6px; height: 32px; padding: 0 11px;
            border-radius: 999px; background: var(--bg-btn); color: var(--ink); font-size: 12.5px; font-weight: 500;
            transition: background-color .18s ease;
          }
          .cx-chip-btn:hover { background: var(--bg-btn-hover); }
          .cx-ic { width: 15px; height: 15px; display: inline-flex; flex: none; }
          .cx-ic-sm { width: 13px; height: 13px; display: inline-flex; opacity: .65; flex: none; }
          .cx-grow { flex: 1 1 auto; justify-content: center; }

          .cx-overlay {
            position: fixed; inset: 0; z-index: 2147483000; display: flex; align-items: center; justify-content: center;
            padding: 16px; background: rgba(0, 0, 0, .52); backdrop-filter: blur(4px);
            opacity: 0; visibility: hidden; transition: opacity .18s ease, visibility .18s ease;
          }
          .cx-overlay.open { opacity: 1; visibility: visible; }
          .cx-modal {
            position: relative; width: 100%; max-width: 360px; padding: 22px; border-radius: 18px;
            background: var(--bg-card); border: 1px solid var(--border); color: var(--ink); box-shadow: var(--shadow);
            transform: translateY(8px) scale(.98); transition: transform .18s ease;
          }
          .cx-overlay.open .cx-modal { transform: translateY(0) scale(1); }
          .cx-close {
            position: absolute; top: 14px; right: 14px; width: 30px; height: 30px; border-radius: 999px;
            display: inline-flex; align-items: center; justify-content: center; color: var(--muted);
          }
          .cx-close svg { width: 16px; height: 16px; }
          .cx-close:hover { background: var(--bg-btn); color: var(--ink); }
          .cx-modal-head { display: flex; align-items: center; gap: 11px; padding-right: 26px; }
          .cx-modal-name { font-size: 16px; font-weight: 700; display: flex; align-items: center; gap: 7px; }
          .cx-modal-sub { font-size: 12px; color: var(--muted); margin-top: 2px; }
          .cx-modal-qr {
            margin: 18px 0 16px; padding: 16px 12px; border-radius: 14px; background: var(--bg-btn);
            display: flex; flex-direction: column; align-items: center; gap: 10px;
          }
          .cx-qr-hint { font-size: 12.5px; color: var(--muted); }
          .cx-qr-hint strong { color: var(--ink); }
          .cx-copy-name {
            display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: var(--muted);
            padding: 4px 10px; border-radius: 999px; background: var(--bg-card); border: 1px solid var(--border);
          }
          .cx-copy-name:hover { color: var(--ink); }
          .cx-modal-links { display: flex; align-items: center; gap: 7px; }

          .cx-toast {
            position: fixed; left: 50%; bottom: 26px; z-index: 2147483001;
            transform: translate(-50%, 10px); opacity: 0; visibility: hidden;
            display: inline-flex; align-items: center; gap: 10px; padding: 9px 15px; border-radius: 999px;
            background: #18181b; color: #ffffff; font-size: 13px; box-shadow: 0 10px 30px rgba(0, 0, 0, .28);
            transition: opacity .18s ease, transform .18s ease, visibility .18s ease;
          }
          .cx-toast.open { opacity: 1; visibility: visible; transform: translate(-50%, 0); }
          .cx-toast-link { color: #86efac; font-weight: 600; white-space: nowrap; }
          .cx-toast-link:hover { text-decoration: underline; }
      `)
      this.shadowRoot.adoptedStyleSheets = [sheet]
      this.shadowRoot.innerHTML = `
        ${bodyHtml}
        ${modalHtml}
      `

      this.shadowRoot.querySelectorAll('[data-action]').forEach(el => {
        el.addEventListener('click', async e => {
          const action = el.getAttribute('data-action')
          if (action === 'open-modal') {
            this._openModal()
          } else if (action === 'close-modal') {
            this._closeModal()
          } else if (action === 'backdrop' && e.target === el) {
            this._closeModal()
          } else if (action === 'copy-email') {
            const ok = await copyText(BRAND.email)
            this._showToast(ok ? `已复制邮箱 ${BRAND.email}` : BRAND.email, true)
          } else if (action === 'copy-wechat') {
            const ok = await copyText(BRAND.brand)
            this._showToast(ok ? `已复制公众号名称「${BRAND.brand}」` : BRAND.brand, false)
          }
        })
      })
    }
  }

  customElements.define('codexai-creator-bar', CodexaiCreatorBar)
})()
