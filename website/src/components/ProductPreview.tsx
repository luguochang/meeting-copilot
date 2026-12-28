import { useEffect, useRef, useState } from 'react'
import { Expand, ZoomIn, ZoomOut } from 'lucide-react'
import { Icon } from './Icon'
import { PreviewTabs } from './PreviewTabs'
import '../styles/product-preview.css'

const views = [
  {
    id: 'home', label: '工作台', icon: 'home',
    image: '/product/talktrace-v1.1-home.webp',
    alt: '会议记录首页，按新版本发布项目筛选出两场会议',
    caption: '按项目筛选历史会议，查看每场会议的转写和复盘状态。',
  },
  {
    id: 'live', label: '会中转写', icon: 'audio-lines',
    image: '/product/talktrace-v1.1-live.webp',
    alt: '会中左侧按时间显示会议文字，右侧询问 AI 并展开灰度发布验收清单的原文引用',
    caption: '左侧实时转写，右侧「询问 AI」。点开资料原文或摘要，核对答案的来源。',
  },
  {
    id: 'review', label: '会后复盘', icon: 'list-checks',
    image: '/product/talktrace-v1.1-review.webp',
    alt: '复盘页显示发布决定、负责人和复核时间，顶部可以归档到项目和导出',
    caption: '核对纪要与分工，保存人工终稿，再从复盘页顶部归档到项目。',
  },
  {
    id: 'library', label: '资料库', icon: 'file-search',
    image: '/product/talktrace-v1.1-library.webp',
    alt: '资料库同时显示项目、验收清单、摘要、关键词和当前确认版本',
    caption: '从资料摘要定位原文，打开关联会议，回顾当时的决策与待办。',
  },
  {
    id: 'capabilities', label: '离线能力', icon: 'download',
    image: '/product/talktrace-v1.1-capabilities.webp',
    alt: '本地语音模型已就绪，实时转写和导入录音共用轻量语音模型',
    caption: '下载或导入约 128 MB 的语音模型，即可开始转写，无需重启。',
  },
] as const

const tabs = views.map(({ id, label, icon }) => ({ id, label, icon: <Icon name={icon} size={17} /> }))

type ArtworkProps = { mode: typeof views[number]['id']; compact?: boolean }

export function ProductArtwork({ mode, compact }: ArtworkProps) {
  const view = views.find((item) => item.id === mode)!
  return (
    <img className="product-artwork" src={view.image} alt={view.alt} width={1600} height={900}
      loading={compact ? 'eager' : 'lazy'} decoding="async" fetchPriority={compact ? 'high' : 'auto'} />
  )
}

export function ProductPreview() {
  const [index, setIndex] = useState(0)
  const [zoom, setZoom] = useState(false)
  const dialog = useRef<HTMLDialogElement>(null)
  const current = views[index]
  const section = useRef<HTMLElement>(null)
  const [near, setNear] = useState(() => !('IntersectionObserver' in window))
  useEffect(() => {
    if (near || !section.current) return
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) setNear(true)
    }, { rootMargin: '300px' })
    observer.observe(section.current)
    return () => observer.disconnect()
  }, [near])

  return (
    <section ref={section} data-reveal className="product-preview section" id="product-preview" aria-labelledby="preview-title">
      <div className="container" id="product">
        <div className="section-heading section-heading--center">
          <h2 id="preview-title">从会议现场，到项目资料库</h2>
          <p>点击图片放大查看。会议内容和 AI 回答均为示例。</p>
        </div>
        <PreviewTabs name="preview" label="产品视图" className="segmented preview-switcher"
          items={tabs} active={index} onSelect={setIndex} />
        <div className="preview-frame" id="preview-panel" role="tabpanel" aria-labelledby={`preview-tab-${current.id}`}>
          <button type="button" className="preview-open" aria-label={`放大查看${current.label}`} aria-haspopup="dialog"
            onClick={() => {
              setZoom(window.matchMedia('(max-width: 720px)').matches)
              dialog.current?.showModal()
            }}>
            <span className="preview-frame__bar" aria-hidden="true">
              <span /><span /><span />
              <strong>言迹 · {current.label}</strong>
              <Expand size={16} />
            </span>
            {near && <ProductArtwork key={current.id} mode={current.id} />}
          </button>
        </div>
        <p className="preview-caption" aria-live="polite">{current.caption}</p>
        <dialog ref={dialog} className="preview-dialog" aria-label={current.label + '高清截图'}
          onClick={(event) => { if (event.target === event.currentTarget) dialog.current?.close() }}
          onClose={() => setZoom(false)}>
          <div className="preview-toolbar">
            <strong>{current.label}</strong>
            <button type="button" onClick={() => setZoom(!zoom)}>
              {zoom ? <ZoomOut size={17} /> : <ZoomIn size={17} />}{zoom ? '适应窗口' : '原始尺寸'}
            </button>
            <button type="button" onClick={() => dialog.current?.close()} aria-label="关闭预览">
              <Icon name="x" size={20} />
            </button>
          </div>
          <div key={current.id} className={zoom ? 'preview-image is-zoomed' : 'preview-image'} tabIndex={0}>
            {near && <ProductArtwork mode={current.id} />}
          </div>
        </dialog>
      </div>
    </section>
  )
}
