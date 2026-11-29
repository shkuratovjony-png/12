"""Owner-authorized read-only migration preflight. No live bot or payment requests."""
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import requests
import psycopg
from psycopg.conninfo import conninfo_to_dict
from cryptography.fernet import Fernet

RELEASE = "sovpali-amvera-20261130-v6"
state = {"complete": False, "database": False, "telegram": False, "ozon_config": False}
def mark(name, value):
    print("SOVPALI_PREFLIGHT", name, value, flush=True)

def check():
    try:
        from migration_destination import run_initial_import
        state["database"] = run_initial_import()
        mark("INITIAL_IMPORT_READY", state["database"])
    except Exception as e:
        # Only known, safe uppercase migration error codes; no raw exception text.
        code=str(e) if isinstance(e,RuntimeError) and re.fullmatch(r"[A-Z_]{3,100}",str(e)) else type(e).__name__
        mark("IMPORT_ERROR",code)
    try:
        token = os.environ.get("BOT_TOKEN", "").strip()
        if token:
            r = requests.get("https://api.telegram.org/bot" + token + "/getMe",timeout=(8,15),allow_redirects=False)
            d = r.json()
            verified = d.get("ok") is True and d.get("result",{}).get("username","").lower()=="sovpalibot_bot"
            mark("BOT_IDENTITY_OK", verified)
            if verified:
                state["telegram"] = True
                w = requests.get("https://api.telegram.org/bot"+token+"/getWebhookInfo",timeout=(8,15),allow_redirects=False).json()
                url = w.get("result",{}).get("url","")
                mark("WEBHOOK_AT_OLD_RENDER", url.startswith("https://one2-1o22.onrender.com/"))
                mark("WEBHOOK_EMPTY", not url)
                mark("WEBHOOK_PENDING_COUNT", int(w.get("result",{}).get("pending_update_count",0)))
        else:
            mark("BOT_TOKEN_PRESENT",False)
    except Exception as e:
        mark("TELEGRAM_ERROR",type(e).__name__)
    try:
        keys=("OZON_PAY_ACCESS_KEY","OZON_PAY_SECRET_KEY","OZON_PAY_NOTIFICATION_SECRET_KEY")
        state["ozon_config"]=all(os.environ.get(k,"").strip() for k in keys)
        mark("OZON_KEYS_PRESENT",state["ozon_config"])
        mark("OZON_MODE_LIVE",os.environ.get("OZON_PAY_MODE","").lower()=="live")
        mark("FISCAL_RECEIPTS_ENABLED",os.environ.get("SOVPALI_FISCAL_RECEIPTS_ENABLED")=="1")
        key=os.environ.get("BACKUP_ENCRYPTION_KEY","")
        Fernet(key.encode("ascii"))
        mark("BACKUP_KEY_FORMAT_OK",True)
    except Exception as e:
        mark("CONFIG_ERROR",type(e).__name__)
    try:
        r=requests.get("https://one2-1o22.onrender.com/health",timeout=(10,25),allow_redirects=False)
        mark("SOURCE_HTTP",r.status_code)
        if r.ok:
            d=r.json()
            mark("SOURCE_BOT_READY",d.get("bot") is True)
    except Exception as e:
        mark("SOURCE_ERROR",type(e).__name__)
    state["complete"]=True
    mark("COMPLETE_NO_WRITES_NO_PAYMENTS",True)

class Health(BaseHTTPRequestHandler):
    def answer(self, body=True):
        if self.path not in ("/", "/health"):
            self.send_error(404)
            return
        data=json.dumps({"ok":True,"project":"sovpali","mode":"amvera-preflight","release":RELEASE,
                         "checks_complete":state["complete"],"bot":False,"payments":False}).encode()
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        if body: self.wfile.write(data)
    def do_GET(self): self.answer()
    def do_HEAD(self): self.answer(False)
    def log_message(self,fmt,*args): pass
if __name__ == "__main__":
    mark("START",RELEASE)
    threading.Thread(target=check,daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0",10000),Health).serve_forever()
