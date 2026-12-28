import { Link } from 'react-router-dom'
import { AudioLines, ChevronRight, FileAudio2, FolderCheck, LockKeyhole } from 'lucide-react'
import { ProductArtwork, ProductPreview } from '../components/ProductPreview'
import { InstallBar } from '../components/InstallBar'
import { ScenarioExplorer } from '../components/ScenarioExplorer'
import { useReveal } from '../hooks/useReveal'
import { site } from '../content/site'

const benefits = [
  [AudioLines, '免费本地转写，不限时长', '中文和中英混说都在本机识别，录音不上传。普通 8 GB 轻薄本也能用，散会后自动释放语音模型占用的内存。'],
  [FileAudio2, '边开会边记，也能导入录音', '开会时，边说边看文字。已有 WAV、MP3 或 M4A 录音？直接导入，自动生成带标点的文字稿。'],
  [FolderCheck, '一键出纪要，还能记住每场会', '连接自己的 DeepSeek 或 OpenAI，校对文字、整理纪要与待办。归档到项目，下次开会就能接着聊。'],
] as const

const steps = [
  ['开始或导入', '征得同意后打开麦克风，或选一段已有录音。'],
  ['整理与归档', '核对纪要与负责人，把确认过的内容归入项目。'],
  ['下次自动接续', '会前选同一项目，自动带出上次决定和未完成的事。'],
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
          <span>v{site.version}</span> · 免费本地 AI 会议助手 · 源码公开 <ChevronRight size={14} />
        </Link>
        <h1 className="enter enter-1" id="hero-title"><span>开会本地免费转文字，</span><span>会后一键出纪要</span></h1>
        <p className="lead enter enter-2">录音和文字都留在自己电脑，不限时长、<span>不用买会员。</span>支持实时转写与导入录音，<br />
          还能记住每个项目的历史讨论，下次开会自动带出上次遗留。</p>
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
          {benefits.map(([Glyph, title, text]) => (
            <article key={title}>
              <Glyph size={29} strokeWidth={1.65} aria-hidden="true" />
              <h3>{title}</h3>
              <p>{text}</p>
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
          <h2 id="trust-title">录音留在本机，你的会议只属于你</h2>
          <p>安装语音模型后，断网也能转写。只有启用 AI 功能时，相关文字和选定的资料才会发送给你选择的服务商，可能产生费用。</p>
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
