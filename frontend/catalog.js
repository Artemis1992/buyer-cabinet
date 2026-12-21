/** Выбор товаров, свободные строки и проверка состава до отправки. */
import {main, dialog, esc, button, icon, productName, pic, countText, signal, modal, described, rub, estimateWarning} from './ui.js';

let goods = [], extras = [], cart = {};
let cat='', dn='', extra='', q='';
let route, drawHeader, guest=false;

/** Сброс при выходе из профиля или успешной отправке. */
export function clearCart(){
  extras=[];
  cart={};
  resetCatalog();
}

/** Переводит ответ API в представление размеров и меток на карточках. */
export function setProducts(products, navigate, header, guestView=false){
  guest=guestView;
  route=navigate;
  drawHeader=header;
  // Если каталог поменялся во время выбора, строку всё ещё можно удалить.
  // Проверку существования ключа при создании выполняет сервер.
  const previous=goods;
  goods=products.map(g=>({...g,id:g.productId,type:g.category,dn:g.diameter.replace(/^DN /,''),
    extra:g.length?g.length+' м':g.angle?g.angle+'°':''}));
  for(const old of previous){
    if(cart[old.id]&&!goods.some(g=>g.id===old.id))extras.push(old);
  }
}

/** Для старой строки допускается только однозначное полное совпадение. */
export function variant(line, key){
  if(key) return goods.find(g=>g.id===key);
  const found=goods.filter(g=>g.clientName===line.clientName && g.unit===line.unit);
  return found.length===1 ? found[0] : undefined;
}

const lookup=id=>goods.concat(extras).find(g=>g.id===id);
const cartItems=()=>Object.keys(cart).map(lookup);
export const cartSize=()=>Object.keys(cart).length;

/** Количество по каждой единице подсчитывается отдельно. */
function units(){
  const sums=new Map();
  for(const item of cartItems()) sums.set(item.unit,(sums.get(item.unit)||0)+cart[item.id]);
  return [...sums].map(([unit,count])=>count+' '+esc(unit)).join(' · ')||'0 шт.';
}

/** Передаёт серверу ключи вариантов, а для свободной строки её исходные поля. */
export function requestedItems(){
  return cartItems().map(g=>({
    ...(g.productId ? {productId:g.productId} : {clientName:g.clientName,unit:g.unit}),
    quantity:cart[g.id],
  }));
}

/** Очищает фильтры товаров. */
function resetCatalog(){cat='';dn='';extra='';q=''}
/** Связанные фильтры строятся только по существующим вариантам каталога. */
function distinct(list,field){return [...new Set(list.map(i=>i[field]).filter(Boolean))]}
/** Отбирает товары, подходящие по всем параметрам. */
function filteredCatalog(){
  return goods.filter(g=>(!cat||g.type===cat)&&(!dn||g.dn===dn)&&(!extra||g.extra===extra)&&described(g,q));
}
/** Показывает доступные размеры с учётом выбранной категории. */
function catOptions(){
  const available=goods.filter(g=>described(g,q));
  const byType=available.filter(g=>!cat||g.type===cat);
  const byDN=byType.filter(g=>!dn||g.dn===dn);
  const diam=distinct(byType,'dn'),measure=distinct(byDN,'extra').sort();
  const categories=['',...distinct(available,'type')];
  const group=(title,variants,current,action,format)=>`<fieldset class="option-group"><legend>${title}</legend>
    ${variants.map(v=>button(action+':'+v,esc(format(v)),'option','aria-pressed="'+(current===v)+'"')).join('')}</fieldset>`;
  return `<div class="filter-head"><b>Категория</b>${(cat||dn||extra||q)?button('clearFilters','Сбросить'):''}</div>
    <div class="cats">${categories.map(v=>button('cat:'+v,esc(v||'Все товары')+`<span>${v?available.filter(g=>g.type===v).length:available.length}</span>`,'cat','aria-pressed="'+(v===cat)+'"')).join('')}</div>
    ${diam.length?group('Диаметр',diam,dn,'dn',v=>'DN '+v):''}
    ${cat&&measure.length?group(cat==='Трубы'?'Длина':'Угол',measure,extra,'extra',v=>v):''}`;
}
/** Позволяет менять количество кнопками и вручную. */
function stepper(g){
  const n=cart[g.id]||0;
  const lab=esc(g.clientName);
  return `<div class="stepper">
    ${button('dec:'+g.id,icon('minus',16),'round','aria-label="Уменьшить количество '+lab+'"'+(n===1?' disabled':''))}
    <input type="text" inputmode="numeric" data-qty="${g.id}" aria-label="Количество, ${lab}" value="${n}" maxlength="7">
    ${button('add:'+g.id,icon('plus',16),'round','aria-label="Увеличить количество '+lab+'"'+(n>=1000000?' disabled':''))}</div>`;
}
/** Подписывает характеристики и единицу одинаково на всех этапах выбора. */
function specs(g){
  const values = [g.dn && 'DN '+g.dn, g.extra, g.unit];
  return values.filter(Boolean).map(esc).join(' · ');
}

