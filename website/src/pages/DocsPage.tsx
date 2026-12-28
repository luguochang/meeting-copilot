import { Icon } from '../components/Icon'
import { site } from '../content/site'
import { useReveal } from '../hooks/useReveal'
import './DocsPage.css'

const docNavigation = [
  { id: 'release', label: '下载与校验' },
  { id: 'start', label: '启动与上手' },
  { id: 'offline', label: '安装语音模型' },
  { id: 'workflow-docs', label: '录音与导入' },
  { id: 'provider', label: '可选 AI 服务' },
  { id: 'library', label: '项目资料库' },
  { id: 'privacy', label: '隐私与备份' },
  { id: 'faq', label: '常见问题' },
]

const checksumCommands = `$zip = 'talktrace-web-v1.1.0-win-x64.zip'
$actual = (Get-FileHash $zip -Algorithm SHA256).Hash
$expected = (Get-Content "$zip.sha256" -First 1).Split(' ')[0]
$actual -eq $expected`

export function DocsPage() {
  useReveal()

  return (
    <main className="subpage docs-guide" id="main-content">
      <header className="subpage-hero">
        <div className="container" data-reveal>
          <span className="eyebrow">言迹 Talktrace · v1.1.0</span>
          <h1>Windows 使用指南</h1>
          <p>下载约 74 MB 的便携包，在本机浏览器里打开言迹。首次转写再安装约 128 MB 的语音模型，录音和转写都免费，无需 AI 密钥。</p>
          <div className="subpage-hero__actions">
            <a className="button button--primary" href={site.windowsDownloadUrl}>
              下载 Windows 版 <Icon name="download" size={17} />
            </a>
            <a className="button button--outline" href={site.windowsChecksumUrl}>SHA-256 校验文件</a>
          </div>
        </div>
      </header>

      <div className="container docs-layout">
        <aside className="docs-sidebar" data-reveal>
          <strong>本页内容</strong>
          <nav aria-label="文档目录">
            {docNavigation.map(({ id, label }) => <a key={id} href={`#${id}`}>{label}</a>)}
          </nav>
          <div className="docs-sidebar__status">
            <span className="status-dot" />
            <p>
              <strong>Windows v1.1.0</strong>
              便携公开版 · 2026-12-28
            </p>
          </div>
        </aside>

        <article className="docs-content">
          <section id="release" data-reveal>
            <span className="docs-kicker">01</span>
            <h2>下载并核对文件</h2>
            <p>
              适用 Windows 10/11 x64。建议配备 8 GB 或以上内存，无需独立显卡。
              便携包已内置运行环境，不用安装 Python 或 Node.js。
            </p>
            <p>
              将 <a href={site.windowsDownloadUrl}>ZIP 便携包</a> 与同名
              <a href={site.windowsChecksumUrl}> .sha256 校验文件</a> 保存在同一个文件夹中，保留原文件名。
              在这个文件夹打开 PowerShell，粘贴并运行下方命令。
            </p>
            <div className="code-block">
              <div><span>PowerShell · 核对 SHA-256</span><Icon name="code-2" size={17} /></div>
              <pre><code>{checksumCommands}</code></pre>
            </div>
            <p>
              显示 <code>True</code> 表示两个校验值一致。显示 <code>False</code> 或出现错误时请停止，
              检查文件名和下载来源，必要时从 <a href={`${site.externalLinks.repository}/releases/tag/v1.1.0`}>GitHub 发布页</a> 重新下载。
            </p>
            <div className="docs-callout docs-callout--warning">
              <Icon name="circle-alert" size={20} />
              <p>
                <strong>遇到 Windows SmartScreen 提示怎么办？</strong>
                当前版本尚未代码签名。请先确认来自官方发布页，且校验一致。确认信任后，若系统允许，可选择「更多信息」→「仍要运行」。
              </p>
            </div>
          </section>

          <section id="start" data-reveal>
            <span className="docs-kicker">02</span>
            <h2>启动言迹，完成首次准备</h2>
            <p>
              将 ZIP 完整解压到可写的新文件夹，双击 <code>启动言迹.bat</code>，保留启动窗口。
              浏览器会自动打开工作台。若未打开，请复制窗口里的本机地址到浏览器。
            </p>
            <ol className="docs-steps">
              <li>
                <span>1</span>
                <div>
                  <strong>安装本地语音模型</strong>
                  <p>在首页「3 步快速上手」里打开第一项，或直接进入左侧「离线能力」。</p>
                </div>
              </li>
              <li>
                <span>2</span>
                <div>
                  <strong>选择是否配置 AI</strong>
                  <p>只需要录音和文字时可跳过。想让 AI 校对文字、整理纪要或回答问题，再打开「AI 设置」。</p>
                </div>
              </li>
              <li>
                <span>3</span>
                <div>
                  <strong>开始首场会议</strong>
                  <p>首次使用建议先试录一小段，结束后回放，确认自己和对方的声音都能听清。</p>
                </div>
              </li>
            </ol>
          </section>

          <section id="offline" data-reveal>
            <span className="docs-kicker">03</span>
            <h2>安装免费语音模型</h2>
            <p>
              在「离线能力」找到 <strong>X-ASR 960ms INT8</strong>。实时转写和导入录音共用这一个模型，
              选择下列任一种方式即可。
            </p>
            <h3>能联网，直接下载</h3>
            <p>点击「在线下载」。默认优先使用主站加速，失败后自动回退到 GitHub 官方源。也可以手动选择「仅 GitHub 官方源」。</p>
            <h3>网络受限，导入本地模型包</h3>
            <p>
              展开「手动下载地址」，从主站或官方链接下载模型包，也可以用另一台电脑下载后拷回。
              点击「导入本地模型包」，选择原始的 <code>.tar.bz2</code> 或 <code>.zip</code> 文件，不用解压。
            </p>
            <div className="docs-callout docs-callout--info">
              <Icon name="circle-check" size={20} />
              <p>
                <strong>安装成功后，无需重启</strong>
                言迹会逐一核对 4 个模型文件的 SHA-256。轻量语音模型显示「已就绪」后，即可开始会议或导入录音。约 128 MB 是下载体积，解压后占用会更大。
              </p>
            </div>
          </section>

          <section id="workflow-docs" data-reveal>
            <span className="docs-kicker">04</span>
            <h2>现场录音或导入已有文件</h2>
            <p>录音或处理已有录音前，请告知参会者并取得同意。</p>
            <h3>现场会议</h3>
            <p>点击「开始会议」，允许浏览器访问麦克风。选择输入设备，点击「检查麦克风」，试说一句并观察输入音量。确认录音告知后开始，看到「正在录音」再进入正题。</p>
            <h3>腾讯会议、飞书或 Zoom</h3>
            <p>网页使用麦克风，无法自动取得会议软件里的声音。戴耳机时可能只录到自己。使用外放时请先试录，或在会后导入会议软件保存的完整录音。</p>
            <h3>导入 WAV、MP3 或 M4A</h3>
            <p>从首页点「导入录音」，选择文件并等候本地转写。完成后从「会议记录」打开该场会议，在「会议文字」核对正文，切到「录音」回放。</p>
            <h3>结束、核对与导出</h3>
            <p>实时会议点击「结束并整理」，等录音和文字保存完成。启用 AI 后可核对纪要、决策与待办。确认人名、日期和金额，再点「导出」选择 Markdown、DOCX 或 JSON。</p>
          </section>

          <section id="provider" data-reveal>
            <span className="docs-kicker">05</span>
            <h2>按需连接 AI 服务</h2>
            <p>在「AI 设置」中填写服务地址、模型和自己的 API Key。已有配置时先点「编辑连接」。</p>
            <h3>DeepSeek 官方服务</h3>
            <p>服务地址填 <code>https://api.deepseek.com</code>，推荐使用 <code>deepseek-flash</code> 非思考模式。接口协议选择 Chat Completions。</p>
            <h3>OpenAI 兼容中转服务</h3>
            <p>按服务商给出的地址与模型名填写。展开「高级设置」，按服务商要求选择 Chat Completions 或 Responses。没有单独指定实时或校对模型时，保留空白即可。</p>
            <p>点击「保存配置」，再点「测试连接」。如果要切换服务商，先核对新地址和协议，再填入对应密钥。</p>
            <div className="docs-callout docs-callout--info">
              <Icon name="info" size={20} />
              <p>
                <strong>哪些操作可能收费？</strong>
                本地录音与转写免费。启用远程 AI 校对、纪要、问答或资料摘要时，服务商可能按用量收费。请先核对服务商的价格与数据处理条款。
              </p>
            </div>
          </section>

          <section id="library" data-reveal>
            <span className="docs-kicker">06</span>
            <h2>让下一场会议接上这一次</h2>
            <p>项目资料库通过本机 SQLite FTS5 全文检索查找已确认的资料，无需另装向量数据库。</p>
            <ol className="docs-steps">
              <li>
                <span>1</span>
                <div>
                  <strong>会后归档</strong>
                  <p>在复盘页顶部点击「归档到项目」，选择项目和文稿，核对后确认。还没有项目时，先在「资料库」点击「新建项目」。</p>
                </div>
              </li>
              <li>
                <span>2</span>
                <div>
                  <strong>核对摘要和来源</strong>
                  <p>从「项目资料」查看摘要、关键词和版本，从「关联会议」回看当时的讨论。原文有更新时请复核资料版本。</p>
                </div>
              </li>
              <li>
                <span>3</span>
                <div>
                  <strong>下次开会选择同一项目</strong>
                  <p>展开「项目资料与会前准备」，选择项目。「项目背景与上次遗留」会显示简报和待办。使用「询问 AI」时，点击回答里的「资料原文」或「资料摘要」徽标，就能展开对应片段。</p>
                </div>
              </li>
            </ol>
          </section>

          <section id="privacy" data-reveal>
            <span className="docs-kicker">07</span>
            <h2>隐私、备份与反馈</h2>
            <div className="boundary-grid">
              <div>
                <Icon name="shield-check" size={22} />
                <h3>本地识别</h3>
                <p>服务默认仅监听 <code>127.0.0.1</code>。录音和本地转写都在本机完成，不上传声音。</p>
              </div>
              <div>
                <Icon name="hand" size={22} />
                <h3>远程 AI</h3>
                <p>只有配置并启用远程 AI 后，言迹才会将相关会议文字、提问和选定资料发送给你选择的服务商。</p>
              </div>
              <div>
                <Icon name="activity" size={22} />
                <h3>停止服务</h3>
                <p>结束会议，确认录音与文字已保存，双击 <code>停止言迹.bat</code>。仅关闭浏览器不会停止服务。</p>
              </div>
              <div>
                <Icon name="database-backup" size={22} />
                <h3>备份与恢复</h3>
                <p>停服后备份 <code>data/</code> 和 <code>models/</code>。自定义模型目录请按实际位置备份。恢复前先停服并保留现有副本。</p>
              </div>
            </div>
            <h3>反馈问题</h3>
            <p>
              在会中打开「运行详情」，按需「导出脱敏诊断包」。在 <a href={`${site.externalLinks.repository}/issues`}>GitHub Issues</a> 提交复现步骤前，
              请再次移除私人信息、文件路径、会议内容和密钥。请勿公开上传可能包含密钥和录音的 <code>data/</code>。
            </p>
          </section>

          <section id="faq" data-reveal>
            <span className="docs-kicker">08</span>
            <h2>常见问题</h2>
            <div className="faq-list">
              <details>
                <summary>8 GB 内存的轻薄本能用吗？</summary>
                <p>可以。轻量版实测后端闲置内存低于 100 MB，会中语音进程约 600 MB，会后空闲自动释放模型。实际用量随设备和任务变化，浏览器另占内存。</p>
              </details>
              <details>
                <summary>断网时可以继续转写吗？</summary>
                <p>可以。先安装好语音模型，或离线导入模型包。实时转写和导入录音都能在本地运行，远程 AI 功能需要联网。</p>
              </details>
              <details>
                <summary>显示「已释放」需要重装模型吗？</summary>
                <p>不用。「已释放」表示空闲时卸下了内存中的模型，磁盘文件仍在。准备下一场会议时会自动加载。</p>
              </details>
              <details>
                <summary>录音有声音，但没有文字怎么办？</summary>
                <p>先在「离线能力」确认模型已就绪，再回放核对是否有人声。复盘页若显示「从保存录音恢复文字」，可查看可恢复范围并尝试补识别。</p>
              </details>
              <details>
                <summary>浏览器打不开工作台怎么办？</summary>
                <p>确认启动窗口仍在运行。默认端口为 8765，端口占用时会自动更换，请使用启动窗口这次显示的完整地址。官网用于下载与查阅文档，工作台在本机运行。</p>
              </details>
              <details>
                <summary>macOS 可以下载吗？</summary>
                <p>目前提供 Windows x64 便携版，macOS 版本仍在计划中。可在<a href="/changelog">更新日志</a>查看进展。</p>
              </details>
            </div>
          </section>
        </article>
      </div>
    </main>
  )
}
