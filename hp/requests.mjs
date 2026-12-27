// Keep the official site, the application updater and GitHub's public assets separate.
const site = 'https://open.hoikuict.net'
const windows = 'https://github.com/hoikuict/open-hoikuict/releases/latest/download/OpenHoikuICT.exe'
const common = {
  'Cache-Control': 'private, no-store, max-age=0',
  'Referrer-Policy': 'no-referrer',
  'X-Content-Type-Options': 'nosniff',
  'X-Robots-Tag': 'noindex, nofollow, noarchive',
  'Cross-Origin-Resource-Policy': 'same-origin',
}

function deny(status = 403) {
  const message = status === 403
    ? '公式サイトのダウンロードページを通常のブラウザーで開き、ダウンロードボタンを押してください。\nhttps://open.hoikuict.net/download/'
    : 'Not found'
  return new Response(message, {status, headers:{...common, 'Content-Type':'text/plain; charset=utf-8'}})
}

function browserRequest(request) {
  const headers = request.headers
  const ua = headers.get('user-agent') || ''
  const cf = request.cf || {}
  const bot = cf.botManagement
  if (bot?.verifiedBot || cf.verifiedBotCategory || (bot?.score > 0 && bot.score < 30)) return false
  if (!/^Mozilla\/5\.0\b/i.test(ua) || !/(?:AppleWebKit|Gecko)\//i.test(ua)) return false
  if (/bot\b|crawler|spider|headless|preview|python-requests|curl\/|wget\/|scrapy|lighthouse|selenium|playwright|puppeteer/i.test(ua)) return false
  if (['purpose', 'sec-purpose', 'x-purpose', 'x-moz'].some(name =>
    /prefetch|prerender|preview/i.test(headers.get(name) || ''))) return false
  const referrer = headers.get('referer')
  if (referrer && !referrer.startsWith(site + '/')) return false
  return headers.get('sec-fetch-site') === 'same-origin'
}

function check(request, path, method) {
  const url = new URL(request.url)
  if (url.origin !== site || url.pathname !== path || url.search) return deny(404)
  if (request.method !== method) return deny(405)
  if (!browserRequest(request)) return deny()
  return null
}

// Only this exact path and successful status count as a download click.
// Never proxy release bytes, accept a user-supplied target, or cache a redirect.
export function download({request}) {
  const refused = check(request, '/get/windows', 'GET')
  if (refused) return refused
  const h = request.headers
  if (h.get('sec-fetch-mode') !== 'navigate' || h.get('sec-fetch-dest') !== 'document'
      || h.get('sec-fetch-user') !== '?1') return deny()
  return new Response(null, {status:302, headers:{...common, Location:windows}})
}

// The one-pixel response also works on the read-only manuals with connect-src 'none'.
export function visitor({request}) {
  const refused = check(request, '/hp-events/visitor', 'GET')
  if (refused) return refused
  if (request.headers.get('sec-fetch-dest') !== 'image') return deny()
  const pixel = Uint8Array.from(atob('R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7'), c => c.charCodeAt(0))
  return new Response(pixel, {headers:{...common, 'Content-Type':'image/gif'}})
}

export function guide({request}) {
  const refused = check(request, '/hp-events/guide', 'POST')
  if (refused) return refused
  const h = request.headers
  if (h.get('origin') !== site || h.get('sec-fetch-dest') !== 'empty'
      || h.get('sec-fetch-mode') !== 'same-origin' || Number(h.get('content-length')) > 0) return deny()
  return new Response(null, {status:204, headers:common})
}
