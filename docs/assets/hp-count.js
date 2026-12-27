'use strict'
;(() => {
  if (location.origin !== 'https://open.hoikuict.net' || window.top !== window.self) return
  if (navigator.globalPrivacyControl || navigator.doNotTrack === '1') return

  // Store only the last counted calendar day. No persistent ID is sent or created.
  const key = 'open-hoikuict:visit-jst'
  async function countToday() {
    const day = new Date(Date.now() + 9 * 3600000).toISOString().slice(0, 10)
    try {
      if (localStorage.getItem(key) === day) return
      localStorage.setItem(key, day)
    } catch {
      // Without a local day marker, page views cannot be deduplicated.
      return
    }
    const image = new Image()
    image.referrerPolicy = 'no-referrer'
    image.onerror = () => {
      try {
        if (localStorage.getItem(key) === day) localStorage.removeItem(key)
      } catch { /* Storage can be disabled while a page is open. */ }
    }
    image.src = '/hp-events/visitor'
  }
  function whenVisible() {
    if (document.visibilityState !== 'visible' || document.prerendering) return
    if (navigator.locks) navigator.locks.request(key, countToday).catch(() => {})
    else countToday()
  }
  document.addEventListener('visibilitychange', whenVisible)
  document.addEventListener('prerenderingchange', whenVisible)
  window.addEventListener('pageshow', whenVisible)
  whenVisible()

  // Only the three homepage links to the guide. EXE navigation is counted at the edge.
  function guideClick(event) {
    if (!event.isTrusted || event.defaultPrevented || event.button > 1) return
    if (!event.target.closest('.home a[href="download/"]')) return
    fetch('/hp-events/guide', {
      method: 'POST', mode: 'same-origin', credentials: 'omit',
      referrerPolicy: 'no-referrer', keepalive: true,
    }).catch(() => {})
  }
  window.addEventListener('click', guideClick)
  window.addEventListener('auxclick', guideClick)
})()
