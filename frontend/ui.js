/** Общие элементы «Потока», безопасный вывод значений и действия с документом. */
const header = document.querySelector('#header');
const main = document.querySelector('#workspace');
const dialog = document.querySelector('#dialog');
const toast = document.querySelector('#toast');
const paths = {
  plus:'M5 12h14M12 5v14', minus:'M5 12h14', x:'M6 6l12 12M6 18 18 6', down:'m6 9 6 6 6-6',
  user:'M20 21v-2a5 5 0 0 0-5-5H9a5 5 0 0 0-5 5v2M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0',
  people:'M15 21v-1a6 6 0 0 0-6-6H8a6 6 0 0 0-6 6v1M12.5 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0m4-3a4 4 0 0 1 0 7m1.5 4q4 1 4 6',
  copy:'M10 8h9q2 0 2 2v9q0 2-2 2h-9q-2 0-2-2v-9q0-2 2-2M4 16q-1 0-1-2V5q0-2 2-2h9q2 0 2 1',
  file:'M14 2H6q-2 0-2 2v16q0 2 2 2h12q2 0 2-2V8zm0 0v6h6M8 13h8M8 17h5',
  invoice:'M12 3v12m-5-5 5 5 5-5M4 15v4q0 2 2 2h12q2 0 2-2v-4',
  check:'m4.9 12.2 4.6 4.4 9.6-10',
  search:'M18 10.6a7.4 7.4 0 1 1-14.8 0 7.4 7.4 0 1 1 14.8 0ZM16 16l5 5',
  office:'M3 21h18M5 21V4q0-1 1-1h8q1 0 1 1v17m0-12h4q1 0 1 1v11M8 7h.5M11 7h.5M8 11h.5M11 11h.5M8 15h.5M11 15h.5',
  redo:'M3 10a9 9 0 1 1 1 7M3 4v6h6',
  trash:'M3 6h18m-15 0 1 14q0 1 1 1h8q1 0 1-1l1-14M9 6V3h6v3M10 10v7m4-7v7',
  cart:'M3 4h2l3 12h11l2-9H6M10 20a1 1 0 1 1-2 0 1 1 0 1 1 2 0m9 0a1 1 0 1 1-2 0 1 1 0 1 1 2 0',
  pencil:'m3 21 5-1L21 7l-4-4L4 16zM14 6l4 4',
  clock:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2',
  filter:'M3 7h10m4 0h4M3 17h4m4 0h10M17 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0M11 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  info:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 11v5m0-9v.3'
};
/** Рисует компактный знак действия. */
function icon(key,size=18){
  return `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[key]}"/></svg>`;
}
/** Учитывает спецсимволы в названиях, введённых сотрудником. */
function esc(s){
  return String(s??'').replace(/[&<>"']/g,v=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[v]));
}
/** Отображает деньги, сохраняя целые копейки при расчёте. */
function rub(n){
  const cents=Math.abs(n%100);
  return Math.floor(n/100).toLocaleString('ru-RU')+(cents?','+String(cents).padStart(2,'0'):'')+' ₽';
}
/** Поясняет, почему предварительный итог может вырасти. */
export function estimateWarning(count){
  const subject=count===1?'Стоимость одной позиции уточняется.':'Есть позиции без цены.';
  return subject+' Итоговая сумма может измениться.';
}

/** Выбирает окончание слова по количеству строк. */
function qtyWord(n){return (n%100>=11&&n%100<=14)?'позиций':({1:'позиция',2:'позиции',3:'позиции',4:'позиции'}[n%10]||'позиций')}
/** Возвращает количество позиций с подписью. */
function countText(n){return n+' '+qtyWord(n)}
/** Связывает элемент управления с именем действия. */
function button(action,text,kind='link',attrs=''){
  return `<button type="button" class="${kind}" data-act="${esc(action)}" ${attrs}>${text}</button>`;
}
/** Оставляет длину трубы и метры на одной строке. */
function productName(i){return esc(i.clientName).replace(/(\d) м$/, '$1 м')}
/** Подставляет изображение по идентификатору позиции. */
function pic(id){return Number.isInteger(id) && id>=1 && id<=10 ? `<img class="product" src="./assets/products/${id}.webp" alt="" width="70" height="55">` : '<span class="product manual-icon" aria-hidden="true">'+icon("pencil")+'</span>'}
/** Показывает короткое подтверждение выполненного действия. */
function signal(text){
  clearTimeout(signal.timer);toast.textContent=text;toast.classList.add('visible');
  signal.timer=setTimeout(()=>toast.classList.remove('visible'),3400);
}
const steps=['Заявка получена','Подбор товаров','Часть подобрана','Всё подобрано'];
const matches=o=>o.items.filter(i=>i.status==='matched');
const total=o=>matches(o).reduce((sum,i)=>sum+i.quantity*i.unitPriceKopecks,0);
const pending=o=>o.items.filter(i=>i.status==='pending');
/** Определяет этап обработки заявки независимо от оплаты. */
function phase(o){
  return !o.started?0:!matches(o).length?1:pending(o).length?2:3;
}
const wordmark=`<svg width="37" height="33" viewBox="0 0 37 33" fill="none" aria-hidden="true">
<path stroke="#90ECC3" stroke-width="5.6" d="M3 31v-9C3 10 10 3 22 3h13M12 31v-9c0-6 4-10 10-10h13M21 31v-8q0-2 2-2h12"/></svg><span>Поток</span>`;
/** Выводит номер и кнопку копирования. */
function orderTitle(o){
  return `<h1>Заявка № ${o.number} ${button('copy',icon('copy',19),'copy','title="Скопировать номер" aria-label="Скопировать номер заявки"')}</h1>`;
}
/** Связывает скачивание с номером конкретной заявки. */
function downloadBtn(o,kind='btn primary'){
  return button('download:'+o.number,icon('invoice',19)+' Скачать счёт PDF',kind);
}
/** Учитывает варианты написания диаметра и лишние пробелы. */
function norm(str){return String(str).toLowerCase().replaceAll('ду','dn').replaceAll('ё','е').replace(/(\d+)\s*000\s*мм/g,'$1м').replace(/[,\s]/g,'')}
/** Ищет совпадения в двух наименованиях и артикуле. */
function described(i,query){
  return !query||norm([i.clientName,i.supplierName,i.supplierSku].join(' ')).includes(norm(query));
}
/** Разделяет срок отгрузки и условие его отсчёта. */
function eta(i){
  const text=i.shippingEta||'';
  if(!text)return '<span class="muted">Уточняется</span>';
  return esc(text.replace(/ после оплаты$/,'').replace(/(\d)-(\d)/g,'$1–$2'))+(text.endsWith('после оплаты')?'<small>после оплаты</small>':'')
}
let lastFocus=null;
/** Открывает диалог и запоминает элемент для возврата фокуса. */
function modal(title,content,submit=''){
  lastFocus=document.activeElement;
  dialog.innerHTML=`<div class="between"><h2 id="dialogTitle">${title}</h2>${button('close',icon('x',22),'copy','aria-label="Закрыть"')}</div>
    <div class="modal-content">${content}</div>${submit?`<div class="actions">${button('close','Отмена','btn secondary')}${submit}</div>`:''}`;
  dialog.showModal();
}
dialog.addEventListener('close',()=>{if(lastFocus?.isConnected)lastFocus.focus({preventScroll:true})});
dialog.addEventListener('click',e=>{if(e.target===dialog&&e.clientX!==0){const r=dialog.getBoundingClientRect();if(e.clientX<r.left||e.clientY<r.top||e.clientX>r.right||e.clientY>r.bottom)dialog.close()}});
const urls = new Set();

/** Убирает ссылки на ранее полученные документы при завершении сеанса. */
function release() {
  for (const url of urls) URL.revokeObjectURL(url);
  urls.clear();
  dialog.close();
  dialog.replaceChildren();
  lastFocus = null;
  toast.textContent = '';
  toast.classList.remove('visible');
}

/** Проверяет ответ до создания ссылки на скачивание. */
function saveFile(bytes, filename) {
  const decoder = new TextDecoder();
  if (decoder.decode(bytes.slice(0,5)) !== '%PDF-' || !decoder.decode(bytes.slice(-1024)).includes('%%EOF')) {
    throw new Error('Некорректный PDF');
  }
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([bytes], {type:'application/pdf'}));
  urls.add(link.href);
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => { URL.revokeObjectURL(link.href); urls.delete(link.href); }, 30000);
}

export {header, main, dialog, icon, esc, rub, countText, button, productName, pic, signal, steps,
  matches, total, pending, phase, wordmark, orderTitle, downloadBtn, norm, described, eta, modal,
  release, saveFile};
