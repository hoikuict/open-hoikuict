'use strict';
(() => {
  const $ = q => document.querySelector(q);
  const $$ = q => Array.from(document.querySelectorAll(q));
  function menu(show) {
    $('.menu').setAttribute('aria-expanded', String(show));
    $('.menu').setAttribute('aria-label', show ? 'メニューを閉じる' : 'メニューを開く');
    $('#nav').classList.toggle('open',show);
  }
  $('.menu').onclick = () => menu(!$('#nav').classList.contains('open'));
  $('#nav').onclick = () => menu(false);
  $('.bar a[href="#install"]')?.addEventListener('click', () => menu(false));
  document.addEventListener('keydown',e => {
    if (e.key === 'Escape' && $('#nav').classList.contains('open')) {
      menu(false);
      $('.menu').focus();
    }
  });
  const verdicts = {
    keep:'見送りました。準備済みの85個をそのままにします。',
    apply:'85個から84個に。早迎えの1人分を減らしました。',
    again:$('#result').textContent
  };
  function decide(value) {
    $('#qty').textContent = value === 'apply' ? '84' : '85';
    $('#result').textContent = verdicts[value];
    $$('[data-snack]').forEach(b => b.hidden = (value === 'again') === (b.dataset.snack === 'again'));
    $('#snack button:not([hidden])').focus({preventScroll:true});
  }
  $$('[data-snack]').forEach(b => b.onclick = () => decide(b.dataset.snack));

  const cases = [
    ['給食室・事務　｜　昼食の準備','「今日、見学の保護者がもう1人来ます」',
      '給食管理オプションでは、登園した子ども、予約した職員、行事の保護者や学生を集計。給食室で内訳を見ながら参加者の人数を変更できます。保護者を2人から3人に増やしてみてください。',
      '<h4>昼食の準備数　<small>確定前の例</small></h4><div class="data">子ども　88人　　職員　15人<br>学生　　 1人</div><div class="row"><label>保護者<input type="number" min="0" max="99" id="family" value="2" required>人</label><output id="count" for="family">計106食</output></div><p id="problem" role="alert"></p><button class="demo-action" id="add">保護者を1人増やす</button>'],
    ['連絡タイムライン　｜　園内の引き継ぎ','「見つかりました！」まで、同じ投稿に。',
      '忘れ物の写真を添えて、職員にひと声。返信が元の投稿にまとまるので、遅番の先生も続きから読めます。あとでキーワードから探すこともできます。',
      '<h4>職員の連絡　<small>すべて架空の内容です</small></h4><div class="data"><b>早番　8:15</b>玄関に黄色い帽子がありました。<img src="assets/home/yellow-hat.jpg" loading="lazy" width="180" height="135" alt="玄関のベンチに置かれた黄色の帽子" style="display:block;margin-top:9px;border-radius:10px;max-width:100%;height:auto"></div><div hidden id="detail" class="data"><b>↳　すみれ組　8:40</b>持ち主が見つかりました。お返ししました！</div>','返信を読む（1件）','返信を閉じる'],
    ['0〜2歳児の個人月案　｜　育ちを振り返る','先月の「できた」を、今月の計画に。',
      '前の3か月の記録を見ながら、その子の育ちに合う言葉を考えます。年齢・月・記入欄に合った文例を探して、書きかけの文章に追記できます。',
      '<h4>個人月案　<small>1歳児・あおちゃん</small></h4><div class="data"><b>先月の姿</b>靴下を自分で引っ張って脱ごうとした。</div><label>生活・健康<textarea maxlength="220" rows="3" id="plan">身の回りのことに興味を持つ。</textarea></label><p id="problem" role="alert"></p><button class="demo-action" id="suggest" aria-expanded="false" aria-controls="options">文例を探す</button><div class="options" id="options" hidden><label>過去の原文　<small>体験用の例</small><input type="search" placeholder="例　靴下" aria-label="文例を検索" id="keyword"></label><div id="suggestions"></div></div>'],
    ['議事録とカレンダー　｜　次の担当者へ','「去年、なぜ受付を2つにしたんだっけ？」',
      '職員で一緒に書いた議事録の大切な部分に印をつけて、行事と関連付けます。次の年、同じ行事の予定を開くと、決めた理由まで読み返せます。',
      '<h4>カレンダー　<small>12月の予定</small></h4><div class="data"><b>生活発表会</b>9:00〜11:30　ホール<br>受付は2か所に設置</div><div hidden id="detail" class="data"><b>前年の議事録から</b>開場時に玄関が混雑。次回は乳児・幼児で受付を分ける。</div>','前年の議事録を開く','予定に戻る'],
    ['日次連絡と出欠確認　｜　遅番への引き継ぎ','お迎えは何時？　今日は誰が来る？',
      '朝は欠席の連絡と登園の記録を確認。夕方には、ご家庭から届いたお迎えの変更を職員同士で確認できます。',
      '<h4>すみれ組　<small>あおちゃん</small></h4><div class="data"><b>8:30　登園</b>朝の予定　16:00　お父さん</div><div hidden id="detail" class="data"><b>14:35　ご家庭からの連絡</b>今日は14:50に母が迎えに行きます。</div>','変更の連絡を読む','連絡を閉じる']
  ];
  const panel = $('#example');
  function show(index) {
    $$('[data-case]').forEach(button => button.setAttribute('aria-pressed',String(Number(button.dataset.case) === index)));
    const [role,question,answer,markup,open,close] = cases[index];
    $('#role').textContent = role;
    $('#question').textContent = question;
    $('#answer').textContent = answer;
    const [route, action] = [
      ['/private/lunch/kitchen?service=lunch','園長で給食室を試す'],
      ['/staff-rooms/','連絡タイムラインを試す'],
      ['/plans/','指導計画を試す'],
      ['/meeting-notes/','議事録を試す'],
      ['/daily-contacts/','日次連絡を試す']
    ][index];
    $('#way').href = 'https://demo.hoikuict.net/staff/login?redirect=' + encodeURIComponent(route);
    $('#way').textContent = action + ' ↗';
    $('#second-meal').hidden = index !== 0;
    panel.innerHTML = markup;
    if(index === 0) {
      const field = $('#family');
      const button = $('#add');
      function update() {
        const ok = field.validity.valid;
        const count = field.valueAsNumber;
        $('#problem').textContent = ok ? '' : '保護者の人数を0〜99の整数で入力してください。';
        field.setAttribute('aria-invalid',String(!ok));
        $('#count').textContent = ok ? '計' + (104 + count) + '食' : '計算待ち';
        button.textContent = !ok || count === 99 ? '最初の2人に戻す' : '保護者を1人増やす';
      }
      field.oninput = update;
      button.onclick = () => {
        field.value = field.validity.valid && field.valueAsNumber < 99 ? field.valueAsNumber + 1 : 2;
        update();
      };

    } else if(index === 2) {
      const plan = $('#plan');


      const list = ['自分でやってみる喜びを味わう。', '靴下の端をつまみ、自分で脱ごうとする。', '身近な大人に手伝ってもらいながら、衣服の着脱に親しむ。'];
      const toggle = visible => {
        $('#options').hidden = !visible;
        $('#suggest').setAttribute('aria-expanded',String(visible));
        $('#suggest').textContent = visible ? '文例を閉じる' : '文例を探す';
      };
      const suggest = () => {
        const terms = $('#keyword').value.trim().normalize('NFKC').split(/\s+/);
        const container = $('#suggestions');
        container.replaceChildren();
        list.filter(row => terms.every(term=>row.includes(term))).forEach(row => {
          const button = document.createElement('button');
          button.textContent = row;
          button.onclick = () => appendText(row);
          container.append(button);
        });
        if(!container.childElementCount) container.textContent = '候補がありません。別の言葉で探してみましょう。';
      };
      $('#suggest').onclick = () => {
        toggle($('#options').hidden);
        suggest();
        if(!$('#options').hidden) $('#keyword').focus({preventScroll:true});
      };
      $('#keyword').oninput = suggest;
      function appendText(sample) {
        const next = plan.value + (plan.value ? '\n' : '') + sample;
        if(next.length > plan.maxLength) {
          $('#problem').textContent = '220文字に収まるように本文を調整してください。';
        } else {
          plan.value = next;
          toggle(false);
          $('#problem').textContent = '';
        }
        plan.focus({preventScroll:true});
      };
    } else {
      const button = document.createElement('button');
      button.className = 'demo-action';
      button.textContent = open;
      button.setAttribute('aria-expanded','false');
      button.setAttribute('aria-controls','detail');
      panel.append(button);
      button.onclick = () => {
        const detail = $('#detail');
        detail.hidden = !detail.hidden;
        button.textContent = detail.hidden ? open : close;
        button.setAttribute('aria-expanded',String(!detail.hidden));
      };
    }
  }
  $$('[data-case]').forEach(button => button.onclick = () => show(Number(button.dataset.case)));
  $$('[data-jump]').forEach(button => button.onclick = () => {
    const tab = $('#scenes [data-case="' + button.dataset.jump + '"]');
    tab.click();
    tab.focus({preventScroll:true});
    $('#scenes').scrollIntoView();
  });
  show(2);

  $('#search').oninput = () => {
    const q = $('#search').value.trim().normalize('NFKC').toLowerCase();
    let n = 0;
    $$('.links a').forEach(a => {
      const terms = a.textContent + ' ' + (a.dataset.keywords || '');
      a.hidden = !terms.normalize('NFKC').toLowerCase().includes(q);
      if(!a.hidden) n++;
    });
    $$('.links>div').forEach(div => div.hidden = !div.querySelector('a:not([hidden])'));
    $('#found').textContent = !q ? '' : n ? n+'件のガイドが見つかりました。' : '見つかりませんでした。別の言葉を試してください。';
  };
  $('#theme').onclick = () => {
    const dark = document.body.classList.toggle('dark');
    $('#theme').textContent = dark ? 'ライトモードに戻す' : 'ダークモード';
    $('#theme').setAttribute('aria-pressed',String(dark));
  };
  $('#read').onclick = () => $('#comics').showModal();
  $('#comics button').onclick = () => $('#comics').close();
})();
