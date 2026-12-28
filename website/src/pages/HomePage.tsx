import { Icon } from '../components/Icon'
import { ProductArtwork, ProductPreview } from '../components/ProductPreview'
import { ReleasePanel } from '../components/ReleasePanel'
import { ScenarioExplorer } from '../components/ScenarioExplorer'
import { WorkflowOrbit } from '../components/WorkflowOrbit'
import { site, trustItems } from '../content/site'

export function HomePage() {
  return (
    <main id="main-content">
      <section className="hero-section" aria-labelledby="hero-title">
        <div className="container hero-section__inner">
          <div className="hero-copy">
            <div className="hero-copy__stage">
              <span className="status-dot" />
              {site.stage}
              <a href="/changelog">查看更新</a>
            </div>
            <h1 id="hero-title">言迹 <small>Talktrace</small></h1>
            <p className="hero-copy__promise">免费本地转写，随时找回原话。</p>
            <p className="hero-copy__description">
              边开会边看文字，也能导入已有录音。按需接入 AI 生成纪要，把确认过的结论存进项目，下次开会接着讨论。
            </p>
            <div className="hero-copy__actions">
              <a className="button button--primary button--large" href={site.windowsDownloadUrl}>
                <Icon name="download" size={18} />
                下载 Windows 版
              </a>
              <a className="button button--outline button--large" href="/docs#start">
                3 分钟上手
                <Icon name="arrow-right" size={17} />
              </a>
            </div>
            <div className="hero-trust">
              <span>便携 ZIP 约 74 MB</span>
              <a href={site.windowsChecksumUrl}>SHA-256 校验文件</a>
            </div>
          </div>
          <a className="hero-visual" href={site.demoUrl} aria-label="查看五张产品界面截图">
            <div className="hero-visual__chrome" aria-hidden="true">
              <span />
              <span />
              <span />
              <p>会中工作台 · 实时转写与资料引用</p>
              <Icon name="external-link" size={14} />
            </div>
            <ProductArtwork mode="live" compact />
          </a>
        </div>
        <div className="hero-section__foot container">
          <span><Icon name="audio-lines" size={19} />按需下载约 128 MB 语音模型</span>
          <span><Icon name="file-text" size={18} />支持 WAV、MP3、M4A 导入</span>
          <span><Icon name="shield-check" size={18} />录音留在本机</span>
          <span><Icon name="activity" size={18} />推荐 8 GB 内存，无需独显</span>
        </div>
      </section>

      <ProductPreview />

      <section className="workflow-section section" id="workflow" aria-labelledby="workflow-title">
        <div className="container">
          <div className="section-heading section-heading--split">
            <div>
              <span className="eyebrow">工作流程</span>
              <h2 id="workflow-title">从本次发言，到下次会议的简报</h2>
            </div>
            <p>用同一个项目串起会议、纪要和资料。选择任一步，看看具体怎么做。</p>
          </div>
          <WorkflowOrbit />
        </div>
      </section>

      <section className="scenario-section section" id="scenarios" aria-labelledby="scenario-title">
        <div className="container">
          <div className="section-heading section-heading--center">
            <span className="eyebrow">使用场景</span>
            <h2 id="scenario-title">带着问题，回到原话</h2>
            <p>在「AI 设置」接入 DeepSeek 官方服务或 OpenAI 兼容中转，即可使用校对、问答和纪要。推荐 deepseek-flash 非思考模式。</p>
          </div>
          <ScenarioExplorer />
        </div>
      </section>

      <section className="trust-section section" aria-labelledby="trust-title">
        <div className="container">
          <div className="trust-section__heading">
            <span className="eyebrow eyebrow--light">本地与隐私</span>
            <h2 id="trust-title">在自己的电脑上开会</h2>
            <p>工作台在浏览器里打开，服务默认只监听本机 127.0.0.1。便携版自带运行环境，无需安装 Python、PyTorch 或 Node.js。</p>
            <a href="/docs#privacy">了解隐私与备份 <Icon name="arrow-right" size={16} /></a>
          </div>
          <div className="trust-grid">
            {trustItems.map((item) => (
              <div className="trust-item" key={item.title}>
                <Icon name={item.icon} size={23} />
                <strong>{item.title}</strong>
                <p>{item.description}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="release-section section" id="download" aria-label="下载与发布状态">
        <div className="container"><ReleasePanel /></div>
      </section>
    </main>
  )
}
