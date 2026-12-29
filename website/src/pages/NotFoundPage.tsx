import { Link } from 'react-router-dom'
import { Icon } from '../components/Icon'

export function NotFoundPage() {
  return (
    <main className="not-found" id="main-content">
      <div>
        <span className="eyebrow">404</span>
        <h1>找不到这个页面</h1>
        <p>地址可能已变更，回到首页继续了解言迹 Talktrace。</p>
        <Link className="button button--primary" to="/">
          <Icon name="home" size={18} /> 返回首页
        </Link>
      </div>
    </main>
  )
}
