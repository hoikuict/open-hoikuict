'use strict';
const fontButton = document.getElementById('font-toggle');
fontButton.addEventListener('click', () => {
  const large = document.body.classList.toggle('large');
  fontButton.setAttribute('aria-pressed', String(large));
  fontButton.textContent = large ? '標準の文字に戻す' : '文字を大きく';
});
for (const group of document.querySelectorAll('.states')) {
  group.addEventListener('click', event => {
    const button = event.target.closest('[data-state]');
    if (!button) return;
    for (const item of group.querySelectorAll('[data-state]')) item.setAttribute('aria-pressed', String(item === button));
    for (const panel of group.querySelectorAll('[data-state-panel]')) panel.hidden = panel.dataset.statePanel !== button.dataset.state;
  });
}
const dialog = document.getElementById('image-dialog');
let opener;
for (const link of document.querySelectorAll('.image-link')) link.addEventListener('click', event => {
  event.preventDefault(); opener = link;
  const source = link.querySelector('img'), image = dialog.querySelector('img');
  image.src = source.src; image.alt = source.alt;
  dialog.querySelector('p').textContent = source.alt;
  dialog.showModal(); document.body.classList.add('modal-open');
});
document.getElementById('image-close').addEventListener('click', () => dialog.close());
dialog.addEventListener('close', () => { document.body.classList.remove('modal-open'); opener?.focus(); });
const steps = [...document.querySelectorAll('.manual-step')], toggle = document.getElementById('reading-toggle');
let single = false, position = 0;
function updateSteps() {
  steps.forEach((step, index) => { step.hidden = single && index !== position; });
  document.querySelector('.step-nav').hidden = !single;
  toggle.textContent = single ? 'まとめて読む' : '1つずつ読む'; toggle.setAttribute('aria-pressed', String(single));
  document.getElementById('step-position').textContent = `${position + 1} / ${steps.length}`;
  document.getElementById('previous-step').disabled = position === 0;
  document.getElementById('next-step').disabled = position === steps.length - 1;
}
if (toggle) {
  toggle.addEventListener('click', () => { single = !single; updateSteps(); });
  for (const [id, change] of [['previous-step', -1], ['next-step', 1]]) document.getElementById(id).addEventListener('click', () => {
    position += change; updateSteps(); steps[position].scrollIntoView({block:'start'});
  });
  for (const link of document.querySelectorAll('.contents a')) link.addEventListener('click', () => {
    position = steps.findIndex(step => '#' + step.id === link.getAttribute('href')); if (single) updateSteps();
  });
}

const manualSearch=document.getElementById('manual-search');
if (manualSearch) {
  const terms = {
    'draft.html':'未保存 下書き 別タブ 当日 日付変更 振り返り 却下 取り下げ',
    'guardian-token.html':'キオスク デバイストークン パスワード 保護者端末の監視 登録番号',
    '../updates-20261123/class-kiosk-admin.html':'iPhone Android 通常タブ コード 再登録 QR 登録画面',
    'notifications.html':'確認済みにして消す 確認済みにする 失敗 再試行 未読',
  };
  const cards=[...document.querySelectorAll('[data-manual-card]')];
  const query=()=>{
    const words=manualSearch.value.normalize('NFKC').toLowerCase().trim().split(/\s+/).filter(Boolean);
    let count=0;
    for (const card of cards) {
      const text=(card.textContent+' '+(terms[card.getAttribute('href')]||'')).normalize('NFKC').toLowerCase();
      card.hidden=!words.every(word=>text.includes(word));
      if (!card.hidden) count++;
    }
    for(const group of document.querySelectorAll('.group')) group.hidden=!group.querySelector('.card:not([hidden])');
    document.getElementById('manual-count').textContent=words.length?(count?count+'本の手順が見つかりました。':'該当する手順がありません。短い言葉で探してください。'):'全20本を表示中';
  };
  manualSearch.addEventListener('input',query);
  document.getElementById('clear-search').addEventListener('click',()=>{manualSearch.value='';query();manualSearch.focus();});
  window.addEventListener('pageshow',query);
}
if (toggle) {
  const followSection=()=>{
    const index=steps.findIndex(el=>'#'+el.id===location.hash);
    if(index<0)return;
    position=index;
    if(single){updateSteps();steps[index].scrollIntoView({block:'start'});}
  };
  followSection();
  window.addEventListener('hashchange',followSection);
  document.addEventListener('click',e=>{
    const link=e.target.closest('a[href^="#"]');
    if(!link||!single)return;
    const index=steps.findIndex(el=>'#'+el.id===link.getAttribute('href'));
    if(index>=0){position=index;updateSteps();steps[index].scrollIntoView({block:'start'});}
  });
}
