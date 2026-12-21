/** Запускает единый кабинет для гостей, покупателей и менеджеров. */
import {main, dialog} from './ui.js';
import {startAccount} from './account.js';

document.addEventListener('click', event => {
  if (event.target.closest('.skip')) {event.preventDefault(); main.focus()}
  if (event.target.closest('[data-act="close"]')) dialog.close();
});

main.setAttribute('aria-busy','true');
try {
  await startAccount();
} finally {
  main.setAttribute('aria-busy','false');
}
