"""Build-time Amvera-specific polling. Locate the real Telegram startup AST."""
from pathlib import Path
import ast
p=Path("app.py")
s=p.read_text(encoding="utf-8")
tree=ast.parse(s)
starts=[n for n in ast.walk(tree) if isinstance(n,ast.AsyncFunctionDef) and n.name=="start_bot"]
assert len(starts)==1,"Unexpected bot startup function"
start=starts[0]
stmts=[]
for n in ast.walk(start):
    if isinstance(n,(ast.Expr,ast.Assign,ast.AnnAssign)):
        calls=[c for c in ast.walk(n) if isinstance(c,ast.Call) and isinstance(c.func,ast.Attribute) and c.func.attr=="set_webhook"]
        if calls:stmts.append(n)
assert len(stmts)==1,"Unexpected set_webhook statement count"
stmt=stmts[0]
lines=s.splitlines(keepends=True)
original=lines[stmt.lineno-1:stmt.end_lineno]
indent=" "*stmt.col_offset
assert original[0].startswith(indent),"Unexpected startup indent"
# Preserve the original registration branch verbatim for any non-Amvera use.
polling=[
    "if os.getenv('SOVPALI_TELEGRAM_TRANSPORT')=='polling':",
    "    if bot.updater is None:",
    "        raise RuntimeError('Telegram polling updater missing')",
    "    await bot.updater.start_polling(drop_pending_updates=False,allowed_updates=Update.ALL_TYPES,timeout=20,bootstrap_retries=0)",
    "    info=await bot.bot.get_webhook_info()",
    "    if info.url:",
    "        raise RuntimeError('Telegram webhook not removed')",
    "    print('SOVPALI_POLLING_STARTED',flush=True)",
    "else:",
]
replacement=[indent+line+"\n" for line in polling]+["    "+line for line in original]
lines[stmt.lineno-1:stmt.end_lineno]=replacement
s="".join(lines)
# Disable the legacy webhook HTTP handler in polling mode.
tree=ast.parse(s)
handlers=[n for n in ast.walk(tree) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name=="webhook"]
assert len(handlers)==1,"Unexpected webhook handler count"
handler=handlers[0]; first=handler.body[0];lines=s.splitlines(keepends=True)
lines.insert(first.lineno-1," "*first.col_offset+"if os.getenv('SOVPALI_TELEGRAM_TRANSPORT')=='polling': return ('polling enabled',410)\n")
s="".join(lines)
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
            'transport':'polling','menu_verified':bool(globals().get('AMVERA_MENU_VERIFIED',False)),'payments':bool(active and _sales_ready())},(200 if active else 503)
app.view_functions['health']=_amvera_production_health

"""+marker,1)
# Verify actual default and chat-specific Telegram menu settings, not just
# a successful API setter. No messages are sent to any user.
anchor="    ready.set()\n"
assert s.count(anchor)==1,"Unexpected menu sync insertion anchor"
s=s.replace(anchor,"""    if os.getenv('SOVPALI_TELEGRAM_TRANSPORT')=='polling':
        try:
            from amvera_menu_repair import sync_existing
            globals()['AMVERA_MENU_VERIFIED']=await sync_existing(bot.bot,globals())
        except Exception as exc:
            globals()['AMVERA_MENU_VERIFIED']=False
            print('SOVPALI_MENU SYNC_ERROR',type(exc).__name__,flush=True)
"""+anchor,1)
s=s.replace(anchor,anchor+"""    if os.getenv('SOVPALI_TELEGRAM_TRANSPORT')=='polling':
        from amvera_payment_audit import audit_pending
        threading.Thread(target=audit_pending,args=(db,),daemon=True,name='amvera-payment-audit').start()
""",1)
s=s.replace(anchor,anchor+"""    if os.getenv('SOVPALI_TELEGRAM_TRANSPORT')=='polling':
        try:
            from admin_monitor import start_if_configured
            start_if_configured(db,TOKEN)
        except Exception as exc:
            print('SOVPALI_OWNER_START_ERROR',type(exc).__name__,flush=True)
""",1)
compile(s,"app.py","exec")
p.write_text(s,encoding="utf-8")
print("SOVPALI_AMVERA_POLLING_PATCH_OK",flush=True)
