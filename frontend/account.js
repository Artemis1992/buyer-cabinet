/** Сеанс, навигация по кабинету и списки заявок одной учётной записи. */
import {header, main, dialog, icon, esc, rub, button, signal, release, steps, wordmark, modal, saveFile} from './ui.js';
import {api, cancelRequests} from './api.js';
import {setOrder, orderAction} from './order.js';
import {clearCart, cartSize, setProducts, requestedItems, drawCatalog, drawReview, catalogAction, variant} from './catalog.js';
import {showWork, workAction, clearWork, unsaved} from './manager.js';
import {loadSource, readOriginalInvoice} from './materials.js';

const channel=new BroadcastChannel('buyer-session');
let profile=null, pendingProfile=null, order=null, screen='', busy=false, revision=0;
const manager=()=>profile?.role==='manager';
const listPath=()=>manager()?'manager/orders':'orders';
// Гостю доступны только каталог и учебные материалы. Сервер отдельно проверяет личные данные.
const guest=Object.freeze({role:'guest'});
const guestScreens=['catalog','list','bills','review','order/853933'];

/** Убирает закрытые данные до любого запроса на смену экрана. */
function conceal(end=false){
  revision++;
  cancelRequests(end);
  release();
  setOrder(null);
  order=null;
  header.replaceChildren();
  main.replaceChildren();
  document.title='Поток · Кабинет';
  lock(false);
  if(end){
    clearCart();
    clearWork();
    setProducts([],route,drawHeader);
    profile=null;
    pendingProfile=null;
    screen='';
  }
}

/** Блокирует второй запрос, включая отправку повторным нажатием Enter. */
function lock(value){
  busy=value;
  main.inert=header.inert=dialog.inert=value;
  main.setAttribute('aria-busy',value);
}

/** В шапке доступны только действия подтверждённой сервером роли. */
function drawHeader(){
  if(!profile){
    header.innerHTML=`<div class="wrap head auth-head">${button('browse',wordmark,'brand')}
      ${button('browse','К каталогу','link')}</div>`;
    return;
  }
  const buyer=!manager();
  const user=profile===guest?button('signin','Войти','guest-login'):`<div class="rolebox">
    ${button('profile',icon(buyer?'user':'people')+'<span>'+(buyer?'Покупатель':'Менеджер')+'</span>'+icon('down',16),
      'role','aria-label="Профиль" aria-expanded="false" aria-controls="profileMenu"')}
    <div id="profileMenu" hidden><p>${esc(profile.email)}</p>
      ${button('logout','Выйти','menuitem')}</div>
  </div>`;
  const tabs=buyer?[['list','Мои заявки'],['catalog','Каталог'],['bills','Счета']]:[['list','Входящие']];
  const selected=screen.startsWith('order/')?'list':screen==='review'?'catalog':screen;
  const start=cartSize()?['review',icon('cart')+'<span>Моя заявка · '+cartSize()+'</span>','Моя заявка, перейти к проверке']:
    ['catalog',icon('plus')+'<span>Новая заявка</span>','Новая заявка, перейти к выбору товаров'];
  header.innerHTML=`<div class="wrap head">
    ${button('list',wordmark,'brand','aria-label="Поток, список заявок"')}
    <nav aria-label="Основная навигация">${tabs.map(([id,title])=>button(id,title,'nav-link',
      id===selected?'aria-current="page"':'')).join('')}</nav>
    <div class="headright">
      ${buyer?button(start[0],start[1],'btn accent','aria-label="'+start[2]+'"'):''}
      ${user}
    </div></div>`;
}

