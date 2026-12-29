import { useEffect, useRef, useState } from 'react'
import { Expand, ZoomIn, ZoomOut } from 'lucide-react'
import { Icon } from './Icon'
import { PreviewTabs } from './PreviewTabs'
import '../styles/product-preview.css'

const views = [
  {
    id: 'home', label: '工作台', icon: 'home',
    image: '/product/talktrace-v1.2-home.webp',
    alt: '会议记录首页，可开始新会议、导入录音和打开历史记录',
    caption: '从首页发起会议或导入录音，按项目找回历史记录。',
  },
  {
    id: 'live', label: '实时副驾', icon: 'audio-lines',
    image: '/product/talktrace-v1.2.1-live.webp',
    alt: '麦克风与电脑声音分别转写，左侧显示会议文字，右侧是实时副驾',
    caption: '看「麦克风」和「电脑声音」标签区分发言来源，遇到难题随时问副驾。',
  },
  {
    id: 'explain', label: '划词解释', icon: 'question',
    image: '/product/talktrace-v1.2.1-explain.webp',
    alt: '从左侧会议文字选择片段，在右侧询问 AI 中查看解释并追问',
    caption: '选中没听懂的术语，在「询问 AI」里结合上下文看解释、继续追问。',
  },
  {
    id: 'review', label: '会后复盘', icon: 'list-checks',
    image: '/product/talktrace-v1.2-review.webp',
    alt: '复盘页显示会议纪要，提供待办、会中建议与问答、会议文字和录音入口',
    caption: '会后核对纪要和分工，打开「会中建议与问答」重看副驾卡片。',
  },
  {
    id: 'library', label: '资料库', icon: 'file-search',
    image: '/product/talktrace-v1.2-library.webp',
    alt: '项目资料库展示笔记内容，以及关联会议和决策与待办页签',
    caption: '把笔记加入项目资料，查看关联会议和待办，直接为这个项目开下一场会。',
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
