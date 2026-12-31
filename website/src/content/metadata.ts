import { guidePath, guideTitle, recordingSteps } from './recording'
import { site } from './site'

const pages: Record<string, { title: string; description: string }> = {
  '/': {
    title: `言迹 Talktrace v${site.version} · 免费本地 AI 会议助手`,
    description: site.description,
  },
  '/docs': {
    title: `使用指南 · 言迹 Talktrace v${site.version}`,
    description: `言迹 v${site.version} 使用指南。了解如何安装语音模型、共享电脑声音、分别回放两路录音，以及使用实时副驾、笔记和项目资料库。`,
  },
  '/changelog': {
    title: `更新日志 · 言迹 Talktrace v${site.version}`,
    description: `查看言迹 Talktrace v${site.version} 的分轨录音、实时转写和回放更新，以及历次版本变化。`,
  },
  [guidePath]: {
    title: guideTitle + '｜言迹 Talktrace',
    description: `用言迹 Talktrace v${site.version} 在 Windows 同时录麦克风和电脑声音。按步骤共享系统音频、检查两条音量条、试录并分别回放，在本机免费转写中文。`,
  },
}

export const paths = Object.keys(pages)

export function getMetadata(pathname: string) {
  const path = pathname.replace(/\/+$/, '') || '/'
  const { title, description } = pages[path] ?? {
    title: '页面未找到 · 言迹 Talktrace',
    description: site.description,
  }
  const canonical = new URL(path, site.publicUrl).href
  const fields = {
    description,
    'og:type': path === guidePath ? 'article' : 'website',
    'og:url': canonical,
    'og:title': title,
    'og:description': description,
    'twitter:title': title,
    'twitter:description': description,
  }
  const meta = Object.entries(fields).map(([key, content]) => ({
    attribute: key.startsWith('og:') ? 'property' : 'name', key, content,
  }))
  const common = { '@context': 'https://schema.org', url: canonical, description, inLanguage: 'zh-CN' }
  let schema: Record<string, unknown>
  if (path === '/') {
    schema = {
      ...common, '@type': 'SoftwareApplication', name: '言迹 Talktrace',
      operatingSystem: 'Windows 10/11 x64', applicationCategory: 'BusinessApplication',
      softwareVersion: site.version, downloadUrl: site.windowsDownloadUrl,
      isAccessibleForFree: true,
    }
  } else if (path === guidePath) {
    schema = {
      ...common, '@type': 'HowTo', name: guideTitle,
      step: recordingSteps.map(({ id, name, text }) => ({
        '@type': 'HowToStep', url: canonical + '#' + id, name, text,
      })),
    }
  } else {
    schema = { ...common, '@type': path === '/docs' ? 'TechArticle' : 'WebPage', name: title }
  }
  return { title, canonical, meta, jsonLd: JSON.stringify(schema).replaceAll('<', '\\u003c') }
}