/** У свободной строки или товара без прайса нет числовой цены. */
function unitPrice(g){
  return g.unitPriceKopecks == null ? 'Цена уточняется' : rub(g.unitPriceKopecks)+' / '+esc(g.unit);
}

/** Показывает исходную цену, не используя предложения из других заявок. */
function description(g){
  return `<span class="cart-description">${productName(g)}<small>${specs(g)}</small>
    <span class="unit-price">${unitPrice(g)}</span></span>`;
}

/** Ввод меняет только числа, чтобы курсор оставался в поле количества. */
function lineCost(g){
  return g.unitPriceKopecks == null ? 'Вне расчёта' : rub(g.unitPriceKopecks*cart[g.id]);
}

/** Неизвестная стоимость исключается из суммы и учитывается отдельным счётчиком. */
function estimate(){
  let total=0, missing=0;
  for(const g of cartItems()){
    if(g.unitPriceKopecks == null)missing++;
    else total+=g.unitPriceKopecks*cart[g.id];
  }
  return {total:missing===cartSize()?null:total,missing};
}

/** При пустом выборе нет ни суммы, ни позиций, ожидающих уточнения. */
function estimateText(){
  if(!cartSize())return '';
  const {total,missing}=estimate();
  if(total===null)return '<strong>Стоимость уточняется</strong>';
  const note=missing?'<small>'+estimateWarning(missing)+'</small>':'';
  return `<span>Предварительная стоимость</span><strong>${rub(total)}</strong>${note}`;
}

/** Обновляет итог и строку в форме без перерисовки полей ввода. */
function refreshCosts(id){
  const errors=main.querySelector('[data-qty]:invalid');
  const line=main.querySelector(`[data-subtotal="${id}"]`);
  if(line)line.textContent=errors?.dataset.qty===id?'—':lineCost(lookup(id));
  main.querySelector('[data-quantity-total]').innerHTML=errors?'Проверьте количество':countText(cartSize())+' · '+units();
  main.querySelector('.estimate').innerHTML=errors?'':estimateText();
  mobileBasket();
}

