import { renderToStaticMarkup, renderToString } from 'react-dom/server'
import { StaticRouter } from 'react-router-dom'
import App from './App'
import { getMetadata } from './content/metadata'

export { paths } from './content/metadata'

export function render(path: string) {
  const { title, canonical, meta, jsonLd } = getMetadata(path)
  const head = renderToStaticMarkup(
    <>
      <title>{title}</title>
      <link rel="canonical" href={canonical} />
      {meta.map(({ attribute, key, content }) => (
        <meta key={key} {...{ [attribute]: key }} content={content} />
      ))}
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: jsonLd }} />
    </>,
  )
  const body = renderToString(<StaticRouter location={path}><App /></StaticRouter>)
  return { head, body }
}
