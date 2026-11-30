"""Build-time Amvera-specific polling and health wiring. Render remains unchanged."""
from pathlib import Path
p=Path("app.py")
s=p.read_text(encoding="utf-8")
old="""    if BASE_URL:
        kw={'url':BASE_URL+'/telegram/webhook','drop_pending_updates':False}
        if WEBHOOK_SECRET: kw['secret_token']=WEBHOOK_SECRET
        await bot.bot.set_webhook(**kw)
"""
new="""    if os.getenv('SOVPALI_TELEGRAM_TRANSPORT')=='polling':
        if bot.updater is None:
            raise RuntimeError('Telegram polling updater missing')
        await bot.updater.start_polling(drop_pending_updates=False,allowed_updates=Update.ALL_TYPES,timeout=20,bootstrap_retries=0)
        info=await bot.bot.get_webhook_info()
        if info.url:
            raise RuntimeError('Telegram webhook not removed')
        print('SOVPALI_POLLING_STARTED',flush=True)
    elif BASE_URL:
        kw={'url':BASE_URL+'/telegram/webhook','drop_pending_updates':False}
        if WEBHOOK_SECRET: kw['secret_token']=WEBHOOK_SECRET
        await bot.bot.set_webhook(**kw)
"""
assert s.count(old)==1,"Unexpected webhook initialization"
s=s.replace(old,new)
old="def webhook():\n"
assert s.count(old)==1,"Unexpected webhook handler"
s=s.replace(old,old+"    if os.getenv('SOVPALI_TELEGRAM_TRANSPORT')=='polling': return ('polling enabled',410)\n")
marker="if __name__=='__main__':"
assert s.count(marker)==1,"Unexpected application main"
s=s.replace(marker,"""# Final cutover health is read-only and discloses no secret or user data.
def _amvera_production_health():
    try:
        with db() as c:
            c.execute('SELECT 1').fetchone()
        db_ok=True
    except Exception:
        db_ok=False
    from ozon_web_checkout import _sales_ready
    polling=bool(bot.updater and bot.updater.running)
    active=ready.is_set() and polling and db_ok
    return {'ok':active,'mode':'active-amvera','bot':active,'database':db_ok,
            'transport':'polling','payments':bool(active and _sales_ready())},(200 if active else 503)
app.view_functions['health']=_amvera_production_health

"""+marker,1)
compile(s,"app.py","exec")
p.write_text(s,encoding="utf-8")
print("SOVPALI_AMVERA_POLLING_PATCH_OK",flush=True)
