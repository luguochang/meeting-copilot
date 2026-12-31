import { Link } from 'react-router-dom'
import { InstallBar } from '../components/InstallBar'
import { guidePath } from '../content/recording'
import { site } from '../content/site'
import { useReveal } from '../hooks/useReveal'
import './DocsPage.css'

const docNavigation = [
  { id: 'release', label: '选择安装方式' },
  { id: 'start', label: '启动言迹' },
  { id: 'offline', label: '安装语音模型' },
  { id: 'workflow-docs', label: '选择收音与导入' },
  { id: 'provider', label: '实时副驾与问答' },
  { id: 'library', label: '笔记与资料库' },
  { id: 'privacy', label: '隐私与备份' },
  { id: 'faq', label: '常见问题' },
]

const checksumCommands = `$zip = "${site.windowsDownloadUrl.split('/').pop()}"
$expected = ((Get-Content -LiteralPath "$zip.sha256" -First 1) -split '\\s+')[0]
(Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -eq $expected`

export function DocsPage() {
  useReveal()

  return (
    <main className="container docs-page" id="main-content">
      <header className="docs-intro" id="release">
        <h1 className="enter">使用指南</h1>
        <p className="enter enter-1">言迹 v{site.version} 可在本机免费转写麦克风和电脑声音。需要实时副驾、划词解释或整理纪要时，再连接自己的 AI。</p>
        <div className="enter enter-2"><InstallBar /></div>
      </header>

      <div className="docs-columns">
        <nav className="docs-index enter enter-3" aria-label="文档目录">
          <strong>本页目录</strong>
          {docNavigation.map(({ id, label }) => <Link key={id} to={`#${id}`}>{label}</Link>)}
        </nav>

        <article className="docs-copy">
          <Installation />
          <RecordingAndCopilot />
          <ProjectsAndPrivacy />
          <Questions />
        </article>
      </div>
    </main>
  )
}

function Installation() {
  return (
    <>
      <section id="start" className="enter enter-3">
        <h2>第一次打开言迹</h2>
        <p>Windows 10/11 x64 电脑推荐配备 8 GB 及以上内存。便携版自带运行环境，无需独立显卡，也不用另装 Python 或 Node.js。</p>
        <h3>直接下载 Windows 版</h3>
        <p>
          下载 <a href={site.windowsDownloadUrl}>Windows v{site.version} 便携包</a>，<Link to="#checksum">核对校验值</Link>后解压到可写的新文件夹，双击 <code>启动言迹.bat</code>。
          保留启动窗口，浏览器会自动打开工作台。如果没有打开，把窗口里的本机地址复制到浏览器。
        </p>
        <h3 id="command">一行命令或复制给 AI 安装</h3>
        <p>
          在<Link to="#release">上方安装栏</Link>选「一行命令 / 给 AI 安装」。确认信任脚本后，复制命令到 PowerShell，按回车运行。
          也可以点「复制给 AI」，把整段指令粘贴给能在本机执行命令的 Claude、Codex 或 Cursor。
        </p>
        <p>
          脚本默认把言迹装到 <code>%USERPROFILE%\Talktrace</code>，下载语音模型并启动。需要自定义安装时，先
          <a href="/install.ps1" download>保存 Windows 脚本</a>，用 <code>-InstallDir</code> 指定新文件夹，
          <code>-SkipModel</code> 跳过模型下载，<code>-NoLaunch</code> 只安装不启动。
        </p>
        <h3 id="macos">macOS 源码预览版</h3>
        <p>
          支持 Apple Silicon。先装好 Git、uv 和 Apple Silicon 版 Node.js 22.12 或更高版本（含 npm）。
          在<Link to="#release">安装栏</Link>选「macOS」，确认信任脚本后，把命令粘贴到「终端」运行。
          脚本会从 v{site.version} 标签构建并启动言迹。下次打开 <code>~/Talktrace</code> 文件夹，双击 <code>启动言迹.command</code> 即可。
        </p>
      </section>

      <section id="offline" data-reveal>
        <h2>安装语音模型</h2>
        <p>
          在左侧「离线能力」找到轻量中文语音模型 <strong>X-ASR 960ms INT8</strong>。如果显示「已启用」，可以直接
          <Link to="#workflow-docs">开始录音或导入文件</Link>。这两种方式共用一个模型，下载约 128 MB，安装后约占 161 MB。
        </p>
        <h3>电脑能联网</h3>
        <p>点「一键下载」。言迹会先用主站加速，失败后自动切换到 GitHub 官方源。也可以直接选「仅 GitHub 官方源」。</p>
        <h3>下载太慢，或会议电脑不能联网</h3>
        <p>
          展开「手动下载地址」，用另一台电脑下载模型包，再拷到会议电脑。
          点「导入本地模型包」，选中原始的 <code>.tar.bz2</code> 或 <code>.zip</code> 文件，不用解压。装好后无需重启。
        </p>
      </section>
    </>
  )
}

