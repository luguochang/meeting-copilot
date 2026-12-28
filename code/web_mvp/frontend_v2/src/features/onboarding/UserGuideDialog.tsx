import { useState } from "react";
import { createPortal } from "react-dom";
import { ArrowUpRight, BookOpen, X } from "lucide-react";
import { useModalDialog } from "../../components/useModalDialog";

const sections = [
  {
    title: "快速准备",
    body: <>
      <h3>先把语音模型装到本机</h3>
      <p>打开「离线能力」，点击「在线下载」。约 128 MB 的轻量模型可同时用于实时转写和导入录音。</p>
      <p>默认优先主站加速，失败会尝试 GitHub 官方源。也可直接选择「仅 GitHub 官方源」。</p>
      <h3>在另一台电脑下载也可以</h3>
      <p>展开「手动下载地址」，将下载好的原始压缩包拷贝到本机。点击「导入本地模型包」，无需自行解压。校验通过即可开始会议，无需重启。</p>
    </>,
  },
  {
    title: "录音与线上会议收音",
    body: <>
      <h3>先检查是谁的声音</h3>
      <p>在首页点击「开始会议」，允许浏览器访问麦克风。选择输入设备，试说一句并观察音量。没有反应时，检查浏览器地址栏权限和系统的麦克风设置。</p>
      <h3>腾讯会议、飞书与 Zoom</h3>
      <p>麦克风只记录它听到的声音，不会自动获取会议软件内的音频。使用外放时，先确认对方声音能被收录。戴耳机时，麦克风往往只录到你自己。</p>
      <p>需要完整对话时，可在获得参会者同意后导入会议软件保存的录音。正式录音前请告知参会者。</p>
    </>,
  },
  {
    title: "AI 配置与费用",
    body: <>
      <h3>不配 AI 也能录音转写</h3>
      <p>录音与语音识别 100% 本地免费。启用 AI 校对、纪要或问答时，才会发送相应文字和选用的上下文。使用其他 AI 功能时也会发送所需文字，服务商可能按量计费。</p>
      <h3>连接 DeepSeek 或 OpenAI 兼容服务</h3>
      <p>在「AI 设置」中填写服务地址、模型和自己的密钥。DeepSeek 官方地址为 <code>https://api.deepseek.com</code>，推荐 <code>deepseek-flash</code> 非思考模式。</p>
      <p>使用 OpenAI 兼容中转站时，按服务商说明填写地址和模型，在高级设置中选择 Chat Completions 或 Responses。测试连接后保存。</p>
    </>,
  },
  {
    title: "资料库 3 步闭环",
    body: <>
      <h3>让下一场会议接着上次讨论</h3>
      <ol>
        <li>打开会后复盘，点击顶部「归档到项目」。选择项目和文稿，核对后确认。没有项目时先去资料库新建。</li>
        <li>在资料库「项目资料」查看摘要和版本，在「关联会议」回看原会议。来源更新后请复核资料。</li>
        <li>下次开始会议，展开「项目资料与会前准备」选择同一项目。「项目背景与上次遗留」会列出简报和待办。在「询问 AI」中点击资料原文或资料摘要徽标，可展开回答依据。</li>
      </ol>
    </>,
  },
  {
    title: "隐私、备份与反馈",
    body: <>
      <h3>先停止服务，再备份</h3>
      <p>先结束会议，等待录音和文字保存完成，再停止言迹服务。备份便携版的 <code>data/</code> 与 <code>models/</code> 目录。若使用自定义目录，请按实际位置备份并妥善保管。</p>
      <h3>反馈问题前先核对内容</h3>
      <p>打开会议，点击顶部采集状态或「运行详情」，在「会议连接详情」中选择「导出脱敏诊断包」。提交前再次检查，勿公开录音、会议原文、密钥和个人信息。</p>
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
