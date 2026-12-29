import { useState } from "react";
import "./userGuide.css";
import { createPortal } from "react-dom";
import { ArrowUpRight, BookOpen, X } from "lucide-react";
import { useModalDialog } from "../../components/useModalDialog";

const sections = [
  {
    title: "快速开始",
    body: <>
      <h3>装好模型，就能免费转写</h3>
      <p>打开「离线能力」，一键下载约 128 MB 的轻量中文语音模型。如果已有压缩包，点「导入本地模型包」，无需解压。</p>
      <p>看到「已启用」后，回到会议记录点「开始会议」，也可以点「导入录音」处理已有文件。</p>
      <h3>需要副驾或纪要时，再配置 AI</h3>
      <p>打开「AI 设置」，填写服务地址、模型和自己的密钥。先点「保存配置」，再点「测试连接」。</p>
      <p>DeepSeek 可填 <code>https://api.deepseek.com</code> 和 <code>deepseek-flash</code>。使用 OpenAI 兼容服务时，按服务商要求选择 Chat Completions 或 Responses。</p>
    </>,
  },
  {
    title: "麦克风与双路收音",
    body: <>
      <h3>面对面开会</h3>
      <p>选「仅麦克风」，允许浏览器使用麦克风，试说一句，确认音量条有反应。录音前请征得参会者同意。</p>
      <h3>线上会议</h3>
      <p>只听电脑播放的内容，选「仅电脑声音」。也要录下自己的发言，选「麦克风 + 电脑声音」，建议戴耳机减少回声。</p>
      <p>点「共享并检查」看各路音量，或直接点「开始会议」。浏览器会让你选择共享来源。</p>
      <ul>
        <li>网页选正在播放的标签页，开启「共享标签页音频」。</li>
        <li>腾讯会议、Zoom 等 Windows 桌面软件建议选「整个屏幕」，打开「同时分享系统音频」或「共享时包含系统音频」。系统通知也会被录入。</li>
      </ul>
      <p>若窗口只有画面，请重新选择整个屏幕或改用网页版。言迹不保存画面。停止共享后，双路继续收麦克风，单独录电脑声音时停止收音。</p>
    </>,
  },
  {
    title: "实时副驾与划词解释",
    body: <>
      <h3>没听懂，或错过了几句话？</h3>
      <p>在「AI 设置」打开「实时副驾」。遇到难题时，副驾会边生成边展示分点解答。点「我刚错过了什么」可快速跟上讨论。</p>
      <p>也可以选追问方向、组织回应、解释内容，或直接输入问题。关闭「自动建议」后仍可手动提问。</p>
      <h3>看原话，接着问</h3>
      <p>在会议文字中划选术语，或把鼠标移到一段话上，点「解释」查看背景知识。点副驾卡片的「继续追问」可以深入讨论。</p>
      <p>有用的卡片可以「存为笔记」。会后打开复盘，在「会中建议与问答」回看。</p>
    </>,
  },
  {
    title: "笔记与项目资料闭环",
    body: <>
      <h3>把这次的结论带到下次会议</h3>
      <p>在笔记里点「加入项目资料」，或在复盘里点「归档到项目」。在资料库粘贴文本、上传可读文件，提取成功后即可引用。扫描件需先转成文字。</p>
      <p>下次在资料库点「为此项目开始会议」，查看上次遗留事项。只想在本场参考的文件，放入「本场资料」。</p>
      <h3>隐私与备份</h3>
      <p>录音留在本机。远程 AI 会收到相关文字及参考资料，可能按量计费。备份前请结束会议并停止服务，复制便携版的 <code>data/</code> 和 <code>models/</code>，自定义目录请另存。</p>
      <p>反馈前可在会议「详情」中导出脱敏诊断包，请先检查隐私信息。</p>
      <a href="https://github.com/luguochang/meeting-copilot/issues" target="_blank" rel="noopener noreferrer">
        在 GitHub Issues 反馈 <ArrowUpRight size={15} />
      </a>
    </>,
  },
];

export function UserGuideDialog({ onClose }: { onClose: () => void }) {
  const [active, setActive] = useState(0);
  const dialog = useModalDialog(true, onClose);
  return createPortal(
    <div className="guide-layer" onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
      <section className="user-guide" role="dialog" aria-modal="true" aria-label="使用指引" tabIndex={-1} ref={dialog}>
        <header>
          <BookOpen size={20} /><h2>使用指引</h2>
          <button type="button" className="icon-button" onClick={onClose} aria-label="关闭使用指引"><X size={18} /></button>
        </header>
        <div className="guide-body">
          <nav aria-label="指引目录">
            {sections.map(({ title }, i) => <button key={title} type="button" aria-pressed={active === i}
              onClick={() => setActive(i)}>{title}</button>)}
          </nav>
          <article key={active} tabIndex={0} aria-label={sections[active].title}>{sections[active].body}</article>
        </div>
      </section>
    </div>, document.body,
  );
}

export function UserGuideLauncher() {
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" className="product-nav-control guide-launcher" title="使用指引"
      aria-label="使用指引" aria-haspopup="dialog" onClick={() => setOpen(true)}>
      <BookOpen size={17} /><span className="product-nav-control-label">使用指引</span>
    </button>
    {open && <UserGuideDialog onClose={() => setOpen(false)} />}
  </>;
}