/** Показывает подходящие товары с их характеристиками. */
function catalogResults(){
  let items=filteredCatalog();
  return items.map(g=>`<div class="good">
    ${button('add:'+g.id,pic(g.sourceItemId)+`<span class="goods-name">${productName(g)}<small>${specs(g)}</small></span><span class="unit-price" id="price-${g.sourceItemId}">${unitPrice(g)}</span>`,'goods-title','aria-label="Добавить '+esc(g.clientName)+'" aria-describedby="price-'+g.sourceItemId+'"')}
    ${cart[g.id]?stepper(g):button('add:'+g.id,icon('plus',16)+'Добавить','add-item','aria-label="Добавить в заявку '+esc(g.clientName)+'"')}</div>`).join('')||
   `<div class="empty">Таких товаров нет. ${button('clearFilters','Сбросить фильтры')}</div>`
}
/** Отображает состав заявки и общее количество изделий. */
function basket(){
  return `<div class="between"><h2>В заявке</h2>${cartSize()?button('clearCart','Очистить','subtle'):''}</div>
    ${!cartSize()?'<p class="muted noPick">Нажмите на товар в списке, чтобы добавить его в заявку.</p>':cartItems().map(g=>`<div class="basket-row">
      <div>${description(g)}</div>
      <div class="between cart-cost">${stepper(g)}<strong data-subtotal="${g.id}">${lineCost(g)}</strong></div>
      <div class="cart-remove">${button('remove:'+g.id,'Удалить','subtle')}</div>
    </div>`).join('')}
    <div class="basket-end"><b data-quantity-total>${countText(cartSize())} · ${units()}</b>
    <div class="estimate" aria-live="polite">${estimateText()}</div>
    ${button('review','Проверить заявку','btn primary',cartSize()?'':'disabled')}</div>`;
}
/** Открывает выбор товаров и параметров. */
export function drawCatalog(){
  main.innerHTML=`<section class="wrap catalog">
    <div class="catalog-head"><h1>Новая заявка</h1>
    <label class="search">${icon('search',19)}<input id="catalogSearch" type="search" placeholder="Поиск по названию или размеру" aria-label="Поиск по каталогу" value="${esc(q)}"></label>
    ${button('list','К моим заявкам','link back')}</div>
    <p class="price-note">Цены предварительные. Окончательную стоимость подтвердит менеджер.</p>
    <div class="columns">
      <aside id="filters" aria-label="Фильтры каталога">${catOptions()}</aside>
      <div class="goods"><div id="goods">${catalogResults()}</div>${button("manual","Указать другой товар","link manual")}</div>
      <aside id="basket" aria-label="Состав новой заявки">${basket()}</aside></div>
    <div class="mobile-basket" id="mobileBasket"></div>
    </section>`;
  mobileBasket();
}
/** Обновляет кнопку перехода к заявке на узком экране. */
function mobileBasket(){
  const slot=document.querySelector('#mobileBasket');
  if(!slot)return;
  if(!cartSize()){slot.replaceChildren();return}
  const {total,missing}=estimate();
  const label=total===null?'Стоимость уточняется':'Предварительно '+rub(total);
  const note=missing&&total!==null?'<small>'+estimateWarning(missing)+'</small>':'';
  const invalid=main.querySelector('[data-qty]:invalid');
  slot.innerHTML=invalid?'<small>Проверьте количество</small>':
    '<strong>'+label+'</strong>'+note+
    button('review',icon('cart')+'К заявке · '+countText(cartSize())+' / '+units(),'btn primary');
}
/** Обновляет только изменённые панели с сохранением фокуса. */
function updateCart(id,n){
  if(!lookup(id))return;
  if(n>1000000||n<0||!Number.isInteger(n))return signal('Введите целое количество от 1 до 1 000 000.');
  if(n&&!cart[id]&&cartSize()>=50)return signal('В заявке может быть до 50 позиций.');
  if(n)cart[id]=n;else delete cart[id];
  drawHeader();
  if(main.querySelector('.review')){
    if(cartSize())drawReview();else route('catalog',true);
  }else{
    document.querySelector('#goods').innerHTML=catalogResults();
    document.querySelector('#basket').innerHTML=basket();
    mobileBasket();
  }
}
/** Даёт проверить состав и количество перед подтверждением. */
export function drawReview(){
  main.innerHTML=`<section class="wrap narrow review">
    ${button('catalog','Изменить состав','link')}
    <h1>Проверьте заявку</h1>
    <div class="review-head between"><h2>Товары</h2><b data-quantity-total>${countText(cartSize())} · ${units()}</b></div>
    ${cartItems().map(g=>`<div class="review-line">${pic(g.sourceItemId)}${description(g)}${stepper(g)}<strong data-subtotal="${g.id}">${lineCost(g)}</strong>${button('remove:'+g.id,icon('trash',19),'copy','aria-label="Удалить позицию"')}</div>`).join('')}
    <div class="estimate" aria-live="polite">${estimateText()}</div>
    <div class="confirm-block"><p>${guest?'Чтобы отправить заявку, войдите или зарегистрируйтесь. Выбранные товары сохранятся в этой вкладке.':
      'Окончательную стоимость подтвердит менеджер. После подтверждения заявка появится во входящих у менеджера.'}</p>
    ${guest?button('signin','Войти и продолжить','btn primary'):button('create','Подтвердить заявку','btn primary')}</div>
    ${button('catalog','Отмена','link back')}
    </section>`;
}
/** Смена типа сбрасывает несовместимые размеры. */
function changeFacets(action,value){
  if(action==='clearFilters'){resetCatalog();document.querySelector('#catalogSearch').value=''}
  if(action==='cat'){cat=value;dn='';extra=''}
  if(action==='dn'){dn=dn===value?'':value;extra=''}
  if(action==='extra')extra=extra===value?'':value;
  document.querySelector('#filters').innerHTML=catOptions();
  document.querySelector('#goods').innerHTML=catalogResults();
}
/** Предлагает выбрать товары для переноса в новую заявку. */
export function selectOld(o){
  modal('Повторить заявку',`<p>Выберите позиции для новой заявки. Цены и счёт остаются в прежней заявке.</p>
    <label class="choose all"><input id="all" type="checkbox" checked>Выбрать все</label>
    <div class="picklist">${o.items.map(i=>`<label class="choose"><input type="checkbox" data-old="${i.id}" checked><span>${productName(i)}</span><b>${i.quantity} ${esc(i.unit)}</b></label>`).join('')}</div>`,button('useOld','Добавить в заявку','btn primary','id="applyOld"'));
}

/** Создаёт ключ только в памяти этой вкладки. Сервер получит текст без временного ключа. */
function custom(clientName,unit){
  let item=extras.find(g=>g.clientName===clientName&&g.unit===unit);
  if(!item){
    item={id:'manual-'+extras.length,clientName,unit};
    extras.push(item);
  }
  return item;
}

