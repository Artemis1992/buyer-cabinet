/** Рабочая ведомость сотрудника. В публикацию уходит только проверенная версия черновика. */
import {main,dialog,icon,esc,button,productName,pic,rub,matches,total,pending,eta,orderTitle,modal,signal} from './ui.js';
import {api} from './api.js';
import {variant} from './catalog.js';

let current;
let dirty=false;
export const unsaved=()=>dirty;

/** Не оставляет рабочие строки после выхода из учётной записи. */
export function clearWork(){
  current=null;
  dirty=false;
}

/** При повторном открытии сохраняет ручные изменения, пока не выбрана перезагрузка. */
export function showWork(order, keep=false){
  if(!keep || !current || order.number!==current.number){
    current=order;
    dirty=false;
    current.draft=Object.fromEntries(order.offers.map(v=>[v.lineId,fields(v)]));
    for(const item of current.items){
      item.variant=variant(item,current.productIds[item.id]);
      item.sourceItemId=item.variant?.sourceItemId;
    }
  }
  drawEditor(current);
}

/** Преобразует целые копейки в текст с десятичной запятой. */
function fields(source={}){
  const price=source.unitPriceKopecks;
  return {name:source.supplierName||'',sku:source.supplierSku||null,
    price:price ? Math.floor(price/100)+','+String(price%100).padStart(2,'0') : '',
    eta:source.shippingEta?.replace(/(?:\s+после оплаты[. ]*)+$/i,'')||''};
}
/** Менеджер редактирует только подготовку. Опубликованные суммы меняются после подтверждения. */
function priceKopecks(value){
  const s=String(value||'').trim().replace(',','.');
  if(!/^\d{1,12}(?:\.\d{1,2})?$/.test(s))return 0;
  const [whole,frac='']=s.split('.');
  return Number(whole)*100+Number(frac.padEnd(2,'0'));
}
/** Проверяет, что есть название и корректная положительная цена. */
function complete(v){return v&&v.name.trim().length&&priceKopecks(v.price)>0}
/** Пока менеджер не подтвердил счёт, сохраняется предыдущая версия предложения. */
function proposal(o){
  const items=o.items.map(i=>{
    const v=o.draft?.[i.id];
    if(i.status==='matched'||!complete(v))return {...i};
    const price=priceKopecks(v.price),eta=v.eta.trim().replace(/(?:\s+после оплаты[. ]*)+$/i,'');
    const g=i.variant||{},name=v.name.trim().replace(/\s+/g,' ');
    return {...i,status:'matched',supplierName:name,supplierSku:v.sku||(name===g.supplierName?g.supplierSku:null),
      unitPriceKopecks:price,lineTotalKopecks:price*i.quantity,shippingEta:eta?eta+' после оплаты':null};
  });
  return {...o,items};
}
/** Разрешает менять только ещё не выставленные позиции. */
function editorLine(o,i){
  const v=o.draft?.[i.id];
  const frozen=i.status==='matched';
  const data=productName(i);
  const left=`<div class="edit-title">${pic(i.sourceItemId)}<div>${data}<small>${i.quantity} ${esc(i.unit)}</small></div></div>`;
  let body='';
  if(frozen)body=`<div class="saved-offer">${esc(i.supplierName)}<small>Включено в выставленный счёт</small></div><b class="right">${rub(i.unitPriceKopecks)}</b><div>${eta(i)}</div><b class="right">${rub(i.quantity*i.unitPriceKopecks)}</b>`;
  else if(!v)body=`<div class="add-offer">${button('offer:'+i.id,icon('plus',16)+(i.variant?.supplierName?'Подобрать товар':'Указать товар вручную'),'link')}</div>`;
  else body=`<label><span>Товар поставщика</span><textarea aria-label="Товар поставщика" rows="2" maxlength="200" placeholder="Название товара" data-field="name">${esc(v.name)}</textarea></label>
    <label><span>Цена за ед., ₽</span><input maxlength="16" aria-label="Цена за единицу, ₽" inputmode="decimal" placeholder="0,00" data-field="price" value="${esc(v.price)}"></label>
    <label><span>Срок после оплаты</span><input maxlength="87" aria-label="Срок после оплаты" placeholder="Например, 3 дня" data-field="eta" value="${esc(v.eta)}"></label>
    <div class="line-result"><b class="right" id="line-${i.id}">${complete(v)?rub(priceKopecks(v.price)*i.quantity):'Уточняется'}</b>
       ${button('omit:'+i.id,'Исключить','subtle','title="Вернуть позицию в подбор и исключить из счёта"')}</div>`;
  return `<div class="edit-line" data-id="${i.id}">${left}${body}</div>`;
}
/** Настраивает действия менеджера для текущего этапа. */
function drawEditor(o){
  const fixed=!pending(o).length, open=o.assigned&&!fixed;
  const canFill=pending(o).some(i=>i.variant?.supplierName&&!o.draft[i.id]);
  main.innerHTML=`<section class="wrap editing">
    <div class="between edit-nav">${button('list','‹ Входящие')+button('refresh','Обновить')}</div>
    ${orderTitle(o)}
    <div class="between manager-tools">
      <div><h2>${fixed?'Все товары подобраны':o.assigned?'Подбор товаров':'Новая заявка'}</h2>
      <p>${fixed?'Счёт выставлен покупателю.':!o.assigned?'Возьмите заявку в работу, чтобы начать подбор.':'Проверьте товар и цену за единицу. Укажите срок отгрузки, если он известен.'}</p></div>
      ${fixed?button('list','Во входящие','btn secondary'):!o.assigned?button('begin:'+o.number,'Взять в работу','btn primary'):canFill?button('fill',icon('check')+'Подобрать по прайсу','btn secondary'):''}
    </div>
    ${!o.assigned&&!fixed?o.items.map(i=>`<div class="review-line">${pic(i.sourceItemId)}<span>${productName(i)}</span><b>${i.quantity} ${esc(i.unit)}</b></div>`).join(''):`
      <div class="edit-head edit-line"><span>В заявке</span><span>Товар поставщика</span><span>Цена за ед., ₽</span><span>Срок после оплаты</span><span class="right">Сумма</span></div>
      ${o.items.map(i=>editorLine(o,i)).join('')}`}
    ${open?`<div class="manager-bottom">
      <div><b id="draftTotal"></b><small id="draftHint"></small></div>
      ${button('draft','Сохранить черновик','btn secondary','id="saveDraft"')}
      ${button('issue',o.invoiceNumber?'Обновить счёт':'Выставить счёт','btn primary','id="issue"')}
    </div>`:''}</section>`;
  if(open)updateSummary(o);
}
/** Считает стоимость счёта в процессе подбора и проверяет заполненные строки. */
function updateSummary(o){
  const next=proposal(o),chosen=matches(next).length, added=chosen-matches(o).length;
  let bad=!Number.isSafeInteger(total(next));
  for(const i of pending(o)){
    let v=o.draft[i.id];if(!v)continue;
    const el=document.getElementById('line-'+i.id);
    if(el)el.textContent=complete(v)?rub(i.quantity*priceKopecks(v.price)):'Уточняется';
    if(!complete(v))bad=true;
  }
  document.querySelector('#draftTotal').textContent=`В счёте ${chosen} из ${next.items.length} · ${chosen?rub(total(next)):'Сумма уточняется'}`;
  document.querySelector('#draftHint').textContent=bad?'Укажите товар и цену больше нуля или исключите строку из счёта.':
    !added?'Для выставления счёта подберите товар.':chosen<next.items.length?'Остальные позиции останутся в подборе.':'Все позиции готовы.';
  document.querySelector('#saveDraft').disabled=bad||!dirty;
  document.querySelector('#issue').disabled=bad||!added;
}
/** Подтверждает только новые строки, сохраняя зафиксированные ранее товары. */
async function saveDraft(){
  const order=current;
  const offers=proposal(order).items.filter((i,j)=>i.status==='matched' && order.items[j].status==='pending')
    .map(i=>({lineId:i.id,supplierName:i.supplierName,supplierSku:i.supplierSku??null,
      shippingEta:i.shippingEta,unitPriceKopecks:i.unitPriceKopecks}));
  const saved=await api('manager/orders/'+order.number+'/draft',{expectedVersion:order.version,offers},'PUT');
  showWork(saved);
}

