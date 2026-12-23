/** Обмен с FastAPI. Токены остаются в HttpOnly-cookie браузера. */
import {saveFile} from './ui.js';

let controller = new AbortController();
let session = new AbortController();
let deadline, renewal, refreshing, identity, accessExpires;
let endAt = Infinity;

/** Смена страницы отменяет запросы экрана, а выход останавливает и фоновое обновление. */
export function cancelRequests(endSession=false) {
  controller.abort();
  controller = new AbortController();
  if (!endSession) return;
  session.abort();
  session = new AbortController();
  clearTimeout(deadline);
  clearTimeout(renewal);
  refreshing = identity = accessExpires = null;
  endAt = Infinity;
}

async function send(path, data, method, signal) {
  const options = {cache:'no-store', mode:'same-origin', redirect:'error',
    signal:AbortSignal.any([signal,AbortSignal.timeout(18000)])};
  if (data !== undefined) {
    options.method = method;
    // При no-referrer Firefox отправляет Origin: null. Своему API передаём только источник без пути.
    options.referrerPolicy = 'strict-origin';
    options.headers = {'Content-Type':'application/json','X-Buyer-Action':'1'};
    options.body = JSON.stringify(data);
  }
  const response = await fetch('/api/'+path, options);
  signal.throwIfAborted();
  return response;
}

function check(response) {
  if (response.ok) return;
  const reasons = {401:'Сеанс истёк. Войдите снова.',403:'Недостаточно прав.',
    404:'Заявка или документ недоступны.',409:'Заявка изменилась. Обновите данные.',
    422:'Проверьте поля, количество и допустимые суммы.',429:'Повторите попытку через минуту.',
    503:'Сервис сеансов временно недоступен.'};
  throw Object.assign(new Error(reasons[response.status] || 'Ошибка сервера. Повторите попытку.'),
    {status:response.status});
}

const expire = () => window.dispatchEvent(new Event('expired'));

/** Сервер задаёт оба срока. Перевод часов устройства не продлевает сеанс на сервере. */
function schedule(response, profile) {
  const now = Number(response.headers.get('X-Server-Time'));
  const access = Number(response.headers.get('X-Access-Expires'));
  const end = Number(response.headers.get('X-Session-Expires'));
  if (!now || !access || !end) return;
  identity = profile;
  accessExpires = access;
  endAt = Math.min(endAt, Date.now() + (end-now)*1000);
  clearTimeout(deadline);
  clearTimeout(renewal);
  deadline = setTimeout(expire, Math.max(0,endAt-Date.now()));
  if (access < end) renewal = setTimeout(background, Math.max(0,access-now)*1000);
}

/** Сбой сети не должен уничтожать несохранённую заявку. */
async function background() {
  const {signal} = session;
  try {
    await renew(true);
  } catch (error) {
    if (signal.aborted) return;
    if (error.status === 401) return expire();
    renewal = setTimeout(background, 30000);
  }
}

/** После ожидания другой вкладки сначала проверяем, успела ли она обновить доступ. */
async function exchange(signal, due) {
  let response = await send('auth/session', undefined, 'GET', signal);
  check(response);
  let profile = await response.json();
  const unchanged = Number(response.headers.get('X-Access-Expires')) === accessExpires;
  if (!profile || (due && unchanged)) {
    if (!profile && !response.headers.has('X-Refresh-Available')) return null;
    response = await send('auth/refresh', {}, 'POST', signal);
    // Без Web Locks другая вкладка могла первой заменить пару cookie.
    if (response.status === 401) response = await send('auth/session', undefined, 'GET', signal);
    check(response);
    profile = await response.json();
  }
  signal.throwIfAborted();
  if (!profile || (identity && (identity.email !== profile.email || identity.role !== profile.role))) {
    return null;
  }
  schedule(response, profile);
  return profile;
}

/** Один запрос на вкладку. Блокировка общего источника упорядочивает смену cookie. */
function renew(due=false) {
  if (refreshing) return refreshing;
  const {signal} = session;
  const run = async () => {
    const profile = await exchange(signal, due);
    signal.throwIfAborted();
    if (!profile) throw Object.assign(new Error('Сеанс завершён'), {status:401});
    return profile;
  };
  const promise = navigator.locks ? navigator.locks.request('buyer-refresh',{signal},run) : run();
  refreshing = promise.finally(() => {
    if (!signal.aborted) refreshing = null;
  });
  return refreshing;
}

/** Повтор допускается один раз, только если проверка доступа остановила обработку запроса. */
export async function api(path, data, method='POST') {
  const {signal} = controller;
  const protectedPath = !path.startsWith('auth/');
  if (protectedPath && refreshing) await refreshing;
  signal.throwIfAborted();
  let response = await send(path, data, method, signal);
  if (protectedPath && response.status === 401 && response.headers.has('X-Access-Required')) {
    await renew();
    signal.throwIfAborted();
    response = await send(path, data, method, signal);
  }
  check(response);
  if (path === 'auth/session' && response.headers.has('X-Refresh-Available')) {
    const profile = await renew();
    signal.throwIfAborted();
    return profile;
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
  if (result && (path === 'auth/session' || path === 'auth/login')) schedule(response, result);
  return result;
}
