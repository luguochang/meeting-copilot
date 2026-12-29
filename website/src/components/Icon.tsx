import {
  ArrowRight, AudioLines, Check, Copy, Download, ExternalLink, FileSearch,
  Home, ListChecks, MessageCircleQuestion, Menu, X, type LucideProps,
} from 'lucide-react'

const icons = {
  'arrow-right': ArrowRight, 'audio-lines': AudioLines, check: Check,
  question: MessageCircleQuestion, copy: Copy, download: Download, 'external-link': ExternalLink,
  'file-search': FileSearch, home: Home, 'list-checks': ListChecks, menu: Menu, x: X,
}

export function Icon({ name, ...props }: LucideProps & { name: keyof typeof icons }) {
  const Glyph = icons[name]
  return <Glyph aria-hidden="true" {...props} />
}
