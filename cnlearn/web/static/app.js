// Chinese Learning dashboard: audio playback, shadowing loops, self-recording, step timers.
(() => {
  const LANG = document.documentElement.lang, EN = LANG !== 'ru';
  const T = (ru, en) => (LANG === 'ru' ? ru : LANG === 'zh' ? ((window.ZH || {})[en] || en) : en);
  const player = new Audio();
  player.preservesPitch = true;
  let current = null;      // button currently playing
  let loopCancel = null;

  function stopAll() {
    player.pause();
    if (current) current.classList.remove('playing');
    current = null;
    if (loopCancel) { loopCancel(); loopCancel = null; }
  }

  function play(url, rate = 1, btn = null) {
    return new Promise((resolve) => {
      player.pause();
      if (current) current.classList.remove('playing');
      player.src = url;
      player.playbackRate = rate;
      current = btn;
      if (btn) btn.classList.add('playing');
      player.onended = () => { if (btn) btn.classList.remove('playing'); resolve(true); };
      player.onerror = () => { if (btn) btn.classList.remove('playing'); resolve(false); };
      player.play().catch(() => resolve(false));
    });
  }

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // ---- step timers: count visible seconds while a step is open -------------
  const timers = {};
  let lastTick = Date.now();
  setInterval(() => {
    const now = Date.now();
    const dt = (now - lastTick) / 1000;
    lastTick = now;
    if (document.hidden || dt > 5) return;          // tab hidden or computer slept
    document.querySelectorAll('details.step[open]').forEach((d) => {
      timers[d.dataset.step] = (timers[d.dataset.step] || 0) + dt;
    });
  }, 1000);

  const attemptEl = document.querySelector('[data-attempt]');
  const attemptId = attemptEl ? attemptEl.dataset.attempt : null;

  async function post(url, data) {
    const fd = new FormData();
    Object.entries(data || {}).forEach(([k, v]) => fd.append(k, v));
    const r = await fetch(url, { method: 'POST', body: fd });
    return r.ok;
  }

  function logOrder(task, kind, ok) {
    if (attemptId) post('/api/ordercheck', { attempt_id: attemptId, topic: task.closest('.order').dataset.topic, kind, item: task.dataset.item, ok });
  }

  document.addEventListener('click', async (e) => {
    const t = e.target.closest('button, a');
    if (!t) return;

    // play buttons inside a clip / shadow item
    if (t.classList.contains('play') || t.classList.contains('play-one')) {
      e.preventDefault();
      const host = t.closest('[data-audio]') || t;
      const url = t.dataset.audio || host.dataset.audio;
      if (!url) return;
      if (current === t && !player.paused) { stopAll(); return; }
      if (loopCancel) { loopCancel(); loopCancel = null; }
      await play(url, parseFloat(t.dataset.rate || '1'), t);
      const plays = host.querySelector('.plays');
      if (plays) {
        host.dataset.n = (parseInt(host.dataset.n || '0') + 1);
        plays.textContent = T('прослушано', 'played') + ` ×${host.dataset.n}`;
      }
      return;
    }

    // shadowing loop: play, pause long enough to repeat, play again…
    if (t.classList.contains('loop')) {
      e.preventDefault();
      const host = t.closest('[data-audio]');
      const state = host.querySelector('.loop-state');
      if (t.classList.contains('on')) { stopAll(); t.classList.remove('on'); state.textContent = ''; return; }
      stopAll();
      document.querySelectorAll('.loop.on').forEach((b) => b.classList.remove('on'));
      t.classList.add('on');
      let cancelled = false;
      loopCancel = () => { cancelled = true; t.classList.remove('on'); state.textContent = ''; };
      const reps = parseInt(t.dataset.reps || '5');
      const rateBtn = host.querySelector('.play[data-rate="0.75"].on');
      for (let i = 1; i <= reps && !cancelled; i++) {
        state.textContent = T('слушайте…', 'listen…') + ` ${i}/${reps}`;
        const t0 = performance.now();
        const ok = await play(host.dataset.audio, rateBtn ? 0.75 : 1, null);
        if (!ok || cancelled) break;
        const dur = performance.now() - t0;
        state.textContent = T('ваша очередь — повторите', 'your turn — repeat') + ` ${i}/${reps}`;
        await sleep(dur * 1.25 + 600);
      }
      if (!cancelled) { t.classList.remove('on'); state.textContent = T('готово', 'done'); loopCancel = null; }
      return;
    }

    // reveal hanzi / pinyin / translation
    if (t.classList.contains('reveal')) {
      e.preventDefault();
      const host = t.closest('.clip, .shadow-item');
      const targets = t.dataset.target === 'all' ? ['hz', 'py', 'tr'] : [t.dataset.target];
      const show = !t.classList.contains('on');
      targets.forEach((cls) => host.querySelectorAll('.' + cls).forEach((el) => el.classList.toggle('hidden', !show)));
      host.querySelectorAll('.reveal').forEach((b) => {
        const ts = b.dataset.target === 'all' ? ['hz', 'py', 'tr'] : [b.dataset.target];
        const allShown = ts.every((c) => [...host.querySelectorAll('.' + c)].every((el) => !el.classList.contains('hidden')));
        b.classList.toggle('on', allShown);
      });
      return;
    }

    // "Build the sentence": shadowing phrases put aside for it, tiles, answers
    if (t.classList.contains('show-later')) {
      e.preventDefault();
      t.closest('.step-body').querySelectorAll('.shadow-item[hidden]').forEach((el) => { el.hidden = false; });
      t.remove();
      return;
    }
    if (t.classList.contains('tile') || t.classList.contains('order-show')) {
      e.preventDefault();
      const task = t.closest('.order-task');
      const line = task.querySelector('.order-line'), box = task.querySelector('.order-tiles');
      const msg = task.querySelector('.order-msg');
      const finish = (text, cls) => {
        msg.textContent = text;
        task.classList.remove('wrong');
        task.classList.add(cls);
        task.querySelectorAll('.tile').forEach((b) => { b.disabled = true; });
        task.querySelector('.order-answer').hidden = false;
        task.querySelector('.order-show').remove();
        play(task.dataset.audio, 1, null);
      };
      const log = (ok) => {      // only the first try counts
        if (task.dataset.logged) return;
        task.dataset.logged = 1;
        logOrder(task, 'build', ok);
      };
      if (t.classList.contains('order-show')) { log(0); finish('', 'shown'); return; }
      (t.parentElement === line ? box : line).append(t);
      task.classList.remove('wrong');
      msg.textContent = '';
      if (box.children.length) return;
      const said = [...line.children].map((b) => b.textContent).join('');
      if (task.dataset.answers.split('|').includes(said)) {
        log(1);
        finish('✓ ' + T('Верно. Повторите вслух за диктором.', 'Correct. Repeat it out loud after the speaker.'), 'right');
      } else {
        log(0);
        task.classList.add('wrong');
        msg.textContent = T('Порядок другой. Верните слова и попробуйте ещё раз.', 'The order is different. Take words back and try again.');
      }
      return;
    }
    if (t.classList.contains('say-show')) {
      e.preventDefault();
      t.closest('.order-task').querySelector('.order-answer').hidden = false;
      t.remove();
      return;
    }
    if (t.classList.contains('say-tick')) {
      e.preventDefault();
      t.parentElement.querySelectorAll('.tick').forEach((b) => b.classList.toggle('on', b === t));
      logOrder(t.closest('.order-task'), 'say', t.dataset.ok);
      return;
    }

    // self-check: understood by ear?
    if (t.classList.contains('tick')) {
      e.preventDefault();
      const host = t.closest('.clip');
      host.querySelectorAll('.tick').forEach((b) => b.classList.remove('on'));
      t.classList.add('on');
      host.querySelector('.reveal-row')?.classList.remove('locked');
      if (attemptId) post('/api/clipcheck', { attempt_id: attemptId, expression_id: host.dataset.expr, understood: t.dataset.u });
      return;
    }

    // third-wave phrase: ask for an Anki card
    if (t.classList.contains('want')) {
      e.preventDefault();
      t.classList.toggle('on');
      post('/api/ankiwant', { expression_id: t.closest('.clip').dataset.expr, on: t.classList.contains('on') ? 1 : 0 });
      return;
    }

    // record yourself (shadowing)
    if (t.classList.contains('rec')) {
      e.preventDefault();
      const host = t.closest('.shadow-item');
      if (host._rec && host._rec.state === 'recording') { host._rec.stop(); return; }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        const rec = new MediaRecorder(stream);
        const chunks = [];
        rec.ondataavailable = (ev) => chunks.push(ev.data);
        rec.onstop = () => {
          stream.getTracks().forEach((tr) => tr.stop());
          host._myUrl = URL.createObjectURL(new Blob(chunks, { type: rec.mimeType }));
          const my = host.querySelector('.myrec');
          my.disabled = false;
          t.textContent = '● ' + T('Записать себя', 'Record myself');
          t.classList.remove('on');
        };
        host._rec = rec;
        rec.start();
        t.textContent = '■ ' + T('Стоп', 'Stop');
        t.classList.add('on');
        setTimeout(() => rec.state === 'recording' && rec.stop(), 15000);
      } catch (err) {
        alert(T('Нет доступа к микрофону: ', 'No microphone access: ') + err.message);
      }
      return;
    }
    if (t.classList.contains('myrec')) {
      e.preventDefault();
      const host = t.closest('.shadow-item');
      if (host._myUrl) {
        await play(host._myUrl, 1, t);           // my attempt…
        await sleep(300);
        await play(host.dataset.audio, 1, null);  // …then the original for comparison
      }
      return;
    }

    // step completion
    if (t.classList.contains('complete')) {
      e.preventDefault();
      const step = t.closest('details.step');
      const secs = Math.round(timers[step.dataset.step] || 0);
      t.disabled = true;
      if (await post(`/attempt/${attemptId}/step/${step.dataset.step}`, { seconds: secs })) {
        stopAll();
        // open the next unfinished step (server decides), or jump to the rating form
        const pending = [...document.querySelectorAll('details.step:not(.done)')].filter((d) => d !== step);
        location.assign(location.pathname + (pending.length ? `?step=${pending[0].dataset.step}` : '?all=1#finish'));
      } else { t.disabled = false; }
      return;
    }
    if (t.classList.contains('unstep')) {
      e.preventDefault();
      const step = t.closest('details.step');
      if (await post(`/attempt/${attemptId}/unstep/${step.dataset.step}`)) location.href = location.pathname + `?step=${step.dataset.step}`;
      return;
    }

    // conversation prompt
    if (t.id === 'copy-prompt') {
      e.preventDefault();
      const text = document.getElementById('prompt-text').textContent;
      try { await navigator.clipboard.writeText(text); }
      catch { const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove(); }
      t.textContent = T('Скопировано ✓', 'Copied ✓');
      setTimeout(() => (t.textContent = T('Скопировать контекст', 'Copy the context')), 2500);
    }
  });

  // 0.75× buttons double as a persistent "slow" toggle for the shadowing loop
  document.querySelectorAll('.shadow-item .play[data-rate="0.75"]').forEach((b) => {
    b.addEventListener('dblclick', () => b.classList.toggle('on'));
  });

  // keyboard: space = replay the last clip
  document.addEventListener('keydown', (e) => {
    if (e.code === 'Space' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName) && player.src) {
      e.preventDefault();
      player.currentTime = 0; player.play();
    }
  });

  // only one step open at a time; scroll the opened one into view
  document.querySelectorAll('details.step').forEach((d) => {
    d.addEventListener('toggle', () => {
      if (d.open) document.querySelectorAll('details.step[open]').forEach((o) => { if (o !== d) o.open = false; });
    });
  });
  const opened = document.querySelector('details.step[open]');
  if (opened && new URLSearchParams(location.search).get('step')) opened.scrollIntoView({ block: 'start', behavior: 'smooth' });
})();
