'use strict';
(() => {
  function showResult(image) {
    if (!(image instanceof HTMLImageElement) || !image.matches('[data-timeline-photo]') || !image.complete) return;
    const fallback = image.closest('.timeline-photo')?.querySelector('[data-timeline-photo-error]');
    if (!fallback) return;
    const failed = !image.naturalWidth;
    image.hidden = failed;
    fallback.hidden = !failed;
  }
  // Capture image events, including images inserted by HTMX or kiosk rendering.
  document.addEventListener('error', event => showResult(event.target), true);
  document.addEventListener('load', event => showResult(event.target), true);
  const scan = () => document.querySelectorAll('img[data-timeline-photo]').forEach(showResult);
  document.addEventListener('htmx:afterSwap', scan);
  scan();
})();
