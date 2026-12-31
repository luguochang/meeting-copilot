import { Link } from 'react-router-dom'
import { AudioLines, ChevronRight, MessagesSquare, FolderCheck, LockKeyhole } from 'lucide-react'
import { ProductArtwork, ProductPreview } from '../components/ProductPreview'
import { InstallBar } from '../components/InstallBar'
import { ScenarioExplorer } from '../components/ScenarioExplorer'
import { useReveal } from '../hooks/useReveal'
import { guidePath } from '../content/recording'
import { site } from '../content/site'

const benefits = [
  [AudioLines, '两路声音，分开转写', '选「麦克风 + 电脑声音」，默认 X-ASR 会分别转写和保存两路声音。会中看来源，会后分开回听。只想录对方，也可以选「仅电脑声音」。'],
  [MessagesSquare, '遇到难题，边听边看解答', '便携包内置纯 Python 实时副驾，无需另装 Node.js。连接自己的 AI 后，副驾会逐段解释难题。选中陌生术语，还能继续追问。'],
  [FolderCheck, '把这次的回答带到下一场', '会后重看副驾卡片，一键保存为笔记。笔记加入项目资料后，从项目直接开始下一场会议，就能接着上次的进度聊。'],
] as const

const steps = [
  ['开始或导入', '征得同意后选择收音方式，或导入 WAV、MP3、M4A 录音。'],
  ['整理与归档', '核对纪要和待办，把会中笔记或复盘文稿加入项目资料。'],
  ['从项目开会', '在资料库点「为此项目开始会议」，会前就能看到上次的决定和待办。'],
]

// The curves echo the waveform in the workbench mark.
function SoundLines() {
  return (
    <svg className="sound-lines" viewBox="0 0 1440 260" preserveAspectRatio="none" aria-hidden="true">
      {Array.from({ length: 15 }, (_, i) => (
        <path key={i} d={`M-20 ${90+i*6} C140 ${320-i*16} 216 ${-66+i*13} 405 160 S820 212 960 155 S1150 ${270-i*14} 1290 ${118+i*6} S1420 ${-15+i*12} 1470 125`} />
      ))}
    </svg>
  )
}

function Hero() {
  const picture = <ProductArtwork mode="live" compact />
  return (
    <section className="hero" aria-labelledby="hero-title">
      <div className="hero-copy container">
        <Link className="release-pill enter" to="/changelog">
          <span>v{site.version}</span> · 本地免费转写 · 源码公开 <ChevronRight size={14} />
        </Link>
        <h1 className="enter enter-1" id="hero-title"><span>双方发言分开记，</span><span>难题当场问副驾</span></h1>
        <p className="lead enter enter-2">麦克风和电脑声音分轨录制，中文转写在本机免费完成。<br />
          连接自己的 AI，实时看解答，会后一键整理纪要。</p>
        <div className="enter enter-3"><InstallBar /></div>
      </div>
      <div className="hero-stage">
        <SoundLines />
        {site.demoUrl.startsWith('/') ?
          <Link className="hero-window" to={site.demoUrl} aria-label="查看五个产品视图">{picture}</Link> :
          <a className="hero-window" href={site.demoUrl}>{picture}</a>}
      </div>
    </section>
  )
}

export function HomePage() {
  useReveal()
  return (
    <main id="main-content" className="landing">
      <Hero />
      <section className="section container benefits" aria-labelledby="benefits-title" data-reveal>
        <h2 id="benefits-title">为什么用言迹</h2>
        <div className="trio">
          {benefits.map(([Glyph, title, text], index) => (
            <article key={title}>
              <Glyph size={29} strokeWidth={1.65} aria-hidden="true" />
              <h3>{title}</h3>
              <p>{text}{index === 0 && <Link className="text-link" to={guidePath}>Windows 双轨录音教程</Link>}</p>
            </article>
          ))}
        </div>
      </section>
      <ProductPreview />
      <section className="section container flow" id="workflow" aria-labelledby="workflow-title" data-reveal>
        <h2 id="workflow-title">三步，让下次会议接得上</h2>
        <ol className="trio">
          {steps.map(([title, text], i) => (
            <li key={title}>
              <span aria-hidden="true">0{i + 1}</span>
              <h3>{title}</h3><p>{text}</p>
            </li>
          ))}
        </ol>
      </section>
      <ScenarioExplorer />
      <section className="privacy" id="privacy" aria-labelledby="trust-title">
        <div className="container" data-reveal>
          <LockKeyhole size={28} strokeWidth={1.5} />
          <h2 id="trust-title">录音保存在本机</h2>
          <p>共享电脑声音时，言迹不保存屏幕画面。安装语音模型后，断网也能转写。启用远程 AI 后，相关文字和资料可能发送给你选择的服务商，并产生费用。</p>
        </div>
      </section>
      <section className="section container download" id="download" aria-labelledby="download-title" data-reveal>
        <img src="/brand/talktrace-mark.svg" alt="" width="64" height="64" loading="lazy" decoding="async" />
        <h2 id="download-title">下一场会议，用言迹记录</h2>
        <InstallBar />
        <Link className="text-link" to="/docs">查看使用指南 <ChevronRight size={16} /></Link>
      </section>
    </main>
  )
}
