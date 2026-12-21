/** Отображение карточки покупателя и трёх состояний исходной заявки. */
import {main, icon, esc, rub, countText, button, productName, pic, signal, steps, matches,
  total, pending, phase, orderTitle, downloadBtn, described, eta, modal, estimateWarning} from './ui.js';

let order = null;
let historyStep = null;
let search = '', filter = 'all';
const server = document.documentElement.dataset.mode === 'server';

/** Новая карточка не наследует фильтры другой заявки. */
export function setOrder(value) {
  order = value;
  historyStep = null;
  filter = 'all';
  search = '';
  if (order) drawOrder();
}

/** В ранних состояниях не передаём в интерфейс будущие предложения. */
function requested(g,quantity){
  return {id:g.id,clientName:g.clientName,quantity,unit:g.unit,status:'pending',supplierName:null,supplierSku:null,unitPriceKopecks:null,lineTotalKopecks:null,shippingEta:null};
}
/** Возвращает состояние на выбранном этапе без изменения заявки. */
function snapshot(o){
  if(!o.locked||historyStep===null)return o;
  const limit=historyStep===0?0:4;
  const items=o.items.map(i=>i.id<=limit?i:requested(i,i.quantity));
  return {...o,started:historyStep===1,invoice:null,paymentStatus:null,items,
    processedCount:limit,totalKopecks:limit?total({items}):null};
}
/** Показывает плательщика и доступ к его реквизитам. */
function profile(o){
  if (!o.payer) return '';
  return `<div class="payer">${icon('office',18)} <span>${esc(o.payer.name)}</span>
          ${button('payer','Реквизиты '+icon('down',15),'link')}</div>`;
}
/** Отмечает пройденные и текущий этапы. */
function meter(o){
  // Во время подбора уже известны первые цены, но предложения покупателю ещё нет.
  const current=o.locked&&historyStep!==null?historyStep:phase(o);
  return `<ol class="meter" aria-label="Этапы обработки">${steps.map((s,i)=>{
    // Если счёт сразу был полным, отдельного этапа частичного предложения не было.
    if(i===2&&!o.locked&&(o.items.length===1||current===3&&!o.partialBefore))return '';
    const label=`<span class="stepmark">${i<current?icon('check',16):''}</span><span>${s}</span>`;
    let el=o.locked&&i<3?button('step:'+i,label,'step','title="Посмотреть этап «'+s+'»" aria-label="Посмотреть этап «'+s+'»"'+(i===current?' aria-current="step"':'')):`<span class="step" ${i===current?'aria-current="step"':''}>${label}</span>`;
    return `<li class="${i<current?'done':i===current?'now':''}">${el}</li>`;
  }).join('')}</ol>`;
}
/** После выдачи счёта сумма относится только к подтверждённым товарам. */
function amount(o){
  if(o.invoice||o.locked)return matches(o).length?rub(total(o)):'Уточняется';
  return o.estimate.totalKopecks==null?'Стоимость уточняется':rub(o.estimate.totalKopecks);
}

function requestButton(o,kind){
  return button('requestPdf:'+o.number,icon('invoice',18)+' Скачать заявку PDF',kind);
}

