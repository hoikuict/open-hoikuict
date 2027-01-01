(() => {
  // The checks page also opens this list in the same document to preserve drafts.
  const back = document.querySelector('[data-checks-return]');
  if (back && history.state?.checks?.query) {
    const state = history.state.checks;
    const query = new URLSearchParams(state.query);
    back.href = '/attendance-checks/?' + query;
    // A reload on a roster URL leaves this standalone page in the former
    // list's same-document history group. It has no board to swap into.
    window.addEventListener('popstate', event => {
      if (event.state?.checks) location.reload();
    });
    // After a full reload, return to the original list history entry even if
    // several roster filters were applied. Standalone roster links stay normal.
    if (state.rosterDepth > 0 && state.rosterDepth < history.length) {
      back.addEventListener('click', event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
        event.preventDefault();
        history.go(-state.rosterDepth);
      });
    }
  }
  document.addEventListener('click', event => {
    const dialog = document.getElementById('roster-detail');
    const name = event.target.closest('#checks-roster .name-button');
    if (!name || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    document.getElementById('roster-detail-name').textContent = name.dataset.name;
    dialog.querySelectorAll('[data-detail]').forEach(element => { element.textContent = name.dataset[element.dataset.detail]; });
    dialog.querySelector('[data-detail-link=checks]').href = name.href;
    dialog.querySelector('[data-detail-link=contact]').href = name.dataset.contactUrl;
    dialog.querySelector('[data-detail-link=records]').href = `/children/${name.dataset.childId}/records`;
    const memo = dialog.querySelector('[data-detail-link=memo]');
    if (memo) memo.href = `/children/${name.dataset.childId}/records/new`;
    dialog.showModal();
  });
})();
