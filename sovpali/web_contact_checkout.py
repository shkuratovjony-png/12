"""Separate first paid product: web-initiated 100-RUB introduction.

Feature-flagged off until verified delivery, fallback and checkout terms are
fully tested. Never sells a Telegram in-app invoice and never discloses a
contact without the other person's explicit consent.
"""
import html
import os
import secrets
import asyncio
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from flask import abort, make_response, request, session, redirect
from web_product_access import available_intro_credit
from pair_web import _load as load_pair_token
from web_product_access import ensure_schema, premium_active

def live():
    return os.getenv("SOVPALI_WEB_CONTACTS_LIVE", "0") == "1"

def _pair(ns, token):
    if not isinstance(token,str) or len(token)>1200:abort(404)
    try:
        viewer,target=load_pair_token(token,ns["FLASK_SECRET"])
    except Exception:
        abort(404)
    if viewer == target:abort(404)
    viewer_profile,target_profile=ns["profile"](viewer),ns["profile"](target)
    if not viewer_profile or not target_profile:abort(404)
    if not ns["eligible"](viewer_profile,target_profile):abort(404)
    for uid in (viewer,target):
        obj=ns["user"](uid)
        if not obj or int(obj["is_banned"]):abort(404)
    return viewer,target,viewer_profile,target_profile

def _receipt_page(buyer,target,free,ready,csrf,token,credit=False):
    name=html.escape(str(target["name"])[:55])
    city=html.escape(str(target["city"])[:55])
    status=("Доступный запрос сохранён: выбирай другую пару без доплаты, пока один человек не согласится."
            if credit else
            "У тебя Premium: отдельная оплата не нужна." if free else
            "Сервис оплаты доступен. Ты увидишь точную сумму на странице Ozon Pay." if ready else
            "Оплата временно недоступна. Запрос не отправлен и деньги не списаны.")
    form=('<p>Оформить знакомство можно в подтверждённом профиле Mini App.</p>'
          '<a href="https://t.me/sovpalibot_bot">Открыть «Совпали» в Telegram</a>')
    return ('''<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>Открыть знакомство · Совпали</title><style>
*{box-sizing:border-box}body{margin:0;min-height:100vh;color:#f7ebee;background:radial-gradient(ellipse at 10% 2%,#6a354b60,transparent 54%),#17111a;font:15px/1.65 system-ui,Arial}
header{padding:22px 6%;border-bottom:1px solid #ffffff2b;font-size:26px;font-weight:750}header span{color:#ecb5bc}
main{max-width:680px;margin:auto;padding:55px 6% 85px}h1{font-size:clamp(44px,8vw,70px);line-height:1.04;letter-spacing:-.06em}h1 em{font-family:Georgia,serif;font-weight:400;color:#ecb5bc}
.intro{font-size:17px;color:#dccbd4}.card{border:1px solid #ffffff35;background:#ffffff0a;padding:28px;margin-top:28px}
.price{font-size:48px;font-weight:700;color:#f4c0c6;margin:5px 0 20px}li{margin:12px 0}label{cursor:pointer}
.methods{display:flex;gap:22px;margin:25px 0}input{accent-color:#efb5ba}button{background:#e8aeb8;padding:18px 24px;width:100%;border:0;color:#271820;font:700 15px system-ui;cursor:pointer}
button:disabled{opacity:.5;cursor:not-allowed}.note{color:#c0acb6;font-size:12px}a{color:#f5c1c5}
</style></head><body><header>♡ совпали<span>.</span></header><main>
<p class="note">ПЕРСОНАЛЬНОЕ ЗНАКОМСТВО · ВЕБ-СЕРВИС</p><h1>Первый шаг<br><em>навстречу.</em></h1>
<p class="intro">Предложи знакомство: <b>''' + name + '''</b>, '''+city+'''.</p>
<div class="card"><div class="note">ЗАПРОС НА ЗНАКОМСТВО</div><div class="price">''' + ("0 ₽" if free else "100 ₽") + '''</div>
<ul><li>После подтверждения платежа запрос отправится второй стороне.</li>
<li>Контакт откроется только при её добровольном согласии.</li>
<li>Если человек откажет или не ответит в течение 24 часов, ты сможешь выбрать другую пару без доплаты. Оплаченный запрос действует до первого согласия на знакомство. Возврат денег — по условиям оферты.</li></ul>
<p class="note">'''+html.escape(status)+'''</p>'''+form+'''<p class="note">Оформляя заказ, ты подтверждаешь согласие с условиями покупки. Сервис не гарантирует взаимности.</p>
<p><a href="/billing/premium/''' + html.escape(token,quote=True) + '''">Узнать про Premium · 1 200 ₽ / 30 дней</a></p></div></main></body></html>''')

def register_contact_product(app,ns):
    db=ns["db"]
    ensure_schema(db)
    ns["web_contact_validate"] = lambda token: _pair(ns,token)
    ns["web_contact_live"] = live
    ns["web_premium_active"] = lambda uid: premium_active(db, uid)
    def credit_available(uid):
        # Restore vouchers after any unanswered 24-hour request even if the
        # periodic reconciliation has not run yet.
        cleanup=ns.get("ip_cleanup_expired")
        if callable(cleanup):cleanup()
        return bool(available_intro_credit(db,uid))
    ns["web_contact_credit_available"] = credit_available

    @app.get("/billing/contact/<token>")
    def web_contact_checkout(token):
        v,c,a,b=_pair(ns,token)
        # This page can be opened by a Telegram deep link, but is a
        # standalone website purchase, not a Telegram in-app checkout.
        previous=ns.get("cr_between")
        row=previous(v,c) if callable(previous) else None
        if row and str(row["status"]) in ("pending","accepted"):
            return _no_cache(make_response(
                "<!doctype html><meta charset='utf-8'><h2>Запрос уже существует</h2>"
                "<p>Повторно оплачивать его не нужно.</p>"
                "<a href='/s'>На сайт «Совпали»</a>"))
        if session.get("billing_product_context")!="contact:"+token:
            session["billing_nonce"]=secrets.token_urlsafe(32)
        session["billing_product_context"]="contact:"+token
        session["billing_pair_token"]=token
        session["billing_csrf"]=session.get("billing_csrf") or secrets.token_urlsafe(32)
        # Bank purchases require account ownership, not only a forwardable link.
        claim=ns.get("web_owner_claim")
        if not callable(claim) or not claim(v):
            abort(403)
        credit=credit_available(v)
        free=premium_active(db,v) or credit
        ready=bool(ns.get("web_checkout_ready",lambda:False)()) and live()
        return _no_cache(make_response(_receipt_page(
            v,b,free,ready,session["billing_csrf"],token,credit)))

    @app.post("/billing/contact/redeem/<token>")
    def redeem_web_contact(token):
        _pair(ns,token)
        return _no_cache(make_response("Открой «Совпали» в Telegram, чтобы использовать сохранённое право. Повторно платить не нужно.",409))

def _no_cache(resp):
    resp.headers["Cache-Control"]="private,no-store"
    resp.headers["Referrer-Policy"]="no-referrer"
    resp.headers["X-Robots-Tag"]="noindex,nofollow"
    resp.headers["X-Content-Type-Options"]="nosniff"
    return resp
