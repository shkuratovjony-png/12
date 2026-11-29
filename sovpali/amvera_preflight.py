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

RELEASE = "sovpali-amvera-20261130-v2"
state = {"complete": False, "database": False, "telegram": False, "ozon_config": False}
def mark(name, value):
    print("SOVPALI_PREFLIGHT", name, value, flush=True)

def check():
    try:
        # Never connect to the old Render DB or an unrelated project.
        cfg = conninfo_to_dict(os.environ.get("DATABASE_URL", ""))
        host = cfg.get("host", "")
        dbname = cfg.get("dbname", "")
        user = cfg.get("user", "")
        internal = bool(re.fullmatch(r"amvera-shkuratovjony-cnpg-[a-z0-9-]+-rw(?:\.[a-z0-9.-]+)?", host))
        scoped = bool(re.fullmatch(r"sovpali(?:[_-]?(?:db|test|prod))?", dbname, re.I))
        mark("DB_INTERNAL", internal)
        mark("DB_NAME_SCOPED", scoped)
        if internal:
            mark("DB_HOST", host)
        if scoped:
            mark("DB_NAME", dbname)
        if internal and scoped and user and cfg.get("password"):
            with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=8) as db:
                db.execute("SET TRANSACTION READ ONLY")
                name, version = db.execute("SELECT current_database(), current_setting('server_version')").fetchone()
                if name != dbname:
                    raise RuntimeError("Unexpected database")
                tables = [row[0] for row in db.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY table_name")]
                mark("DB_CONNECTED", True)
                mark("DB_VERSION", str(version).split()[0])
                mark("DB_TABLE_COUNT", len(tables))
                # Print schema identifiers, never rows.
                if all(re.fullmatch(r"[a-z][a-z0-9_]{0,62}", t) for t in tables):
                    mark("DB_TABLES", ",".join(tables))
                if {"users","profiles"}.issubset(tables):
                    from psycopg import sql
                    for t in ("users","profiles"):
                        mark("DB_COUNT_"+t.upper(), db.execute(sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(t))).fetchone()[0])
                state["database"] = True
        else:
            mark("DB_NOT_CONNECTED_SCOPE_GUARD", True)
    except Exception as e:
        mark("DB_ERROR", type(e).__name__)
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
