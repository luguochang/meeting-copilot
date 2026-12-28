import { Link } from 'react-router-dom'

type BrandProps = { inverse?: boolean; compact?: boolean; onClick?: () => void }

export function Brand({ inverse, compact, onClick }: BrandProps) {
  return (
    <Link className="brand" to="/" aria-label="言迹 Talktrace 首页" onClick={onClick}>
      <img src={inverse ? '/brand/talktrace-mark-white.svg' : '/brand/talktrace-mark.svg'} alt="" width="36" height="36" />
      <strong>言迹</strong>
      {!compact && <small>AI 会议助手</small>}
    </Link>
  )
}
