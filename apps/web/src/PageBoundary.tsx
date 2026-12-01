import { Component, type ReactNode } from 'react'
import { Link } from 'react-router-dom'

/**
 * 单页兜底。
 *
 * 某个页面拿到不像预期形状的数据（比如接口回了空对象）时，React 会把整棵树卸载成白屏，
 * 连导航都点不了。这里只换掉内容区：壳还在，能换页，也能看到原始报错去对照后端日志。
 * 不吞错误、不猜原因，错误原文照旧显示。
 */
export default class PageBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  render() {
    if (!this.state.error) return this.props.children
    return <div className="page">
      <div className="panel page-crash">
        <h2>这个页面没能加载出来</h2>
        <p>左边的导航和其它页面还能用。下面是原始报错，便于和后端日志对照；数据修好后点「重新加载页面」即可。</p>
        <pre>{String(this.state.error?.message || this.state.error)}</pre>
        <div className="pf-row">
          <button className="primary-button" onClick={() => window.location.reload()}>重新加载页面</button>
          <Link className="outline-button" to="/">回工作台首页</Link>
        </div>
      </div>
    </div>
  }
}
