// A print-only snapshot: never modifies the live editor or saves the note.
export function installMeetingPrint({ getTitle, getBody }) {
  let paper = null;
  function prepare() {
    const source = getBody();
    if (!source) return false;
    const body = source.cloneNode(true);
    body.querySelectorAll('.meeting-column-resizers, .ql-cursors, .ql-tooltip, .yjs-cursor').forEach(node => node.remove());
    for (const node of [body, ...body.querySelectorAll('*')]) {
      for (const attribute of ['id', 'contenteditable', 'tabindex', 'data-placeholder', 'autofocus']) node.removeAttribute(attribute);
      node.classList.remove('ql-blank', 'is-size-selected', 'active-cell');
    }
    body.classList.add('meeting-print-body');
    const next = document.createElement('section');
    next.className = 'meeting-print-document';
    next.setAttribute('aria-hidden', 'true');
    const title = document.createElement('h1');
    title.className = 'meeting-print-heading';
    title.textContent = getTitle();
    const content = document.createElement('div');
    content.className = 'meeting-editor ql-snow';
    content.append(body);
    next.append(title, content);
    if (paper) paper.replaceWith(next);
    else document.body.append(next);
    paper = next;
    document.body.classList.add('meeting-print-ready');
    return true;
  }
  window.addEventListener('beforeprint', prepare);
  // Safari may fire afterprint before its dialog closes. Keep the hidden
  // snapshot until the next print instead of removing pages still being used.
  return { prepare };
}
