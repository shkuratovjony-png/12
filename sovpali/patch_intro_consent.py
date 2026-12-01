"""Final build layer: one consent gate for real introductions."""
from pathlib import Path
p=Path('app.py');s=p.read_text()
def replace_func(name,new,last=False):
    global s
    # AST source range is exact and avoids crossing nested definitions.
    import ast
    nodes=[node for node in ast.parse(s).body if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name==name]
    if not nodes:raise SystemExit('missing '+name)
    node=nodes[-1 if last else 0]
    lines=s.splitlines(keepends=True)
    s=''.join(lines[:node.lineno-1])+new.rstrip()+'\n'+''.join(lines[node.end_lineno:])

# The schema must be present before any startup expiry pass.
needle='def ip_cleanup_expired():'
assert s.count(needle)==1
s=s.replace(needle,"from intro_consent import ensure_schema as _ensure_intro_consent_schema\n_original_ip_init_db=ip_init_db\ndef ip_init_db():\n    _original_ip_init_db()\n    _ensure_intro_consent_schema(db)\n    try:\n        with db() as c:\n            row=c.execute(\"SELECT COUNT(*) n FROM communication_requests r WHERE r.status IN ('pending','accepted') AND NOT EXISTS(SELECT 1 FROM intro_consent_authorizations a WHERE a.request_id=r.id)\").fetchone()\n            paid=c.execute(\"SELECT COUNT(*) n FROM billing_web_orders WHERE status='paid' AND product_key IN ('contact','premium')\").fetchone()\n        print('SOVPALI_CONSENT_SCHEMA_READY legacy_review='+str(int(row['n']))+' paid_contact_premium='+str(int(paid['n'])),flush=True)\n    except Exception as exc:print('SOVPALI_CONSENT_SCHEMA_REPORT_UNAVAILABLE '+type(exc).__name__,flush=True)\n\n"+needle,1)
replace_func('ip_cleanup_expired',"""
def ip_cleanup_expired():
    from intro_consent import cleanup,cleanup_unlinked
    cleanup(globals())
    cleanup_unlinked(globals())
""")
replace_func('ip_close',"""
def ip_close(order_id):
    from intro_consent import close_unprepared
    return close_unprepared(globals(),order_id)
""")
# Only the final sender is used by modern paths. DB claim/receipt and immutable
# linked rights replace the former pair-only request insert.
replace_func('cr_send_request',"""
async def cr_send_request(ctx,requester_uid,target_uid,score_value):
    from intro_consent import prepare,delivery
    requester_uid,target_uid=int(requester_uid),int(target_uid)
    requester=profile(requester_uid);target=profile(target_uid)
    recipient=user(target_uid)
    if not requester or not target or not recipient or not eligible(requester,target):
        return ('failed',None)
    state,rid=prepare(globals(),requester_uid,target_uid,int(score_value))
    if state!='send':return (state,rid)
    name=html.escape(str(requester['name'])[:90]);city=html.escape(str(requester['city'])[:90])
    text=(f'💌 <b>{name} предлагает тебе познакомиться</b>\\n\\n'
          f'Совместимость по анкетам: <b>{int(score_value)}%</b>\\n{city}\\n\\n'
          'Твой контакт не раскроется без твоего согласия. '
          'Посмотри разбор и реши, хочешь ли познакомиться.')
    from pair_web import pair_link
    from pair_miniapp import pair_button
    view=pair_link(PAIR_WEB_BASE_URL,target_uid,requester_uid,FLASK_SECRET)
    kb=InlineKeyboardMarkup([[pair_button('💞 Посмотреть совместимость',view)]])
    try:
        await ctx.bot.send_message(recipient['tg_id'],text,parse_mode=ParseMode.HTML,
                                  reply_markup=kb,disable_web_page_preview=True)
    except Exception as exc:
        delivery(globals(),rid,False)
        print('[intro-consent] delivery unconfirmed '+type(exc).__name__,flush=True)
        return ('processing',rid)
    if not delivery(globals(),rid,True):return ('processing',rid)
    try:audit(requester_uid,'communication_request_sent',{'request_id':rid,'source':'verified-intro'})
    except Exception:pass
    return ('sent',rid)
""",last=True)
# Contact keyboard always asks the authoritative service for this exact request.
replace_func('ioc_contact_keyboard',"""
def ioc_contact_keyboard(buyer_uid,target_uid,request_id):
    from intro_consent import contact_url
    url=contact_url(globals(),buyer_uid,target_uid,request_id)
    return InlineKeyboardMarkup([[InlineKeyboardButton('💬 Написать в Telegram',url=url)]]) if url else None
""")
replace_func('cr_callback',"""
async def cr_callback(update:Update,ctx:ContextTypes.DEFAULT_TYPE):
    from intro_consent import decide
    q=update.callback_query;await q.answer()
    u=upsert_user(update.effective_user)
    try:
        _,action,raw=q.data.split(':',2);rid=int(raw)
    except (TypeError,ValueError):return
    if action not in ('accept','decline') or int(u['is_banned'] or 0):return
    uid=int(u['id'])
    status,buyer=decide(globals(),rid,uid,action)
    if status not in ('accepted','declined'):
        await q.message.reply_text('Запрос уже завершён либо проверяется. Открой приложение, чтобы уточнить статус. Повторно платить не нужно.')
        return
    try:await q.edit_message_reply_markup(reply_markup=None)
    except Exception:pass
    if status=='declined':
        await q.message.reply_text('Запрос отклонён. Контакт не раскрывался.')
        return
    await q.message.reply_text('Согласие сохранено. Человек сможет написать тебе первым.')
    other=user(buyer);kb=ioc_contact_keyboard(buyer,uid,rid)
    if other and kb:
        try:
            await ctx.bot.send_message(other['tg_id'],'💞 Получено согласие на знакомство. Теперь можно написать первым.',reply_markup=kb)
            await coach_after_contact(ctx.bot,buyer,uid)
        except Exception:pass
""")
# Old exclusive cards may navigate to the modern authenticated workflow;
# they cannot create a separate new consent or issue direct contacts.
old=s
start=s.index("    if action == 'interest':",s.index('async def xm_callback('))
end=s.index("    if action == 'skip':",start)
s=s[:start]+"""    if action == 'interest':
        if int(u['id']) == recipient_uid and row['status']=='offered':
            from pair_web import pair_link
            from pair_miniapp import pair_button
            link=pair_link(PAIR_WEB_BASE_URL,recipient_uid,subject_uid,FLASK_SECRET)
            await q.message.reply_text('Открой разбор для оформления знакомства в приложении.',
                reply_markup=InlineKeyboardMarkup([[pair_button('Открыть разбор',link)]]))
        return

"""+s[end:]
start=s.index("    if action == 'accept':",s.index('async def xm_callback('))
end=s.index("    if action == 'decline':",start)
s=s[:start]+"""    if action == 'accept':
        if int(u['id'])==subject_uid:
            await q.message.reply_text('Это предложение из прежней версии. Проверь запрос в приложении; повторная оплата не нужна.')
        return

"""+s[end:]
# Retired helper names remain for historical code references, but cannot
# produce contact URLs independently of the consent service.
for obsolete in ('cr_contact','ar_contact_link','ar_contact_url'):
    replace_func(obsolete,'def '+obsolete+'(uid):\n    return ""\n')
