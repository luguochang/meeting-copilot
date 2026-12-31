import { Link } from 'react-router-dom'
import { guideTitle, recordingSteps } from '../content/recording'
import { site } from '../content/site'
import './DocsPage.css'

const examples: Record<string, { image: string; caption: string }> = {
  levels: {
    image: '/product/talktrace-v1.2.1-preflight.webp',
    caption: '开场前分别检查麦克风和电脑声音',
  },
  playback: {
    image: '/product/talktrace-v1.2.1-playback.webp',
    caption: '复盘时分别播放「我的麦克风」和「会议声音」',
  },
}

export function RecordingGuide() {
  return (
    <main className="container docs-page recording-guide" id="main-content">
      <header className="docs-intro">
        <h1>{guideTitle}</h1>
        <p>戴上耳机，用言迹 v{site.version} 录一段两人对话。先检查两条音量条，再用两句不同的话验证分轨结果。</p>
        <a className="button button--primary" href={site.windowsDownloadUrl}>下载 Windows 便携版 v{site.version}</a>
      </header>
      <div className="docs-columns">
        <nav className="docs-index" aria-label="教程目录">
          <strong>本页目录</strong>
          <Link to="#prepare">准备语音模型</Link>
          <Link to="#record">双轨试录</Link>
          <Link to="#playback">分轨回放</Link>
          <Link to="#troubleshooting">故障排查</Link>
          <Link to="#limits">转写与隐私</Link>
          <Link to="/docs">完整使用指南</Link>
        </nav>
        <article className="docs-copy">
          <section id="prepare">
            <h2>先确认中文语音模型已启用</h2>
            <p>在 Windows 10/11 x64 上解压便携包，双击 <code>启动言迹.bat</code>。在工作台左侧打开「离线能力」，找到 X-ASR 960ms INT8。还没安装时点「一键下载」（约 128 MB），等到显示「已启用（开会自动加载）」。断网电脑可先<Link to="/docs#offline">导入本地模型包</Link>。</p>
            <p>言迹会用本机 CPU 按需加载模型。模型就绪后，中文转写在本地免费完成，无需连接 AI 服务。</p>
          </section>
          <section id="record">
            <h2>用两句话试录双轨</h2>
            {recordingSteps.map(({ id, name, text }, index) => (
              <div key={id}>
                <h3 id={id}>{index + 1}. {name}</h3>
                <p>{text}</p>
                {examples[id] && (
                  <figure>
                    <a href={examples[id].image} target="_blank" rel="noopener noreferrer">
                      <img src={examples[id].image} alt={examples[id].caption} loading="lazy" />
                    </a>
                    <figcaption>{examples[id].caption}（点击放大）</figcaption>
                  </figure>
                )}
              </div>
            ))}
          </section>
          <section id="troubleshooting">
            <h2>试录结果不对，先查哪里？</h2>
            <table aria-label="双轨录音故障排查">
              <thead>
                <tr><th scope="col">现象</th><th scope="col">第一步排查</th><th scope="col">成功标志</th></tr>
              </thead>
              <tbody>
                <tr>
                  <th scope="row">只有对方声音</th>
                  <td>暂停播放，检查麦克风选择、静音开关和浏览器权限，再说一句话。</td>
                  <td>「麦克风」音量条跳动，回放能听见自己。</td>
                </tr>
                <tr>
                  <th scope="row">只有自己声音</th>
                  <td>重新共享。桌面应用选整个屏幕并勾选系统音频，网页选对应标签页并共享音频。</td>
                  <td>对方说话时「电脑声音」音量条跳动，回放能听见对方。</td>
                </tr>
                <tr>
                  <th scope="row">录音有声无字</th>
                  <td>在「离线能力」确认模型已启用，回放核对人声是否清晰，再试录一句中文。</td>
                  <td>会议文字里出现带来源标签的中文。</td>
                </tr>
              </tbody>
            </table>
            <p>已有录音缺字时，如果复盘页显示「从保存录音恢复文字」，可查看范围并尝试补识别。旧版已混合的单轨录音无法自动拆成两轨。</p>
          </section>
          <section id="limits">
            <h2>两条音轨能区分谁？</h2>
            <p>双轨按「麦克风」和「电脑声音」两个输入源区分。远端多人共用电脑声音这一轨，言迹不会自动识别每位远端说话人的身份。共享整个屏幕时也会录入系统通知声，建议提前关闭通知。</p>
            <p>本地转写不上传录音。只有接入并启用自己的远程 AI，使用副驾、问答或整理纪要等功能时，才会调用外部模型。相关文字和资料可能发送给所选服务商，并产生费用。</p>
            <p>继续查看<Link to="/docs">完整使用指南</Link>，了解导入录音和导出文稿。想了解言迹如何在本机处理会议录音，可阅读<a href="https://home.codexai.club/article/talktrace">言迹 Talktrace 工程架构复盘</a>。</p>
          </section>
        </article>
      </div>
    </main>
  )
}
