/** Единая точка входа. Закрытые модули загружаются только на серверной странице кабинета. */
import {loadSource, readOriginalInvoice} from './materials.js';
import {header, main, dialog, signal, saveFile, release, wordmark} from './ui.js';
import {setOrder, orderAction} from './order.js';

const server = document.documentElement.dataset.mode === 'server';
document.addEventListener('click', event => {
  if (event.target.closest('.skip')) {event.preventDefault(); main.focus()}
  if (event.target.closest('[data-act="close"]')) dialog.close();
});

/** Отображает оригинал без запросов к API, в том числе на GitHub Pages. */
async function showPublic() {
  const account = server ? './account' : document.documentElement.dataset.account;
  header.innerHTML = `<div class="wrap head public-head">
    <a href="./" class="brand" aria-label="Поток">${wordmark}</a>
    ${account ? '<a class="btn accent" href="'+account+'">Личный кабинет</a>' : ''}
  </div>`;
  const [source] = await loadSource();
  document.title = 'Заявка № 853933 · Поток';
  setOrder({...source, locked:true, started:true,
    items:source.items.map(i=>({...i,sourceItemId:i.id}))});
  document.addEventListener('click', async event => {
    const target = event.target.closest('[data-act]');
    if (!target) return;
    const [name, value] = target.dataset.act.split(':');
    if (name !== 'download') return orderAction(name, value);
    target.disabled = true;
    try {
      saveFile(await readOriginalInvoice(), 'invoice-demo.pdf');
    } catch {
      signal('Не удалось скачать PDF. Повторите попытку.');
    } finally {
      target.disabled = false;
    }
  });
  window.addEventListener('pagehide', release);
}

/** Позволяет повторить загрузку при сбое материалов или приложения. */
async function start() {
  main.setAttribute('aria-busy','true');
  try {
    if (server && location.pathname === '/account') {
      const {startAccount} = await import('./account.js');
      await startAccount();
    } else {
      await showPublic();
    }
  } catch {
    main.innerHTML = '<section class="wrap problem" role="alert"><h1>Не удалось открыть заявку</h1>'+
      '<p>Проверьте подключение и повторите загрузку.</p><button class="btn primary">Повторить</button></section>';
    main.querySelector('button').onclick=()=>location.reload();
  } finally {
    main.setAttribute('aria-busy','false');
  }
}
start();