/** Счёт, ход подбора и оплата представлены раздельно. */
function summary(o){
  const previous=historyStep!==null;
  const issued=!!o.invoice;
  return `<section class="bill-summary" aria-label="Расчёт стоимости">
    <div class="bill-label">${issued?`<span>Счёт № ${o.invoice.number}</span><span class="payment">Не оплачен</span>`:o.locked?'Сумма предложения':'Предварительная стоимость'}</div>
    <div class="amount">${amount(o)}</div>
    ${issued?downloadBtn(o)+'<small>Учебный счёт. Не для оплаты</small>':previous?
      button('present','Вернуться к текущему этапу','btn primary')+'<small>Счёт не выставлен</small>':
      requestButton(o,'btn primary')+'<small>Счёт не выставлен</small>'}
    ${issued&&!o.locked?requestButton(o,'link request-copy'):''}
    </section>`
}
/** Подсказывает покупателю, что происходит с заявкой. */
function guidance(o){
  const waiting=pending(o), ready=matches(o).length;
  if(historyStep!==null)return `<b>Просмотр прошлого этапа.</b> ${ready?'Подобраны первые четыре товара. Ждём остальные предложения.':'Подбор ещё не начался.'}`;
  if(!o.started)return 'Заявка получена. Менеджер проверит список и подберёт товары. От вас пока ничего не требуется.';
  if(!ready)return 'Менеджер уточняет цены и сроки отгрузки. Счёт появится здесь после подбора.';
  if(!waiting.length)return 'Все товары подобраны. Проверьте предложение и скачайте счёт.';
  const subject=waiting.length===1?'Позиция № '+(o.items.indexOf(waiting[0])+1):countText(waiting.length);
  return `Подобрано ${ready} из ${o.items.length}. `+button('waiting',subject,'inline-link')+' пока вне счёта. Итог может измениться. Сверьте предложение и скачайте счёт.';
}
/** Собирает сводку, таблицу товаров и доступные действия. */
function drawOrder(){
  const o=snapshot(order);
  main.innerHTML=`<div class="overview"><div class="wrap summary">
      <div class="about">
        ${o.locked ? (server ? '<a class="link account-back" href="./account">Личный кабинет</a>' : '') :
          button('list','‹ Мои заявки','link account-back')+' '+button('refresh','Обновить','link account-back')}
        ${orderTitle(o)}${profile(o)}
        ${meter(o)}
        <div class="guidance">${guidance(o)}
          ${!o.invoice&&o.estimate?.unpricedCount&&o.estimate.totalKopecks!=null?estimateWarning(o.estimate.unpricedCount):''}
        </div>
      </div>${summary(o)}</div></div>
    <section class="wrap items" aria-label="Список товаров">
      <div class="item-title"><h2>Состав заявки</h2>
      <div class="tools">
      <label class="search">${icon('search',19)}<input type="search" id="rowSearch" placeholder="Поиск по позициям" aria-label="Поиск по позициям" value="${esc(search)}"></label>
      ${o.locked?'':button('repeat',icon('redo',17)+'Повторить заявку','link')}</div></div>
      <div class="tabs" id="rowTabs"></div>
      <div id="rowTable"></div>
      <div class="bottom-total"><div><b>Подобрано ${matches(o).length} из ${o.items.length}</b>
        <div>${o.invoice||o.locked?'Дополнительное начисление НДС не предусмотрено':'Предварительная стоимость. Окончательную сумму подтвердит менеджер.'}</div></div>
        <strong>${amount(o)}</strong></div>
      <div class="actions">
        ${!o.locked?button('list','К списку заявок','btn secondary'):''}
        ${!o.locked?requestButton(o,o.invoice?'btn secondary':'btn primary'):''}
        ${o.invoice?downloadBtn(o):''}
      </div>
    </section>`;
  showTabs();showRows();
}
/** Обновляет счётчики фильтров по состоянию подбора. */
function showTabs(){
  let o=snapshot(order);
  let opts=[['all','Все',o.items.length],['matched','Подобраны',matches(o).length],['pending','В подборе',pending(o).length]];
  document.querySelector('#rowTabs').innerHTML=opts.map(([val,label,n])=>button('filter:'+val,label+` <span>${n}</span>`,'tab','aria-pressed="'+(filter===val)+'"')).join('');
}
/** Сопоставляет запрос и предложение в одной строке. */
function orderRow(i,j){
  const p=i.status==='pending';
  const estimate=order.invoice?null:order.estimate?.lines[i.id];
  const price=estimate?.unitPriceKopecks??i.unitPriceKopecks;
  const subtotal=estimate?.lineTotalKopecks??i.lineTotalKopecks;
  return `<tr class="${p?'pending':''}">
    <td class="num">${j+1}</td>
    <th scope="row"><div class="product-info">${pic(i.sourceItemId)}<div><span class="mobile-label">№ ${j+1} · В заявке</span>${productName(i)}</div></div></th>
    <td class="offer" data-col="Предложение поставщика">${p?`<span class="waiting">${icon('clock',16)}Ожидает подбора</span>`:esc(i.supplierName)+(i.supplierSku?`<small>${esc(i.supplierSku)}</small>`:'')}</td>
    <td class="right" data-col="Количество">${i.quantity} ${esc(i.unit)}</td>
    <td class="right" data-col="Цена за ед.">${price==null?'Уточняется':rub(price)}</td>
    <td class="right cost" data-col="Сумма">${subtotal==null?(estimate?'Вне расчёта':'Вне счёта'):rub(subtotal)}</td>
    <td data-col="Отгрузка" class="eta">${eta(i)}</td></tr>`;
}
/** Сохраняет исходную нумерацию товаров при фильтрации. */
function showRows(){
  const o=snapshot(order);
  let rows=o.items.map((i,j)=> ((filter==='all'||i.status===filter)&&described(i,search))?orderRow(i,j):'').join('');
  document.querySelector('#rowTable').innerHTML=rows?`<table class="positions" aria-label="Позиции и предложения">
    ${o.estimate&&!o.invoice?'<caption>Цены и суммы предварительные</caption>':''}<thead><tr>
    <th>№</th><th>В вашей заявке</th><th>Предложение поставщика</th><th class="right">Кол-во</th><th class="right">Цена за ед.</th><th class="right">Сумма</th><th class="eta">Отгрузка</th></tr></thead><tbody>${rows}</tbody></table>`:
    `<div class="empty">Подходящих позиций нет. ${button('resetRows','Показать все')}</div>`;
}

