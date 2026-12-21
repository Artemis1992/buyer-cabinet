/** Публичные ресурсы читаются по относительным путям на домене страницы. */
async function readFile(path) {
  const response = await fetch(new URL(path, import.meta.url), {cache:'no-store'});
  if (!response.ok) throw new Error('Ресурс недоступен');
  return response;
}

/** Сверяет заявки, привязки изделий и суммы без округления и подмены пустой цены нулём. */
export function checkSource(order, variants) {
  const rows=order.items;
  const map=new Map(variants.map(v=>[v.sourceItemId,v]));
  const unique=new Set(rows.map(item=>item.id));
  if (order.number!=='853933' || order.invoice?.number!=='DEMO-853933' ||
      order.currency!=='RUB'||order.paymentStatus!=='unpaid'||!order.payer?.name||
      rows.length!==10||order.totalCount!==10||unique.size!==10||map.size!==10||variants.length!==10)
    throw new Error('Некорректные реквизиты или состав');
  let total=0, ready=0;
  for (const item of rows) {
    if (!Number.isSafeInteger(item.id)||item.id<1||item.id>10||!map.has(item.id)||
        !item.clientName?.trim()||!item.unit?.trim()||
        !Number.isSafeInteger(item.quantity)||item.quantity<=0) throw new Error('Неизвестная позиция');
    if (item.id===10) {
      if (item.status!=='pending'||item.quantity!==4||
          [item.unitPriceKopecks,item.lineTotalKopecks,item.supplierName,item.supplierSku,item.shippingEta].some(v=>v!==null))
        throw new Error('Ошибка в ожидающей позиции');
      continue;
    }
    if (item.status!=='matched'||!item.supplierName?.trim()||
        !Number.isSafeInteger(item.unitPriceKopecks)||item.unitPriceKopecks<=0||
        !Number.isSafeInteger(item.lineTotalKopecks)||item.quantity*item.unitPriceKopecks!==item.lineTotalKopecks)
      throw new Error('Ошибка в предложении');
    total+=item.lineTotalKopecks;
    ready++;
  }
  if (total!==13178600||total!==order.totalKopecks||ready!==9||ready!==order.processedCount)
    throw new Error('Ошибка в сумме');
  return map;
}

/** Загружает данные и доступные параметры параллельно. */
export async function loadSource() {
  const [order,variants]=await Promise.all(
    ['./materials/order.json', './catalog-map.json'].map(async path=>(await readFile(path)).json())
  );
  return [order,checkSource(order,variants)];
}

/** Возвращает неизменённые байты исходного документа после проверки формата. */
export async function readOriginalInvoice() {
  const response=await readFile('./materials/invoice-demo.pdf');
  if(response.headers.get('content-type')?.split(';')[0]!=='application/pdf')throw new Error('Неверный тип документа');
  const bytes=new Uint8Array(await response.arrayBuffer());
  if (new TextDecoder().decode(bytes.slice(0,5))!=='%PDF-' ||
      !new TextDecoder().decode(bytes.slice(-1024)).includes('%%EOF'))
    throw new Error('Документ недоступен');
  const hash=await crypto.subtle.digest('SHA-256',bytes);
  const hex=Array.from(new Uint8Array(hash),n=>n.toString(16).padStart(2,'0')).join('');
  if(hex!=='2ef1a0789df8505bd1e3615409a79b0af3f1978f07ba7931021730a383d8c7fd')
    throw new Error('Документ изменён');
  return bytes;
}
