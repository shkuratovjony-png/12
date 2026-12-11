"""Opt-in independent browser entry for the existing Sovpali account.

This is a non-commerce staging surface. Native Telegram authentication and
existing bot/matching logic are untouched. A browser session is issued only
after verified Telegram OIDC; no header, user ID, or signed link alone grants
access. All browser API calls require same-origin POST and a live session.
"""
import os
import secrets
from flask import abort, g, request, redirect, make_response
import main_web_login as login

ORIGIN="https://digital-skill.ru"
GUEST="__Host-sovpali_main_login"
HEADER="X-Sovpali-Web"
ALLOWED=frozenset({
    "/s/app/api/cabinet","/s/app/api/pair","/s/app/api/browse/skip",
    "/s/app/api/profile","/s/app/api/onboarding","/s/app/api/onboarding/save",
    "/s/app/api/onboarding/finish","/s/app/api/natal-extra",
    "/s/app/api/photo/upload","/s/app/api/photo/choose","/s/app/api/photo/telegram-preview",
    "/s/app/api/intro/close",
    "/s/web/auth/logout",
})

def web_requested():
    return request.headers.get(HEADER)=="1"

def identity():
    if not web_requested():return None
    account=getattr(g,"sovpali_web_account",None)
    if account is None:abort(401)
    return account

def bot_args(ns):
    return ("",str(ns.get("TOKEN") or ""),"")

def valid_host():
    return request.host.lower()==ORIGIN.split("://",1)[1]

def guest():
    return login.cookie_value(request.headers.get("Cookie",""),GUEST)

def account_token():
    return login.cookie_value(request.headers.get("Cookie",""),login.ACCOUNT_COOKIE)

def set_guest(response,token):
    response.set_cookie(GUEST,token,max_age=600,secure=True,httponly=True,samesite="Lax",path="/")
    return response

def safe(response):
    response.headers["Cache-Control"]="private, no-store"
    response.headers["Referrer-Policy"]="no-referrer"
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["X-Frame-Options"]="DENY"
    response.headers["X-Robots-Tag"]="noindex,nofollow"
    return response

def login_page(error=False):
    note="<p>Не удалось выполнить вход. Попробуй ещё раз.</p>" if error else ""
    return safe(make_response("""<!doctype html><html lang="ru"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Совпали · Вход</title><style>
html,body{margin:0;min-height:100%;font:16px/1.5 system-ui;color:#422f3a;background:#fff8fb}
main{max-width:380px;margin:12vh auto 0;padding:24px;text-align:center}h1{font-size:38px;color:#a95d80}
a{display:block;background:#a95d80;color:white;text-decoration:none;padding:15px;border-radius:20px;font-weight:650}
p{margin:18px 0;color:#745667}small{color:#745667}</style></head>
<body><main><h1>♡ совпали.</h1><h2>Твоя история начинается</h2>
<p>Войди через Telegram, чтобы открыть свою анкету или создать новую. Приложение работает на отдельном сайте.</p>
"""+note+"""<a href="/s/web/auth/start">Войти через Telegram</a>
<p><small>Проверочная версия. Оплата пока отключена. Никаких подписок и разрешений на рассылки при входе.</small></p></main></body></html>"""))

def attach(app,ns,render):
    if os.environ.get("SOVPALI_WEB_MAIN_ENABLED")!="1":
        return
    db=ns["db"]
    with db() as c:login.setup(c)

    def current():
        if not valid_host() or not login.enabled(*bot_args(ns)):return None
        with db() as c:return login.session(c,account_token())

    @app.before_request
    def guard_web_api():
        if not web_requested():return None
        if not valid_host() or request.headers.get("Origin")!=ORIGIN or request.headers.get("Sec-Fetch-Site","") in {"cross-site","same-site"}:
            abort(403)
        if request.method!="POST" or request.path not in ALLOWED:
            return safe(make_response({"message":"Эта функция пока недоступна в веб-версии."},403))
        account=current()
        if not account:abort(401)
        g.sovpali_web_account=account

    @app.get("/s/web")
    def web_home():
        if not valid_host():abort(404)
        if not login.enabled(*bot_args(ns)):
            return safe(make_response("Веб-вход пока не настроен.",503))
        if not current():return login_page(request.args.get("login_error")=="1")
        return safe(render({"web_mode":True,"cabinet_auth_path":"/s/app/api/cabinet"}))

    @app.get("/s/web/auth/start")
    def web_login_start():
        if not valid_host() or not login.enabled(*bot_args(ns)):abort(404)
        token=guest() or secrets.token_urlsafe(24)
        try:
            with db() as c:
                target=login.begin(c,token,ORIGIN,{},*bot_args(ns))
            return set_guest(safe(redirect(target,code=303)),token)
        except login.LoginError:return safe(redirect("/s/web?login_error=1",code=303))

    @app.get("/s/web/auth/callback")
    def web_login_callback():
        if not valid_host() or not login.enabled(*bot_args(ns)):abort(404)
        query=request.args.to_dict(flat=False)
        try:
            with db() as c:attempt=login.consume(c,guest(),query)
            claims=login.exchange(attempt,query,ORIGIN,*bot_args(ns))
            with db() as c:token=login.create_session(c,claims,account_token())
            response=safe(redirect("/s/web",code=303))
            response.set_cookie(login.ACCOUNT_COOKIE,token,max_age=login.SESSION_TTL,secure=True,httponly=True,samesite="Lax",path="/")
            response.delete_cookie(GUEST,path="/",secure=True,httponly=True,samesite="Lax")
            return response
        except (login.LoginError,ValueError):
            return safe(redirect("/s/web?login_error=1",code=303))

    @app.post("/s/web/auth/logout")
    def web_logout():
        if not web_requested():abort(403)
        identity()
        with db() as c:login.revoke(c,account_token())
        response=safe(make_response({"ok":True},200))
        response.delete_cookie(login.ACCOUNT_COOKIE,path="/",secure=True,httponly=True,samesite="Lax")
        return response
