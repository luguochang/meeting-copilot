import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const read = name => readFileSync(new URL('../' + name, import.meta.url), 'utf8')
const { version } = JSON.parse(read('package.json'))
const lock = JSON.parse(read('package-lock.json'))
assert.equal(lock.version, version)
assert.equal(lock.packages[''].version, version)
const latestEntry = read('src/content/changelog.ts').match(/version: '([^']+)'/)
assert.equal(latestEntry?.[1], version, 'Latest changelog entry must match package.json')
const metadata = read('index.html').match(/Talktrace v\d+\.\d+\.\d+/g) ?? []
assert.ok(metadata.length >= 3 && metadata.every(label => label === 'Talktrace v' + version), 'Stale static site metadata')
const manifest = read('public/latest.json')
assert.equal(manifest, read('public/releases/latest.json'), 'Public release manifests differ')

const release = JSON.parse(manifest)
assert.equal(release.version, version)
assert.equal(release.status, 'public')
const targets = release.platforms.filter(p => p.id === 'windows-x64')
assert.equal(targets.length, 1)
const [win] = targets
assert.equal(win.availability, 'public')
assert.equal(win.url, `https://github.com/luguochang/meeting-copilot/releases/download/v${version}/talktrace-web-v${version}-win-x64.zip`)
assert.equal(win.sha256Url, win.url + '.sha256')
assert.match(win.sha256, /^[0-9a-f]{64}$/)
assert.ok(Number.isSafeInteger(win.sizeBytes) && win.sizeBytes > 0)

const windows = read('public/install.ps1')
assert.ok(windows.includes(`$version = '${version}'`))
assert.ok(windows.includes(`$expected = '${win.sha256}'`))
assert.ok(windows.includes(`$expectedBytes = ${win.sizeBytes}`))
assert.ok(read('public/install.sh').includes(`local version='v${version}'`))

const images = [...read('src/components/ProductPreview.tsx').matchAll(/image: '(\/product\/[^']+\.webp)'/g)]
assert.equal(new Set(images.map(([, image]) => image)).size, 5)
for (const [, image] of images) {
  const data = readFileSync(new URL('../public' + image, import.meta.url))
  assert.equal(data.toString('ascii', 8, 12), 'WEBP', image)
}
console.log(`Validated Talktrace v${version} manifests, installer pins and ${images.length} WebP previews.`)