/** Проверяет общий лимит до добавления любых строк из старой заявки. */
function useOld(order){
  const updated={...cart};
  for(const field of dialog.querySelectorAll('[data-old]:checked')){
    const line=order.items.find(i=>String(i.id)===field.dataset.old);
    const g=variant(line,order.productIds[line.id])||custom(line.clientName,line.unit);
    updated[g.id]=(updated[g.id]||0)+line.quantity;
  }
  if(Object.keys(updated).length>50||Object.values(updated).some(n=>n>1000000)){
    dialog.querySelector('p').textContent='Допускается до 50 строк и 1 000 000 единиц на строку.';
    return;
  }
  cart=updated;
  dialog.close();
  route('review');
}

/** Свободный ввод доступен отдельно, без обязательных пустых полей в каталоге. */
function manual(){
  if(cartSize()>=50)return signal('Можно добавить до 50 позиций.');
  modal('Другой товар',`<form class="fields" id="manual">
    <label>Название товара<input name="clientName" maxlength="200" required></label>
    <label>Единица измерения<input name="unit" maxlength="20" value="шт." required></label>
    <label>Количество<input name="quantity" inputmode="numeric" maxlength="7" value="1" required></label>
    <p role="alert"></p><button class="btn primary">Добавить в заявку</button></form>`);
  const form=dialog.querySelector('form');
  form.elements.clientName.focus();
  form.onsubmit=event=>{
    event.preventDefault();
    const [name,unit,quantity]=['clientName','unit','quantity'].map(k=>form.elements[k].value.trim());
    const error=form.querySelector('p');
    if(!name||!unit){error.textContent='Введите название и единицу измерения.';return}
    const g=custom(name,unit), n=Number(quantity)+(cart[g.id]||0);
    if(!/^\d+$/.test(quantity)||+quantity<1||n>1000000){
      error.textContent='Введите целое количество от 1 до 1 000 000.';return;
    }
    dialog.close();
    updateCart(g.id,n);
    signal('Товар добавлен в заявку');
  };
}

/** Обрабатывает кнопки каталога и повторного выбора. */
export function catalogAction(name,value,target,order){
  switch(name){
    case 'manual': manual();break;
    case 'cat':case 'dn':case 'extra':case 'clearFilters':
      changeFacets(name,value);
      [...main.querySelectorAll('#filters button')].find(b=>b.dataset.act===target.dataset.act)?.focus({preventScroll:true});
      break;
    case 'repeat':selectOld(order);break;
    case 'useOld':useOld(order);break;
    case 'clearCart':modal('Очистить состав?', '<p>Все выбранные товары будут удалены из новой заявки.</p>',button('clearConfirmed','Очистить','btn primary'));break;
    case 'clearConfirmed':clearCart();dialog.close();drawHeader();drawCatalog();break;
    case 'add':case 'dec':case 'remove':{
      const n=cart[value]||0;
      const group=target.closest('#goods,#basket,.review');
      updateCart(value,name==='remove'?0:n+(name==='add'?1:-1));
      const root=group?.id ? document.getElementById(group.id) : main;
      [...root.querySelectorAll('[data-act]')].find(b=>b.dataset.act===target.dataset.act)?.focus({preventScroll:true});
      break;
    }
  }
}

document.addEventListener('input',e=>{
  const el=e.target;
  if(el.id==='catalogSearch'){
    q=el.value;
    // Новый запрос может исключить выбранный размер или категорию из выдачи.
    const available=goods.filter(g=>described(g,q));
    if(!available.some(g=>g.type===cat))cat='';
    if(!available.some(g=>(!cat||g.type===cat)&&g.dn===dn))dn='';
    if(!filteredCatalog().length)extra='';
    document.querySelector('#goods').innerHTML=catalogResults();
    document.querySelector('#filters').innerHTML=catOptions();
  }else if(el.dataset.qty){
    const n=Number(el.value),id=el.dataset.qty;
    const valid=/^\d{1,7}$/.test(el.value)&&n>0&&n<=1000000;
    el.setCustomValidity(valid?'':'Введите целое количество от 1 до 1 000 000');
    if(valid){
      cart[id]=n;
      for(const input of document.querySelectorAll(`[data-qty="${id}"]`)){
        if(input!==el)input.value=n;
        input.nextElementSibling.disabled=n===1000000;
        input.previousElementSibling.disabled=n===1;
      }
    }
    refreshCosts(id);
  }
});
document.addEventListener('change',e=>{
  const el=e.target;
  if(el.dataset.qty&&!el.validity.valid){
    signal('Введите целое количество от 1 до 1 000 000.');
  }
  if(el.dataset.old||el.id==='all'){
    const list=[...dialog.querySelectorAll('[data-old]')];
    if(el.id==='all')for(const field of list)field.checked=el.checked;
    const count=list.filter(f=>f.checked).length,all=dialog.querySelector('#all');
    all.checked=count===list.length;all.indeterminate=!!count&&count<list.length;
    dialog.querySelector('#applyOld').disabled=!count;
  }
});