/** Открывает форму входа без восстановления пароля или закрытых данных в разметке. */
function login(register=false,note='',email=''){
  if(register && location.hash!=='#register'){
    history.replaceState({fromCatalog:location.hash==='#login'},'',address('register'));
  }else if(!register && location.hash==='#register'){
    const fromCatalog=history.state?.fromCatalog || cartSize();
    history.replaceState(null,'',fromCatalog?address('login'):'/account');
  }
  // При входе из гостевого каталога выбор хранится только в этой вкладке.
  conceal(!register && location.hash!=='#login');
  profile=null;
  drawHeader();
  const title=register?'Регистрация':'Вход в кабинет';
  document.title=title+' · Поток';
  main.innerHTML=`<div class="access"><section class="wrap auth">
    <h1>${title}</h1><p>Используйте вымышленные данные.</p>
    <form id="credentials" class="fields" method="post" autocomplete="off">
      <label>Электронная почта<input required name="email" type="email" autocomplete="off"></label>
      <label>Пароль<input required name="password" type="password" minlength="12" maxlength="128" autocomplete="off"></label>
      <small>От 12 до 128 символов</small>
      ${register?'<label>Повторите пароль<input required name="confirmation" type="password" autocomplete="off"></label>':''}
      <p id="notice" role="status">${esc(note)}</p>
      <button class="btn primary" type="submit">${register?'Создать профиль':'Войти'}</button>
    </form>
    ${button(register?'login':'register',register?'Уже есть профиль':'Зарегистрироваться')}
  </section></div>`;
  main.querySelector('[name=email]').value=email;
}

/** При потере сеанса очищает даже несохранённый состав. */
function expired(){
  history.replaceState(null,'','/account');
  login(false,'Сеанс истёк или завершён. Войдите снова.');
}

/** Показывает отдельную ошибку вместо данных предыдущего экрана. */
function problem(message,action='retry'){
  main.innerHTML=`<section class="wrap problem" role="alert"><h1>Не удалось загрузить данные</h1>
    <p>${esc(message)}</p>${button(action,action==='logout'?'Повторить выход':'Повторить','btn primary')}
    ${profile?button('list',manager()?'Входящие':'Мои заявки'):''}</section>`;
}

/** Позволяет различить неверный пароль и завершение сеанса. */
main.addEventListener('submit',async event=>{
  if(event.target.id!=='credentials')return;
  event.preventDefault();
  if(busy)return;
  const form=event.target;
  const values=Object.fromEntries(new FormData(form));
  const register='confirmation' in values;
  const notice=main.querySelector('#notice');
  if(register && values.confirmation!==values.password){
    notice.textContent='Пароли не совпадают.';return;
  }
  const run=revision;
  lock(true);
  form.reset();
  try{
    const reply=await api(register?'auth/register':'auth/login',values);
    if(run!==revision)return;
    if(register)return login(false,reply.detail,values.email);
    profile=reply;
    if(manager())clearCart();
    if(location.hash==='#login'){
      const target=manager()?'list':cartSize()?'review':'catalog';
      history.replaceState(null,'',address(target));
    }
    channel.postMessage('changed');
    await show();
  }catch(error){
    if(run!==revision)return;
    form.elements.email.value=values.email;
    notice.textContent=error.status===401?'Неверный адрес или пароль.':
      error.status===403?'Не удалось подтвердить адрес сайта. Откройте ссылку в браузере и обновите страницу.':
      error.status===422?'Проверьте адрес почты и длину пароля (от 12 до 128 символов).':
      error.status?error.message:'Сервис недоступен. Повторите попытку.';
  }finally{
    if(run===revision)lock(false);
  }
});

