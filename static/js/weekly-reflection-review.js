'use strict';
(() => {
  const dialog=document.querySelector('#reflection-action-confirm');if(!dialog)return;
  let confirmed=false,pending;
  document.addEventListener('submit',event=>{
    if(confirmed)return;
    const button=event.submitter,action=button?.value;
    if(button?.name!=='action'||!['withdraw','revise'].includes(action))return;
    event.preventDefault();pending={form:event.target,button};
    dialog.querySelector('p').textContent=action==='revise'?'承認済みの反省を履歴に残し、修正を始めます。修正後はもう一度承認を依頼します。':'反省の承認依頼を取り下げて、入力へ戻りますか？ 保存した文章は残ります。';
    dialog.showModal();dialog.querySelector('[data-confirm=no]').focus();
  });
  dialog.querySelector('[data-confirm=no]').addEventListener('click',()=>{dialog.close();pending=null;});
  dialog.querySelector('[data-confirm=yes]').addEventListener('click',()=>{dialog.close();if(pending){confirmed=true;pending.form.requestSubmit(pending.button);}});
})();
