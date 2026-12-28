export type SiteLink = {
  label: string
  href: string
}

const configuredTrialUrl = import.meta.env.VITE_TRIAL_URL?.trim()
const windowsDownloadUrl = 'https://github.com/luguochang/meeting-copilot/releases/download/v1.1.0/talktrace-web-v1.1.0-win-x64.zip'

export const site = {
  name: 'Talktrace',
  chineseName: '言迹',
  publicUrl: 'https://talktrace.codexai.club/',
  version: '1.1.0',
  stage: 'Windows v1.1.0 · 便携公开版',
  description: '言迹 Talktrace v1.1.0 提供免费本地实时转写、WAV / MP3 / M4A 录音导入、可选 AI 纪要与项目资料库。Windows 便携 ZIP 约 74 MB，语音模型按需安装约 128 MB。',
  windowsDownloadUrl,
  windowsChecksumUrl: windowsDownloadUrl + '.sha256',
  trialUrl: configuredTrialUrl || '/docs#release',
  trialLabel: configuredTrialUrl ? '提交反馈' : '下载与校验',
  demoUrl: import.meta.env.VITE_DEMO_URL || '/#product-preview',
  navigation: [
    { label: '产品界面', href: '/#product-preview' },
    { label: '工作流程', href: '/#workflow' },
    { label: '使用场景', href: '/#scenarios' },
    { label: '使用指南', href: '/docs' },
    { label: '更新日志', href: '/changelog' },
  ] satisfies SiteLink[],
  externalLinks: {
    repository: 'https://github.com/luguochang/meeting-copilot',
    blog: 'https://blog.csdn.net/luguochang',
    sponsor: 'https://codexai.club/',
  },
}

export const workflowSteps = [
  {
    id: 'capture',
    icon: 'mic',
    shortLabel: '录音与导入',
    title: '现场开会，或导入已有录音',
    description: '在「离线能力」安装一次 X-ASR 960ms INT8。现场录音和导入 WAV、MP3、M4A 都用这一个本地模型。',
    proof: '语音识别免费，装好模型后断网也能转写。',
  },
  {
    id: 'transcript',
    icon: 'audio-lines',
    shortLabel: '实时转写',
    title: '看着文字记下重点',
    description: '打开麦克风，看音量和转写状态。按时间回看发言，遇到人名、数字或专业术语，可以对照录音核实。',
    proof: '无需 API Key。想用 AI 校对时，再打开「AI 设置」。',
  },
  {
    id: 'question',
    icon: 'message-square-more',
    shortLabel: '询问 AI',
    title: '问一句，看看答案从哪来',
    description: '接入 DeepSeek 官方接口或 OpenAI 兼容中转后，可以就最近的发言、整场会议或选定的项目资料提问。',
    proof: '展开「资料原文」或「资料摘要」徽标，核对引用片段。',
  },
  {
    id: 'review',
    icon: 'list-checks',
    shortLabel: '会后复盘',
    title: '确认谁来做、什么时候完成',
    description: '启用 AI 后，结合纪要初稿核对决策和待办。编辑保存终稿，点击复盘页顶部的「归档到项目」。',
    proof: '支持导出 Markdown、DOCX 和 JSON。',
  },
  {
    id: 'project',
    icon: 'history',
    shortLabel: '项目接续',
    title: '下次开会，先看上次的遗留事项',
    description: '在「项目资料」查看摘要，从「关联会议」回到原话。下次选择同一项目时，准备页会显示「项目背景与上次遗留」简报。',
    proof: '本地 SQLite FTS5 全文检索，无需部署向量库。',
  },
]

export const scenarios = [
  {
    id: 'release',
    label: '发布评审',
    title: '上次说好先开放多少？',
    description: '进入同一项目，在准备页看上次的决定。需要具体数字时，可以直接询问 AI，再点开引用核实。',
    answer: '首批向 5% 的用户开放。若持续出现录音失败，立即停止灰度发布。',
    source: '资料原文 · 灰度发布验收清单',
    evidence: '“新版本周三先向 5% 的用户开放。若出现持续录音失败，立即停止灰度发布。”',
    steps: ['在「项目资料」找到验收清单', '查看上次会议定下的暂停条件', '把本次调整写进新的会议终稿'],
  },
  {
    id: 'interview',
    label: '客户访谈',
    title: '客户最想先解决什么？',
    description: '把访谈录音导入本机，搜索关键原话。启用 AI 后，可以对整段访谈提问，整理值得跟进的需求。',
    answer: '客户希望按项目查找之前的访谈记录，尤其是试用时提出的问题。',
    source: '会议文字 · 试用回访 · 08:12',
    evidence: '“要是点进项目就能看到之前试用时提的问题，我就不用翻聊天记录了。”',
    steps: ['导入已有的 MP3 或 M4A', '听原声，核对客户的表述', '将确认过的需求归档到客户项目'],
  },
  {
    id: 'weekly',
    label: '项目周会',
    title: '谁来跟进，下次何时确认？',
    description: '对照会议文字校对纪要，确认到期时间和负责人，再把会议归档。下次周会直接从遗留事项开始。',
    answer: '李华负责汇总客服反馈，团队周三下午两点一起确认进展。',
    source: '资料摘要 · 本周进度与分工',
    evidence: '“李华整理客服反馈。团队在周三下午两点核对首批用户的录音情况。”',
    steps: ['核对上次简报里的遗留事项', '复盘时确认分工和日期', '导出 DOCX 与团队分享'],
  },
]

export const trustItems = [
  {
    icon: 'mic',
    title: '录音与识别',
    description: '音频留在本机。安装模型后，实时转写和导入录音都能离线完成。',
  },
  {
    icon: 'message-square-more',
    title: '可选的远程 AI',
    description: '配置并启用后，仅将相关文字与选定资料发往你选择的服务商，可能产生费用。',
  },
  {
    icon: 'activity',
    title: '按需占用内存',
    description: '服务闲置实测低于 100 MB，会中语音进程约 600 MB，浏览器另计。会后空闲时自动释放模型。',
  },
  {
    icon: 'database-backup',
    title: '记录由你备份',
    description: '双击「停止言迹.bat」后备份 data/ 和 models/。自定义模型目录需另行备份。',
  },
]