/** Предложения не нужны для реестра. Все данные приходят за один запрос. */
function drawList(orders){
  const bills=screen==='bills';
  const list=orders.filter(o=>!bills||o.invoiceNumber);
  const title=bills?'Счета':manager()?'Входящие заявки':'Мои заявки';
  document.title=title+' · Поток';
  const rows=list.map(o=>{
    const stage=!o.started?0:!o.processedCount?1:o.totalCount===o.processedCount?3:2;
    const date=profile===guest?'Пример':o.created?new Date(o.created).toLocaleDateString('ru-RU',
      {day:'numeric',month:'long',year:'numeric',hour:'2-digit',minute:'2-digit'}):'Дата не указана';
    const start=manager()&&!o.assigned&&stage!==3;
    const open=start?'Взять в работу':manager()&&stage!==3?'Продолжить подбор':'Открыть';
    const preview=o.preview.map(p=>esc(p.clientName)+' × '+p.quantity+' '+esc(p.unit)).join(' · ');
    const caption=bills?'Счёт № '+o.invoiceNumber:'Заявка № '+o.number;
    const cost=o.invoiceNumber?o.totalKopecks:o.estimatedTotalKopecks;
    const costNote=o.invoiceNumber?'Не оплачен':'Предварительная стоимость';
    return `<div class="registry-row">
      <div>${button('order:'+o.number,esc(caption),'ref')}
        <small>${bills?'Заявка № '+o.number+' · ':''}${date}</small>
        <small class="composition">${preview}${o.totalCount>2?' · ещё '+(o.totalCount-2):''}</small></div>
      <div>${bills?'<span class="payment">Не оплачен</span>':steps[stage]}
        <small>Подобрано ${o.processedCount} из ${o.totalCount}</small></div>
      <div class="reg-total">${cost==null?'Стоимость уточняется':rub(cost)}
        <small>${bills?'По счёту':costNote}</small>
        ${!o.invoiceNumber&&cost!=null&&o.unpricedCount?'<small>Без позиций, ожидающих цены</small>':''}</div>
      <div class="reg-action">${bills?button('download:'+o.number,icon('invoice')+' Скачать счёт PDF'):
        button((start?'begin:':'order:')+o.number,open)}</div></div>`;
  }).join('');
  const caption=profile===guest?
    'Гостевой режим. Показаны учебные данные. '+button('signin','Войти в свой кабинет','link'):bills?'Учебные документы. Не для оплаты.':manager()?
    'Свободные заявки и заявки, которые вы взяли в работу.':'Выберите заявку для просмотра состава и предложения.';
  main.innerHTML=`<section class="wrap reg">
    <div class="registry-title"><h1>${title}</h1><span class="registry-count">Всего ${list.length}</span>
      ${button('refresh','Обновить')}</div>
    <div class="reg-caption">${caption}</div>
    <div class="registry-row reg-head"><span>${bills?'Документ':'Заявка'}</span>
      <span>${bills?'Оплата':'Обработка'}</span><span>Сумма</span><span></span></div>
    ${rows||'<div class="empty">'+(bills?'Здесь появятся выставленные счета.':'Заявок пока нет.')+'</div>'}
    ${manager()||bills?'':button('catalog',icon('plus')+'Новая заявка','btn primary')}
  </section>`;
}
/** Разрешает только маршруты своей роли. Роль нельзя выбрать адресом страницы. */
function locationScreen(){
  const hash=location.hash.slice(1);
  if(profile===guest&&!guestScreens.includes(hash))return 'catalog';
  if(/^order\/[0-9]{1,16}$/.test(hash))return hash;
  return !manager()&&['catalog','bills','review'].includes(hash)?hash:'list';
}

/** Проверяет профиль перед возвратом на закрытую страницу. */
async function restore(changed=false){
  const previous=changed?null:profile||pendingProfile;
  conceal(changed);
  if(document.hidden)return;
  const run=revision;
  try{
    let actual=await api('auth/session');
    if(run!==revision)return;
    if(!actual){
      if(previous&&previous!==guest)return expired();
      if(!guestScreens.includes(location.hash.slice(1)))return login(location.hash==='#register');
      actual=guest;
    }
    if(previous&&(previous.email!==actual.email||previous.role!==actual.role)){
      history.replaceState(null,'','/account');
      return restore(true);
    }
    pendingProfile=null;
    profile=actual;
    await show(true);
  }catch(error){
    if(run!==revision)return;
    if(error.status===401){
      if((!previous||previous===guest)&&guestScreens.includes(location.hash.slice(1))){
        pendingProfile=null;
        profile=guest;
        return show(true);
      }
      return expired();
    }
    // При сбое связи скрываем данные и сохраняем корзину до проверки владельца.
    pendingProfile=previous;
    profile=null;
    conceal();
    drawHeader();
    problem('Сервис недоступен. Повторите проверку сеанса.','session');
  }
}