function RecordingAndCopilot() {
  return (
    <>
      <section id="workflow-docs" data-reveal>
        <h2>选择要录的声音</h2>
        <p>请先告知参会者并取得同意。用新版 Chrome 或 Edge 打开言迹，点「开始会议」，在「收音」里选择一种方式。</p>
        <ul>
          <li><strong>仅麦克风。</strong>适合现场开会。选好输入设备，点「检查麦克风」，说句话看音量条是否变化。</li>
          <li><strong>仅电脑声音。</strong>只录浏览器标签页或系统播放的声音，不开启麦克风。停止共享时，收音也会停止。</li>
          <li><strong>麦克风 + 电脑声音。</strong>适合在线讨论。默认 X-ASR 分开转写、保存两路声音。停止共享后，麦克风仍会继续录制。</li>
        </ul>
        <p>第一次用双轨？跟着<Link to={guidePath}>Windows 双轨录音教程</Link>试录两句话，检查两路声音和中文转写。</p>
        <h3>怎样共享电脑声音？</h3>
        <ol>
          <li>点「共享并检查」。如果声音来自网页，选正在播放的标签页，打开「共享标签页音频」。</li>
          <li>如果用的是 Windows 桌面应用，如腾讯会议或 Zoom，选「整个屏幕」，打开「同时分享系统音频」或「共享时包含系统音频」。单独选窗口可能只有画面。</li>
          <li>确认共享后播放一小段声音。双路收音时戴上耳机，再说一句话，确认「电脑声音」和「麦克风」两条音量都有变化。</li>
        </ol>
        <p>确认录音告知，点「开始会议」。看到「正在录音」后再进入正题。双轨转写会在每段文字上方标出声音来源。<a href="/product/talktrace-v1.2.1-preflight.webp" target="_blank" rel="noopener noreferrer">查看收音设置示例</a></p>
        <p>散会时点「结束并整理」，等保存完成。双轨录音可在复盘的「录音」页分别播放「我的麦克风」和「会议声音」。<a href="/product/talktrace-v1.2.1-playback.webp" target="_blank" rel="noopener noreferrer">查看分轨回放示例</a></p>
        <h3>导入 WAV、MP3 或 M4A</h3>
        <p>在首页点「导入录音」，选好文件后等待本机转写。完成后从「会议记录」打开这场会议。</p>
        <h3>核对文字并导出</h3>
        <p>在「会议文字」查看正文，切到「录音」回听。如果生成了纪要，记得核对人名、金额和截止日期。点「导出」可选 Markdown、DOCX 或 JSON。</p>
      </section>

      <section id="provider" data-reveal>
        <h2>连接 AI，使用实时副驾</h2>
        <p>
          只录音和转写可以跳过这一步。使用远程 AI 校对、提问、生成纪要或资料摘要时，服务商会收到相关文字，也可能按用量收费。
          请先确认资料允许外发，并查看服务商的价格和数据处理条款。
        </p>
        <h3>填写服务信息</h3>
        <p>打开「AI 设置」，已有配置时先点「编辑连接」。核对服务地址、协议和模型名称后，再填入对应的 API Key。</p>
        <ul>
          <li><strong>DeepSeek 官方服务。</strong>地址填 <code>https://api.deepseek.com</code>，协议选 Chat Completions。推荐 <code>deepseek-flash</code> 非思考模式。</li>
          <li><strong>OpenAI 兼容服务。</strong>按服务商提供的地址和模型名填写。在「高级设置」选择 Chat Completions 或 Responses。没有单独指定实时或校对模型时，留空即可。</li>
        </ul>
        <p>先点「保存配置」，再点「测试连接」。切换服务商前，记得再次核对地址和密钥。</p>
        <h3>听到难题或陌生术语</h3>
        <p>Windows 便携版已内置纯 Python 实时副驾。在「AI 设置」确认「实时副驾」开启，会中打开同名页签，分点解答会逐段出现。也可以直接提问，或点「我刚错过了什么」补上讨论进度。</p>
        <p>选中会议文字里的术语，点「解释」，到「询问 AI」查看背景知识和原文依据。想深入一层，可以继续追问。会后从复盘页的「会中建议与问答」找回卡片。</p>
      </section>
    </>
  )
}

