(() => {
  'use strict';
  // The URL carries the search and row anchor. Only the row's screen position
  // needs to cross a navigation, never the search term or the note itself.
  const key = 'meeting-list-position';
  document.addEventListener('click', event => {
    const row = event.target.closest('a[id^="meeting-note-"]');
    if (!row || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const position = { id: row.id, top: row.getBoundingClientRect().top, at: Date.now() };
    history.replaceState({ ...history.state, meetingRow: position }, '');
    try { sessionStorage.setItem(key, JSON.stringify(position)); } catch { /* Anchor still works. */ }
  });

  window.addEventListener('pageshow', () => {
    let position = history.state?.meetingRow;
    if (!position && /^#meeting-note-\d+$/.test(location.hash)) {
      const id = location.hash.slice(1);
      let pending;
      try {
        pending = JSON.parse(sessionStorage.getItem(key));
        sessionStorage.removeItem(key);
      } catch { /* Center the matching result if storage is unavailable. */ }
      position = pending?.id === id && Date.now() - pending.at < 30 * 60 * 1000 ? pending : { id };
    }
    if (!position) return;
    // Wait for native history scrolling and fragment navigation to finish.
    requestAnimationFrame(() => {
      const row = document.getElementById(position.id);
      if (!row) return; // An edit may have removed it from the filtered list.
      const box = row.getBoundingClientRect();
      const header = Math.max(document.querySelector('.sb-viewbar')?.offsetHeight || 0,
        document.querySelector('header.sticky')?.offsetHeight || 0);
      const top = position.top >= header && position.top + box.height <= innerHeight
        ? position.top : Math.max(header, (innerHeight - box.height) / 2);
      row.focus({ preventScroll: true });
      window.scrollBy({ top: box.top - top, behavior: 'instant' });
    });
  });
})();