/** Загружает только данные открытого раздела и отбрасывает запоздалые ответы. */
async function show(keep=false){
  if(!profile)return;
  conceal();
  const run=revision;
  screen=locationScreen();
  if(!keep)clearWork();
  if(screen==='review'&&!cartSize())return route('catalog',true);
  drawHeader();
  main.innerHTML='<p class="wrap problem" role="status">Загружаем данные…</p>';
  try{
    if(profile===guest&&['list','bills','order/853933'].includes(screen)){
      const [source]=await loadSource();
      if(run!==revision)return;
      if(screen.startsWith('order/')){
        document.title='Заявка № '+source.number+' · Поток';
        order={...source,locked:true,started:true,items:source.items.map(i=>({...i,sourceItemId:i.id}))};
        setOrder(order);
      }else{
        drawList([{...source,started:true,preview:source.items.slice(0,2),invoiceNumber:source.invoice.number}]);
      }
    }else if(screen==='list'||screen==='bills'){
      const rows=await api(listPath());
      if(run!==revision)return;
      drawList(rows);
    }else{
      const products=await api(profile===guest?'catalog':'products');
      if(run!==revision)return;
      setProducts(products,route,drawHeader,profile===guest);
      if(screen.startsWith('order/')){
        const number=screen.split('/')[1];
        const record=await api(listPath()+'/'+number);
        if(run!==revision)return;
        if(record.number!==number)throw new Error();
        document.title='Заявка № '+number+' · Поток';
        if(manager())showWork(record,keep&&unsaved());
        else{
          order=record;
          for(const item of order.items)item.sourceItemId=variant(item,order.productIds[item.id])?.sourceItemId;
          setOrder(order);
        }
      }else{
        document.title='Новая заявка · Поток';
        if(screen==='catalog')drawCatalog();
        else drawReview();
      }
    }
    if(!keep){main.focus({preventScroll:true});window.scrollTo(0,0)}
  }catch(error){
    if(run!==revision)return;
    if(error.status===401)return expired();
    problem(error.status?error.message:'Проверьте соединение и повторите загрузку.');
  }
}

const address=to=>'/account'+(to==='list'&&profile!==guest?'':'#'+to);
const canLeave=()=>!unsaved()||confirm('Выйти без сохранения изменений предложения?');

/** В истории остаётся только экран и номер документа. */
function route(to,replace=false){
  if(!canLeave())return;
  history[replace?'replaceState':'pushState'](null,'',address(to));
  return show();
}

/** Убирает прежние данные до завершения запроса выхода. */
async function logout(){
  if(!canLeave())return;
  conceal(true);
  history.replaceState(null,'','/account');
  const run=revision;
  try{
    await api('auth/logout',{});
    if(run!==revision)return;
    channel.postMessage('changed');
    login(false,'Вы вышли из кабинета.');
  }catch(error){
    if(run!==revision)return;
    if(error.status===401)return expired();
    problem('Завершение сеанса не подтверждено.','logout');
  }
}

