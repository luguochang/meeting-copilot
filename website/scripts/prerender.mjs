import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { paths, render } from '../dist-ssr/entry-server.js'

const { version } = JSON.parse(await readFile('package.json', 'utf8'))
const template = await readFile('dist/index.html', 'utf8')
const sitemap = await readFile('dist/sitemap.xml', 'utf8')
const llms = await readFile('dist/llms.txt', 'utf8')
const titles = new Set()
const descriptions = new Set()
const urls = [...sitemap.matchAll(/<loc>([^<]+)<\/loc>/g)].map(match => match[1])
assert.deepEqual(urls.sort(), paths.map(path => 'https://talktrace.codexai.club' + path).sort())

for (const path of paths) {
  const { head, body } = render(path)
  const html = template
    .replace('</head>', () => head + '</head>')
    .replace('<div id="root"></div>', () => `<div id="root" data-route="${path}">${body}</div>`)

  const url = 'https://talktrace.codexai.club' + path
  const title = html.match(/<title>([^<]+)<\/title>/)?.[1]
  assert.ok(title && !titles.has(title), `Missing or duplicate title for ${path}`)
  titles.add(title)
  const description = html.match(/<meta name="description" content="([^"]+)"/)?.[1]
  assert.ok(description?.includes('v' + version) && !descriptions.has(description), `Invalid description for ${path}`)
  descriptions.add(description)
  assert.ok(html.includes(`property="og:title" content="${title}"`))
  assert.ok(html.includes(`property="og:description" content="${description}"`))
  const schema = JSON.parse(html.match(/<script type="application\/ld\+json">(.+?)<\/script>/)?.[1])
  assert.equal(schema.url, url)
  assert.equal(html.match(/rel="canonical"/g)?.length, 1)
  assert.ok(html.includes(`rel="canonical" href="${url}"`))
  assert.ok(html.includes(`property="og:url" content="${url}"`))
  assert.ok(llms.includes(`(${url})`), `Missing ${path} in llms.txt`)
  assert.match(html, /<div id="root"[^>]*>[\s\S]*<main\b[\s\S]*<h1\b[^>]*>.+?<\/h1>/)
  assert.equal(html.match(/<h1\b/g)?.length, 1)
  const dir = path === '/' ? 'dist' : 'dist' + path
  await mkdir(dir, { recursive: true })
  await writeFile(dir + '/index.html', html)
  console.log(`Prerendered ${path} · ${title}`)
}