function ProjectsAndPrivacy() {
  return (
    <>
      <section id="library" data-reveal>
        <h2>下次开会，接着上次的进度</h2>
        <ol>
          <li><strong>把回答存为笔记。</strong>在副驾卡片上点「存为笔记」，或到「笔记」新建独立笔记。在左侧选中笔记，在右侧编辑，然后点「加入项目资料」。</li>
          <li><strong>整理项目资料。</strong>也可以从复盘页归档文稿，或在「资料库」直接添加文本和文件。可读资料解析成功后立即生效，扫描件或解析失败的文件仍需处理。</li>
          <li><strong>从项目开会。</strong>查看「关联会议」和「决策与待办」，点「为此项目开始会议」。弹窗会预选这个项目，并显示已有的上次会议简报。</li>
        </ol>
        <p>
          在「询问 AI」里试着问一句「上次决定先向多少人开放？」点击回答里的「资料原文」或「资料摘要」就能核对出处。
          资料库用本机 SQLite FTS5 全文检索，无需另装数据库。
        </p>
      </section>

      <section id="privacy" data-reveal>
        <h2>隐私与备份</h2>
        <h3>哪些内容会发给服务商？</h3>
        <p>
          浏览器共享电脑声音时会请求画面权限。言迹只处理声音，不保存或上传画面。共享整个屏幕的系统音频也会录到通知声，建议提前关闭通知。
        </p>
        <p>
          言迹默认只在本机地址 <code>127.0.0.1</code> 提供服务，本地转写不上传声音。
          配置并启用远程 AI 后，相关会议文字、提问和项目资料可能发给你选择的服务商。已生效资料的正文也可能用于后台生成摘要。
        </p>
        <h3>停止服务，再备份</h3>
        <p>
          结束会议，确认录音和文字已保存，再双击 Windows 的 <code>停止言迹.bat</code> 或 Mac 的 <code>停止言迹.command</code>。
          只关闭浏览器不会停止服务。
        </p>
        <p>
          Windows 便携版请备份安装目录里的 <code>data/</code> 和 <code>models/</code>，自定义模型位置时请备份实际目录。
          恢复前也要先停服，保留现有副本。<code>data/</code> 可能包含录音、文稿和密钥，请妥善保管。
        </p>
        <h3>反馈问题</h3>
        <p>
          会中可从「详情」选择「导出脱敏诊断包」。在 <a href={`${site.externalLinks.repository}/issues`}>GitHub Issues</a> 描述复现步骤时，
          请再次检查附件和截图，移除个人信息、文件路径、会议内容和密钥。
        </p>
      </section>
    </>
  )
}

function Questions() {
  return (
    <>
      <section id="faq" data-reveal>
        <h2>常见问题</h2>
        <details>
          <summary>8 GB 内存的轻薄本能用吗？</summary>
          <p>建议配备 8 GB 及以上内存。双轨转写会同时运行两个本地识别进程，内存占用高于单路。电脑吃紧时可只录一路，或会后导入录音。会后空闲时模型会自动释放。</p>
        </details>
        <details>
          <summary>断网时可以继续转写吗？</summary>
          <p>可以。提前装好模型或离线导入模型包，实时转写和录音导入都能在本机运行。远程 AI 功能需要联网。</p>
        </details>
        <details>
          <summary>显示「已释放」要重装模型吗？</summary>
          <p>不用。模型文件还在磁盘上，言迹只释放了它占用的内存。准备下一场会议时会自动加载。</p>
        </details>
        <details>
          <summary>为什么电脑声音很清楚，却没录到我说的话？</summary>
          <p>先确认选了「麦克风 + 电脑声音」。戴上耳机，暂停电脑播放，点「共享并检查」后说句话，看「麦克风」音量条。没有变化时，换一个输入设备，检查浏览器权限和麦克风静音开关。</p>
          <p>如果弹窗提示「合并两路转写」，请确认已启动新版言迹并启用默认 X-ASR。合并转写时，同时发言容易漏字。旧录音已经混在一条音轨里，无法通过升级分开回听。</p>
        </details>
        <details>
          <summary>共享窗口里没有声音选项怎么办？</summary>
          <p>网页改选对应标签页，Windows 桌面应用改选整个屏幕。若浏览器仍不支持共享音频，可先用「仅麦克风」，会后导入会议软件保存的录音。</p>
        </details>
        <details>
          <summary>录音有声音，但没有文字怎么办？</summary>
          <p>先在「离线能力」确认模型已就绪，再回放确认能听清人声。复盘页若显示「从保存录音恢复文字」，可以查看可恢复范围并尝试补识别。</p>
        </details>
        <details>
          <summary>浏览器打不开工作台怎么办？</summary>
          <p>确认启动窗口仍在运行。Windows 便携版默认使用端口 8765，端口被占用时会自动更换。请复制本次启动窗口显示的完整地址到浏览器。</p>
        </details>
        <details>
          <summary>Mac 上能用吗？</summary>
          <p>目前为 Apple Silicon 提供<Link to="#macos">源码预览版</Link>。Intel 机型暂不支持。后续进展请看<Link to="/changelog">更新日志</Link>。</p>
        </details>
        <details id="checksum" open>
          <summary>进阶校验（可选）</summary>
          <h3>核对 Windows 便携包的 SHA-256</h3>
          <p>
            v{site.version} 还没有代码签名，Windows SmartScreen 可能提示风险。先确认文件来自
            <a href={`${site.externalLinks.repository}/releases/tag/v${site.version}`}>官方发布页</a>。
            将 <a href={site.windowsDownloadUrl}>ZIP 便携包</a> 和<a href={site.windowsChecksumUrl}>同名校验文件</a>保存在同一个文件夹，保留原文件名。
            在该文件夹打开 PowerShell，粘贴并运行以下命令。
          </p>
          <pre><code>{checksumCommands}</code></pre>
          <p>显示 <code>True</code> 表示校验值一致。显示 <code>False</code> 或报错时请勿运行，核对来源和文件名，重新下载后再试。</p>
        </details>
      </section>
    </>
  )
}
