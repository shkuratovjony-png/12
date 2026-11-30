"""Verify the canonical Mini App menu at the Telegram API, including existing chats."""
import os
import asyncio
from telegram import MenuButtonWebApp, WebAppInfo

URL = "https://sovpali-test-shkuratovjony.msk1.amvera.tech/s/app"

def is_canonical(menu):
    return getattr(menu,"type","")=="web_app" and getattr(getattr(menu,"web_app",None),"url","")==URL

async def repair_one(bot_api, chat_id=None):
    kw={} if chat_id is None else {"chat_id":int(chat_id)}
    old=await bot_api.get_chat_menu_button(**kw)
    if not is_canonical(old):
        await bot_api.set_chat_menu_button(**kw,menu_button=MenuButtonWebApp(text="Открыть",web_app=WebAppInfo(url=URL)))
    return is_canonical(await bot_api.get_chat_menu_button(**kw))

async def sync_existing(bot_api, ns):
    if os.getenv("SOVPALI_TELEGRAM_TRANSPORT")!="polling":
        return False
    if os.getenv("PUBLIC_URL","").rstrip("/")+"/s/app"!=URL or os.getenv("WEBHOOK_BASE_URL","").rstrip("/")+"/s/app"!=URL:
        raise RuntimeError("AMVERA_PUBLIC_ORIGIN_MISMATCH")
    me=await bot_api.get_me()
    if me.username.lower()!="sovpalibot_bot":
        raise RuntimeError("BOT_IDENTITY_MISMATCH")
    default_ok=await repair_one(bot_api)
    print("SOVPALI_MENU DEFAULT_CANONICAL",default_ok,flush=True)
    print("SOVPALI_MENU HAS_MAIN_WEB_APP",bool(getattr(me,"has_main_web_app",False)),flush=True)
    users=ns["many"]("SELECT tg_id FROM users WHERE is_banned=0 AND tg_id>0 ORDER BY id LIMIT 1000",())
    ok=failed=0
    for user in users:
        try:
            if await repair_one(bot_api,int(user["tg_id"])):ok+=1
            else:failed+=1
        except Exception as e:
            failed+=1
            print("SOVPALI_MENU CHAT_REPAIR_ERROR",type(e).__name__,flush=True)
        await asyncio.sleep(.05)
    print("SOVPALI_MENU EXISTING_CHATS",len(users),"VERIFIED",ok,"FAILED",failed,flush=True)
    webhook=await bot_api.get_webhook_info()
    print("SOVPALI_MENU WEBHOOK_EMPTY",not webhook.url,flush=True)
    return bool(default_ok and failed==0 and not webhook.url)
