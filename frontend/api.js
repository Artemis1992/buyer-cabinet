/** Обмен с FastAPI. Cookie передаётся браузером только на адреса этого сервера. */
import {saveFile} from './ui.js';

let controller = new AbortController();
let deadline;

/** Переключение экрана запрещает применять запоздалый ответ к новой странице. */
export function cancelRequests(endSession=false) {
  controller.abort();
  controller = new AbortController();
  if (endSession) clearTimeout(deadline);
}

/** Привязывает изменяющие запросы к текущему источнику и не повторяет их автоматически. */
export async function api(path, data, method='POST') {
  const {signal} = controller;
  const options = {cache:'no-store', mode:'same-origin', redirect:'error',
    signal:AbortSignal.any([signal,AbortSignal.timeout(18000)])};
  if (data !== undefined) {
    options.method = method;
    options.headers = {'Content-Type':'application/json','X-Buyer-Action':'1'};
    options.body = JSON.stringify(data);
  }
  const response = await fetch('/api/'+path, options);
  signal.throwIfAborted();
  if (!response.ok) {
    const reasons = {401:'Сеанс истёк. Войдите снова.',403:'Недостаточно прав.',
      404:'Заявка или документ недоступны.',409:'Заявка изменилась. Обновите данные.',
      422:'Проверьте поля, количество и допустимые суммы.',429:'Повторите попытку через минуту.',
      503:'Сервис сеансов временно недоступен.'};
    throw Object.assign(new Error(reasons[response.status] || 'Ошибка сервера. Повторите попытку.'),
      {status:response.status});
  }
  const expires = response.headers.get('X-Session-Expires');
  if (expires) {
    clearTimeout(deadline);
    deadline = setTimeout(()=>window.dispatchEvent(new Event('expired')),Math.max(0,+expires*1000-Date.now()));
  }
  if (!data && (path.endsWith('/invoice') || path.endsWith('/pdf'))) {
    if (response.headers.get('content-type')?.split(';')[0] !== 'application/pdf') throw new Error();
    const bytes = new Uint8Array(await response.arrayBuffer());
    signal.throwIfAborted();
    const prefix=path.endsWith('/pdf')?'order-':'invoice-';
    saveFile(bytes, prefix+path.split('/')[1]+'.pdf');
    return;
  }
  const result = await response.json();
  signal.throwIfAborted();
  return result;
}
