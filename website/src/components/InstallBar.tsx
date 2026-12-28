import { useEffect, useId, useRef, useState } from 'react'
import { Command, Terminal, Sparkles } from 'lucide-react'
import { Icon } from './Icon'
import { PreviewTabs } from './PreviewTabs'
import { ReleasePanel } from './ReleasePanel'
import '../styles/install.css'

const windows = 'irm https://talktrace.codexai.club/install.ps1 | iex'
const mac = 'curl -fsSL https://talktrace.codexai.club/install.sh | bash'
const prompt = `请帮我运行 ${windows} 安装并启动「言迹」免费本地 AI 会议助手，安装完成后告诉我本机访问地址。`
const options = [
  { id: 'download', label: '直接下载 Windows', icon: <Icon name="download" size={16} /> },
  { id: 'terminal', label: '一行命令 / 给 AI 安装', icon: <Terminal size={16} /> },
  { id: 'mac', label: 'macOS', icon: <Command size={15} /> },
]

function CopyButton({ value, ai = false }: { value: string; ai?: boolean }) {
  const [status, setStatus] = useState<'idle' | 'copied' | 'manual'>('idle')
  const field = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    if (status === 'manual') field.current?.select()
    if (status !== 'copied') return
    const timer = setTimeout(() => setStatus('idle'), 2000)
    return () => clearTimeout(timer)
  }, [status])

  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setStatus('copied')
    } catch {
      setStatus('manual')
    }
  }

  const copied = status === 'copied'
  return (
    <div className={ai ? 'ai-copy' : 'command-copy'}>
      <button type="button" data-copied={copied} onClick={copy} aria-live="polite"
        aria-label={copied ? '已复制' : ai ? undefined : '复制安装命令'}>
        {copied ? <><Icon name="check" size={17} />已复制</> : ai
          ? <><Sparkles size={15} />复制给 AI（Claude / Codex / Cursor）一键安装</>
          : <><Icon name="copy" size={16} /><span>复制</span></>}
      </button>
      {status === 'manual' && <label className="copy-fallback">无法访问剪贴板，请选中后手动复制
        <textarea ref={field} readOnly value={value} rows={ai ? 4 : 2} />
      </label>}
    </div>
  )
}

export function InstallBar() {
  const [active, select] = useState(0)
  const id = useId()
  const command = active === 1 ? windows : mac
  const split = command.lastIndexOf('/') + 1
  return (
    <div className="install-bar">
      <PreviewTabs name={id} className="segmented install-tabs" label="选择安装方式" items={options}
        active={active} onSelect={select} />
      <div key={active} id={id + '-panel'} role="tabpanel" aria-labelledby={id + '-tab-' + options[active].id}
        className="install-panel">
        {active === 0 ? <ReleasePanel /> : (
          <>
            <div className="terminal">
              <code><span>{command.slice(0, split)}</span><wbr />{command.slice(split)}</code>
              <CopyButton value={command} />
            </div>
            {active === 1 ? <CopyButton value={prompt} ai /> :
              <p className="install-hint">Apple Silicon (M1–M4) 预览支持 · 需 Git、uv 和 Node.js</p>}
          </>
        )}
      </div>
    </div>
  )
}
