"""Small independent external checkout page, with no external assets or secrets."""
from flask import make_response
VERSION="amvera-checkout-20261202-2"

def checkout_shell():
    markup="""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow"><meta name="theme-color" content="#fff8fb">
<title>Совпали · Оплата</title><style>
html,body{margin:0;min-height:100%;background:#fff8fb;color:#422f3a;font:16px/1.5 system-ui,-apple-system,sans-serif}
main{box-sizing:border-box;min-height:100vh;max-width:480px;margin:auto;padding:28px;display:flex;flex-direction:column;justify-content:center;text-align:center;align-items:center}
strong{font-size:30px;color:#aa607d}h1{font-size:23px;margin:18px 0 0}p{margin:14px 0}
a,button{box-sizing:border-box;width:100%;border:0;border-radius:20px;padding:13px 20px;background:#aa607d;color:white;font:inherit;text-decoration:none;cursor:pointer;margin-top:8px}
a[hidden],button[hidden]{display:none}a.secondary{background:transparent;color:#aa607d}
.spinner{width:26px;height:26px;border:3px solid #edd3df;border-top-color:#aa607d;border-radius:50%;animation:spin 1s linear infinite;margin:22px}
@keyframes spin{to{transform:rotate(360deg)}}@media(prefers-reduced-motion:reduce){.spinner{animation:none}}
</style></head><body><main data-checkout-version="amvera-checkout-20261202-2">
<strong>♡ совпали.</strong><div id="spinner" class="spinner" aria-hidden="true"></div>
<h1 id="title">Открываем оплату</h1><p id="status" role="status" aria-live="polite">Подключаемся к Ozon Pay. Подожди немного.</p>
<a id="bank-link" hidden rel="noreferrer">Перейти к оплате Ozon</a>
<button id="retry" hidden type="button">Проверить заказ ещё раз</button>
<a class="secondary" href="https://t.me/sovpalibot_bot">Вернуться в «Совпали»</a>
<noscript><p>Для безопасного оформления оплаты включи JavaScript и открой ссылку заново из Telegram.</p></noscript>
</main><script>
(function(){
var title=document.getElementById('title'),status=document.getElementById('status'),spinner=document.getElementById('spinner'),retry=document.getElementById('retry'),link=document.getElementById('bank-link'),busy=false;
function showError(message,canRetry){title.textContent='Не удалось открыть оплату';status.textContent=message;spinner.hidden=true;spinner.style.display='none';retry.hidden=!canRetry;}
function trusted(raw){try{var u=new URL(raw);return u.protocol==='https:'&&!u.username&&!u.password&&!u.port&&!u.hash&&(u.hostname==='qr.nspk.ru'||u.hostname.endsWith('.ozon.ru')||u.hostname.endsWith('.ozonpay.ru'))&&u.pathname.length>0;}catch(e){return false;}}
function start(){
 if(busy)return;busy=true;retry.hidden=true;link.hidden=true;spinner.hidden=false;spinner.style.display='block';
 title.textContent='Открываем оплату';status.textContent='Подключаемся к Ozon Pay. Подожди немного.';
 var controller=typeof AbortController==='function'?new AbortController():null;
 var done=false;
 var deadline=setTimeout(function(){if(done)return;done=true;busy=false;if(controller)controller.abort();showError('Банк отвечает дольше обычного. Если оплата уже была совершена, не плати повторно. Проверь заказ в Telegram.',false);},25000);
 var options={method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:'{}'};
 if(controller)options.signal=controller.signal;
 fetch(location.pathname,options).then(function(r){return r.json().then(function(data){return {ok:r.ok,status:r.status,data:data};});}).then(function(result){
  if(done)return;done=true;clearTimeout(deadline);busy=false;
  if(!result.ok){showError(result.data.message||'Банк не подтвердил создание заказа. Проверь статус в Telegram.',result.data.retryable===true);return;}
  if(!trusted(result.data.url)){showError('Банк не вернул безопасную ссылку. Вернись в Telegram.',false);return;}
  spinner.hidden=true;spinner.style.display='none';title.textContent='Платёжная страница готова';status.textContent='Если Ozon не откроется автоматически, нажми кнопку ниже.';
  link.href=result.data.url;link.hidden=false;
  // One automatic transition per page/ticket. If the user returns, keep
  // the explicit button instead of bouncing between Telegram and the bank.
  var key='sovpali-checkout-opened:'+location.pathname,opened=false;
  try{opened=sessionStorage.getItem(key)==='1';sessionStorage.setItem(key,'1');}catch(e){}
  if(!opened)setTimeout(function(){location.replace(link.href);},350);
 }).catch(function(){if(done)return;done=true;clearTimeout(deadline);busy=false;showError('Соединение прервалось. Проверь статус заказа в Telegram. Если ты уже оплатил, повторно не плати.',false);});
}
retry.addEventListener('click',start);start();
})();</script></body></html>"""
    response=make_response(markup)
    response.headers["Cache-Control"]="private, no-store"
    response.headers["Referrer-Policy"]="no-referrer"
    response.headers["X-Content-Type-Options"]="nosniff"
    return response