/** Показывает сумму и количество строк перед выставлением. */
function confirmInvoice(o){
  const next=proposal(o);
  if(matches(next).length===matches(o).length)return;
  modal(o.invoiceNumber?'Обновить счёт?':'Выставить счёт?',`<p>Заявка № ${o.number}</p>
      <div class="bill-check between">Включено ${matches(next).length} из ${o.items.length}<strong>${rub(total(next))}</strong></div>
      <p>${o.invoiceNumber?'Обновлённый PDF заменит предыдущую версию в кабинете.':'Покупатель увидит предложение и сможет скачать PDF.'} ${pending(next).length?'Неподобранные товары в сумму не входят.':''}</p>`,
      button('publish:'+o.number,'Подтвердить','btn primary'));
}

/** Все действия записи проходят серверную проверку роли и назначения. */
export async function workAction(action,id,route){
  if(action==='begin'){
    await api('manager/orders/'+id+'/start',{});
    return route('order/'+id, current?.number===id);
  }
  if(!current?.assigned)return;
  if(action==='draft'){
    await saveDraft();
    signal('Черновик сохранён');
  }else if(action==='issue'){
    if(dirty)await saveDraft();
    confirmInvoice(current);
  }else if(action==='publish'){
    const result=await api('manager/orders/'+current.number+'/invoice',{expectedVersion:current.version});
    dialog.close();
    showWork(result);
    signal('Счёт выставлен. Покупатель может скачать PDF.');
  }else if(['offer','omit','fill'].includes(action)){
    for(const item of pending(current)){
      if(action==='fill' && !current.draft[item.id] && item.variant?.supplierName)
        current.draft[item.id]=fields(item.variant);
      if(String(item.id)!==id)continue;
      if(action==='offer')current.draft[id]=fields(item.variant);
      if(action==='omit')delete current.draft[id];
    }
    dirty=true;
    drawEditor(current);
    if(action==='offer')document.querySelector(`[data-id="${id}"] textarea`)?.focus();
  }
}
main.addEventListener('input',event=>{
  const field=event.target.dataset.field;
  if(!field||!current)return;
  const id=event.target.closest('[data-id]').dataset.id;
  current.draft[id][field]=event.target.value;
  if(field==='name')current.draft[id].sku=null;
  dirty=true;
  updateSummary(current);
});
