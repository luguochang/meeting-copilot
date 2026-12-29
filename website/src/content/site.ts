import { version } from '../../package.json'

export type SiteLink = {
  label: string
  href: string
}

const configuredTrialUrl = import.meta.env.VITE_TRIAL_URL?.trim()
const windowsDownloadUrl = `https://github.com/luguochang/meeting-copilot/releases/download/v${version}/talktrace-web-v${version}-win-x64.zip`

export const site = {
  name: 'Talktrace',
  chineseName: '言迹',
  publicUrl: 'https://talktrace.codexai.club/',
  version,
  stage: `Windows v${version} · 便携公开版`,
  description: `言迹 Talktrace v${version} · 麦克风和电脑声音分开录制，在本机免费转写中文。接入自己的 AI，会中随时提问，会后整理纪要和待办。`,
  windowsDownloadUrl,
  windowsChecksumUrl: windowsDownloadUrl + '.sha256',
  trialUrl: configuredTrialUrl || 'https://github.com/luguochang/meeting-copilot/issues',
  trialLabel: '提交反馈',
  demoUrl: import.meta.env.VITE_DEMO_URL || '/#product-preview',
  navigation: [
    { label: '产品预览', href: '/#product-preview' },
    { label: '使用流程', href: '/#workflow' },
    { label: '使用场景', href: '/#scenarios' },
    { label: '使用指南', href: '/docs' },
    { label: '更新日志', href: '/changelog' },
  ] satisfies SiteLink[],
  externalLinks: {
    repository: 'https://github.com/luguochang/meeting-copilot',
    blog: 'https://blog.csdn.net/luguochang',
  },
  friendLinks: [
    { label: 'CODEX AI 首页', href: 'https://home.codexai.club/' },
    { label: 'AI 赞助商', href: 'https://codexai.club/' },
    { label: 'AI 会员', href: 'https://wzyp.cn/shop/codexai' },
  ] satisfies SiteLink[],
}

export const scenarios = [
  {
    id: 'release', label: '发布评审',
    title: '上次定的试用范围是多少？',
    description: '不用翻群聊。会前选中同一项目，就能找回上次定的开放范围和暂停条件。',
    answer: '周三先向 5% 的用户开放。若持续出现录音失败，立即暂停发布。',
    source: '发布评审 · 会议原文 12:06',
    evidence: '“周三先给百分之五的用户用。要是一直录不上音，就先停下来。”',
  },
  {
    id: 'request', label: '需求讨论',
    title: '客户想先解决哪个问题？',
    description: '把访谈录音导入言迹，选中客户项目。讨论优先级时，点开引用听听客户当时怎么说。',
    answer: '先让团队能按项目找回历史访谈，尤其是试用期间反馈的问题。',
    source: '试用回访 · 会议原文 08:12',
    evidence: '“要是点进项目就能看到之前试用时提的问题，我就不用翻聊天记录了。”',
  },
  {
    id: 'review', label: '复盘同步',
    title: '谁负责跟进，什么时候确认？',
    description: '把复盘中的负责人和时间整理成待办。下一次见面，先核对还没完成的事项。',
    answer: '李华汇总客服反馈，周三下午两点一起核对首批用户的录音情况。',
    source: '项目复盘 · 会议原文 23:18',
    evidence: '“李华整理一下客服那边的反馈，周三下午两点我们一起看首批录音情况。”',
  },
]
