import { Link } from 'react-router-dom'
import { InstallBar } from '../components/InstallBar'
import { site } from '../content/site'
import { useReveal } from '../hooks/useReveal'
import './DocsPage.css'

const docNavigation = [
  { id: 'release', label: '选择安装方式' },
  { id: 'start', label: '启动言迹' },
  { id: 'offline', label: '安装语音模型' },
  { id: 'workflow-docs', label: '录音与导入' },
  { id: 'provider', label: '连接 AI' },
  { id: 'library', label: '项目资料库' },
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
        <p className="enter enter-1">在本机免费录音、转写，无需密钥。想让 AI 整理纪要时，再连接自己的服务。</p>
        <div className="enter enter-2"><InstallBar /></div>
      </header>

      <div className="docs-columns">
        <nav className="docs-index enter enter-3" aria-label="文档目录">
          <strong>本页目录</strong>
          {docNavigation.map(({ id, label }) => <Link key={id} to={`#${id}`}>{label}</Link>)}
        </nav>

        <article className="docs-copy">
          <section id="start" className="enter enter-3">
            <h2>第一次打开言迹</h2>
            <p>Windows 10/11 x64 电脑推荐配备 8 GB 及以上内存。便携版自带运行环境，无需独立显卡，也不用另装 Python 或 Node.js。</p>
            <h3>直接下载 Windows 版</h3>
            <p>
              把 <a href={site.windowsDownloadUrl}>ZIP 便携包</a> 完整解压到可写的新文件夹，双击 <code>启动言迹.bat</code>。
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
              支持 Apple Silicon（M1–M4）。先装好 Git、uv 和 Apple Silicon 版 Node.js 22.12 或更高版本（含 npm）。
              在<Link to="#release">安装栏</Link>选「macOS」，确认信任脚本后，把命令粘贴到「终端」运行。
              脚本会从 main 分支构建并启动言迹。下次打开 <code>~/Talktrace</code> 文件夹，双击 <code>启动言迹.command</code> 即可。
            </p>
          </section>

          <section id="offline" data-reveal>
            <h2>安装语音模型</h2>
            <p>
              从首页「3 步快速上手」或左侧「离线能力」找到 <strong>X-ASR 960ms INT8</strong>。如果显示「已就绪」，可以直接
              <Link to="#workflow-docs">开始录音或导入文件</Link>。这两种方式共用一个模型，下载约 128 MB，安装后约占 161 MB。
            </p>
            <h3>电脑能联网</h3>
            <p>点「在线下载」。言迹会先用主站加速，失败后自动切换到 GitHub 官方源。也可以直接选「仅 GitHub 官方源」。</p>
            <h3>下载太慢，或会议电脑不能联网</h3>
            <p>
              展开「手动下载地址」，用另一台电脑下载模型包，再拷到会议电脑。
              点「导入本地模型包」，选中原始的 <code>.tar.bz2</code> 或 <code>.zip</code> 文件，不用解压。装好后无需重启。
            </p>
          </section>

          <section id="workflow-docs" data-reveal>
            <h2>录下会议，或导入已有录音</h2>
            <p>录音或处理已有录音前，请先告知参会者并取得同意。</p>
            <h3>现场开会</h3>
            <p>
              点「开始会议」，允许浏览器访问麦克风。选好输入设备，点「检查麦克风」，说一句话，看看音量有没有变化。
              确认录音告知并开始，看到「正在录音」再进入正题。散会后点「结束并整理」，等录音和文字保存完成。
            </p>
            <h3>用腾讯会议、飞书或 Zoom 开会</h3>
            <p>
              浏览器用麦克风收音，戴耳机时可能只录到自己。用外放时先试录一段并回放，确认能听清双方的声音。
              也可以在会后导入会议软件保存的完整录音。
            </p>
            <h3>导入 WAV、MP3 或 M4A</h3>
            <p>在首页点「导入录音」，选好文件后等待本机转写。完成后从「会议记录」打开这场会议。</p>
            <h3>核对文字并导出</h3>
            <p>在「会议文字」查看正文，切到「录音」回听。如果生成了纪要，记得核对人名、金额和截止日期。点「导出」可选 Markdown、DOCX 或 JSON。</p>
          </section>

          <section id="provider" data-reveal>
            <h2>需要纪要或问答时，再连接 AI</h2>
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
          </section>

          <section id="library" data-reveal>
            <h2>下次开会，接着上次的进度</h2>
            <ol>
              <li><strong>归档到项目。</strong>在复盘页顶部点「归档到项目」，选好项目和文稿，核对后确认。还没有项目时，先去「资料库」点「新建项目」。</li>
              <li><strong>核对资料。</strong>从「项目资料」查看摘要、关键词和版本，从「关联会议」回看当时的讨论。如果原文有改动，记得复核版本。</li>
              <li><strong>下次选同一项目。</strong>展开「项目资料与会前准备」，选定项目后，在「项目背景与上次遗留」查看简报和待办。</li>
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
              言迹默认只在本机地址 <code>127.0.0.1</code> 提供服务，本地转写不上传声音。
              配置并启用远程 AI 后，相关会议文字、提问和选定的资料片段会发给你选择的服务商。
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
              会中可从「运行详情」选择「导出脱敏诊断包」。在 <a href={`${site.externalLinks.repository}/issues`}>GitHub Issues</a> 描述复现步骤时，
              请再次检查附件和截图，移除个人信息、文件路径、会议内容和密钥。
            </p>
          </section>

          <section id="faq" data-reveal>
            <h2>常见问题</h2>
            <details>
              <summary>8 GB 内存的轻薄本能用吗？</summary>
              <p>可以。实测后端闲置占用低于 100 MB，会中语音进程约 600 MB，会后空闲时自动释放模型。实际用量随设备和任务变化，浏览器另占内存。</p>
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
              <summary>录音有声音，但没有文字怎么办？</summary>
              <p>先在「离线能力」确认模型已就绪，再回放确认能听清人声。复盘页若显示「从保存录音恢复文字」，可以查看可恢复范围并尝试补识别。</p>
            </details>
            <details>
              <summary>浏览器打不开工作台怎么办？</summary>
              <p>确认启动窗口仍在运行。Windows 便携版默认使用端口 8765，端口被占用时会自动更换。请复制本次启动窗口显示的完整地址到浏览器。</p>
            </details>
            <details>
              <summary>Mac 上能用吗？</summary>
              <p>目前为 Apple Silicon（M1–M4）提供<Link to="#macos">源码预览版</Link>。Intel 机型暂不支持。后续进展请看<Link to="/changelog">更新日志</Link>。</p>
            </details>
            <details id="checksum">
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
        </article>
      </div>
    </main>
  )
}