/** Показывает все известные реквизиты плательщика. */
function details(){
  const p=order.payer;
  const rows=[['Плательщик',p.name],['ИНН',p.inn],['КПП',p.kpp],['Адрес',p.address],['Эл. почта',p.email]];
  modal('Реквизиты покупателя',`<dl>${rows.filter(([,v])=>v).map(([t,v])=>`<div><dt>${t}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl><small>${esc(p.note)}</small>`);
}
/** Показывает один из предыдущих этапов исходной заявки. */
function changeStep(i){
  if(!order.locked)return;
  historyStep=i===2?null:i;filter='all';search='';drawOrder();
  document.querySelector('[aria-current=step]')?.focus({preventScroll:true});
}
/** Применяет фильтр и при необходимости прокручивает страницу к таблице. */
function changeRows(v,scroll){
  filter=v;
  if(scroll){search='';document.querySelector('#rowSearch').value=''}
  showTabs();showRows();
  document.querySelector(`[data-act="filter:${v}"]`)?.focus({preventScroll:true});
  if(scroll)document.querySelector('.items').scrollIntoView({block:'start'});
}
/** Копирует номер или предлагает выделить его вручную. */
async function copyNumber(){
  const n=order.number;
  try{await navigator.clipboard.writeText(n);signal('Номер заявки скопирован')}
  catch{modal('Номер заявки',`<input id="numberCopy" value="${n}" readonly aria-label="Номер заявки">`);document.querySelector('#numberCopy').select()}
}

/** Обрабатывает только локальные действия просмотра. */
export function orderAction(name, value) {
  if(!order) return;
  switch(name) {
    case 'payer': details(); break;
    case 'copy': copyNumber(); break;
    case 'step': changeStep(Number(value)); break;
    case 'present': changeStep(2); break;
    case 'filter': changeRows(value,false); break;
    case 'waiting': changeRows('pending',true); break;
    case 'resetRows': changeRows('all',true); break;
  }
}

document.addEventListener('input', event=>{
  if (order && event.target.id === 'rowSearch') {
    search = event.target.value;
    showRows();
  }
});