/** Обрабатывает действия кабинета в одном месте, включая повторную отправку. */
async function action(name,value,target){
  if(name==='browse'){
    history.pushState(null,'',address('catalog'));
    return restore();
  }
  if(name==='signin'&&profile===guest){
    history.pushState(null,'',address('login'));
    return login();
  }
  if(name==='register'||name==='login')return login(name==='register');
  if(name==='session')return restore();
  if(name==='logout')return logout();
  if(!profile)return;
  if(name==='profile'){
    const menu=header.querySelector('#profileMenu');
    menu.hidden=!menu.hidden;
    target.setAttribute('aria-expanded',String(!menu.hidden));
    return;
  }
  if(['list','catalog','review','bills'].includes(name))return route(name);
  if(name==='order')return route('order/'+value);
  if(name==='refresh'||name==='retry')return route(screen,true);
  if(name==='requestPdf')return api('orders/'+value+'/pdf');
  if(name==='download'&&profile===guest){
    const run=revision;
    try{
      const data=await readOriginalInvoice();
      if(run===revision)saveFile(data,'invoice-demo.pdf');
    }catch{
      if(run===revision)signal('Не удалось скачать счёт. Повторите попытку.');
    }
    return;
  }
  if(name==='download')return api('orders/'+value+'/invoice');
  if(name==='copy'&&manager()){
    const number=screen.split('/')[1];
    try{await navigator.clipboard.writeText(number);signal('Номер заявки скопирован')}
    catch{modal('Номер заявки',number)}
    return;
  }
  if(manager())return workAction(name,value,route);
  if(name==='create'&&profile!==guest){
    if(screen!=='review'||!cartSize())return;
    const saved=await api('orders',{items:requestedItems()});
    clearCart();
    return route('order/'+saved.number,true);
  }
  orderAction(name,value);
  catalogAction(name,value,target,order);
}

document.addEventListener('click',async event=>{
  const button=event.target.closest('[data-act]');
  if(!event.target.closest('.rolebox'))hideProfile();
  if(!button||button.disabled||busy)return;
  const [name,value]=button.dataset.act.split(':');
  const invalid=main.querySelector('[data-qty]:invalid');
  if(invalid&&['create','review'].includes(name)){invalid.reportValidity();return}
  const run=revision;
  const writes=['create','begin','draft','issue','publish','download','requestPdf'].includes(name);
  if(writes)lock(true);
  try{
    await action(name,value,button);
  }catch(error){
    if(run!==revision)return;
    if(error.status===401)return expired();
    dialog.close();
    if(error.status===409){
      modal('Заявка изменилась','<p>Другой экран уже сохранил новую версию. Перечитайте данные.</p>',
        '<button class="btn primary" data-act="refresh">Обновить</button>');
    }else if(name==='create'&&error.status!==422){
      signal('Сохранение не подтверждено. Проверьте список перед повтором.');
    }else signal(error.status?error.message:'Действие не выполнено. Повторите попытку.');
  }finally{
    if(writes&&run===revision){
      lock(false);
      if(dialog.open)dialog.querySelector('button')?.focus();
    }
  }
});

/** Закрывает меню профиля с клавиатуры и по щелчку вне меню. */
function hideProfile(){
  const menu=header.querySelector('#profileMenu');
  if(!menu||menu.hidden)return;
  menu.hidden=true;
  const control=header.querySelector('[data-act="profile"]');
  control.setAttribute('aria-expanded','false');
  if(menu.contains(document.activeElement))control.focus();
}

document.addEventListener('keydown',event=>{
  if(event.key==='Escape')hideProfile();
});
window.addEventListener('popstate',()=>{
  if(!profile||profile===guest)return restore();
  if(canLeave())show();
  else history.pushState(null,'',address(screen));
});
window.addEventListener('beforeunload',event=>{
  if(unsaved()){event.preventDefault();event.returnValue=true}
});
window.addEventListener('expired',expired);
window.addEventListener('pagehide',()=>conceal(true));
window.addEventListener('pageshow',event=>{if(event.persisted)restore()});
channel.onmessage=()=>{
  history.replaceState(null,'','/account');
  restore(true);
};
document.addEventListener('visibilitychange',()=>{
  if(document.hidden)conceal();
  else restore();
});
// При переключении между двумя видимыми окнами вкладка может не становиться скрытой.
window.addEventListener('focus',()=>{
  if(!profile||manager()||busy||dialog.open||document.hidden)return;
  if(!['catalog','review'].includes(screen) && main.querySelector('.reg,.overview'))restore();
});

/** Запускает кабинет с проверки серверной сессии. */
export function startAccount(){return restore()}