replace_func('ar_contact_keyboard',"""
def ar_contact_keyboard(other_uid,offer_id):
    return InlineKeyboardMarkup([[InlineKeyboardButton('Завершить знакомство',callback_data=f'xm:close:{int(offer_id)}')]])
""")
replace_func('web_contact_resolution',"""
def web_contact_resolution(buyer,target,accepted):
    # Pair-only state changes are retired; use the exact authenticated request.
    return False
""")
# Recheck the outstanding purchase slots under the same database transaction
# that creates the reservation. A process-local lock is insufficient.
import ast
node=[n for n in ast.parse(s).body if isinstance(n,ast.FunctionDef) and n.name=='ip_reserve_intro'][-1]
lines=s.splitlines(keepends=True);fragment=''.join(lines[node.lineno-1:node.end_lineno])
anchor='        with db() as c:\n            cur = c.execute('
assert anchor in fragment
fragment=fragment.replace(anchor,'''
        with db() as c:
            if USE_POSTGRES:
                c.execute("SELECT id FROM users WHERE id=? FOR UPDATE",(buyer_uid,)).fetchone()
            slots=c.execute("SELECT COUNT(*) c FROM intro_orders WHERE buyer_user_id=? AND status IN ('reserved','payment_pending','paid','awaiting_response')",(buyer_uid,)).fetchone()
            if int(slots['c'])>=open_cap:return 'daily_cap',None
            cur = c.execute('''.lstrip('\n'),1)
fragment=fragment.replace("if sm_open_outgoing(buyer_uid) >= sm_int('intro_open_outgoing_cap', 3):","open_cap=sm_int('intro_open_outgoing_cap',3)\n    if sm_open_outgoing(buyer_uid) >= open_cap:",1)
s=''.join(lines[:node.lineno-1])+fragment+''.join(lines[node.end_lineno:])
# Financial legacy helper no longer resolves pair-only state from production
# callers: real decisions are by request id through intro_consent.decide.
p.write_text(s)
print('[build] transactional exact-request consent enabled',flush=True)
