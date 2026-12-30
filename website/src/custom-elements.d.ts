import type { DetailedHTMLProps, HTMLAttributes } from 'react'

interface CodexaiCreatorBarProps
  extends DetailedHTMLProps<HTMLAttributes<HTMLElement>, HTMLElement> {
  mode?: 'footer' | 'pill' | 'card'
  theme?: 'light' | 'dark' | 'auto'
  current?: string
  'asset-base'?: string
}

declare module 'react' {
  namespace JSX {
    interface IntrinsicElements {
      'codexai-creator-bar': CodexaiCreatorBarProps
    }
  }
}

export {}
