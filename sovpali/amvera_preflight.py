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

RELEASE = "sovpali-amvera-20261130-v3"
state = {"complete": False, "database": False, "telegram": False, "ozon_config": False}
def mark(name, value):
    print("SOVPALI_PREFLIGHT", name, value, flush=True)

def check():
    try:
        # Only inspect credentials configured for this app. Never read other projects' tables.
        raw = os.environ.get("DATABASE_URL", "")
        cfg = conninfo_to_dict(raw)
        host = cfg.get("host", "")
        dbname = cfg.get("dbname", "")
        user = cfg.get("user", "")
        cluster_host = "amvera-shkuratovjony-cnpg-shared-test-db-rw"
        allowed_hosts = {cluster_host, cluster_host+".tenant-ru-shkuratovjony.svc", cluster_host+".tenant-ru-shkuratovjony.svc.cluster.local",
                         "shared-test-db-shkuratovjony.db-msk1.amvera.tech"}
        mark("DB_HOST_KNOWN_CLUSTER", host in allowed_hosts)
        mark("DB_HOST_RENDER", host.endswith(".render.com") or host.startswith("dpg-"))
        mark("DB_HOST_LOCAL_OR_EMPTY",host in ("","localhost","127.0.0.1"))
        mark("DB_NAME_PROJECTS",dbname=="projects")
        mark("DB_NAME_SOVPALI",dbname in ("sovpali","sovpali_db","sovpalidb"))
        mark("DB_PASSWORD_PRESENT",bool(cfg.get("password")))
        mark("DB_USER_KNOWN",user in ("projectsowner","postgres","sovpali","sovpaliapp"))
        if host not in allowed_hosts or dbname not in ("projects","sovpali","sovpali_db","sovpalidb") or user not in ("projectsowner","postgres","sovpali","sovpaliapp") or not cfg.get("password"):
            mark("DB_NOT_CONNECTED_SCOPE_GUARD",True)
        else:
            # Convert only the exact existing cluster address to the private in-region address.
            conn_args={"host":cluster_host,"port":5432,"dbname":dbname,"user":user,"password":cfg["password"],"connect_timeout":10,"sslmode":"prefer"}
            with psycopg.connect(**conn_args) as db:
                db.execute("SET TRANSACTION READ ONLY")
                name, role = db.execute("SELECT current_database(), current_user").fetchone()
                if name!=dbname or role!=user:
                    raise RuntimeError("Unexpected cluster identity")
                r=db.execute("SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname=current_user").fetchone()
                mark("DB_CONNECTED",True)
                mark("DB_CAN_CREATE_ISOLATED",bool(r[0] or (r[1] and r[2])))
                if dbname!="projects":
                    tables=[row[0] for row in db.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY table_name")]
                    mark("DB_TABLE_COUNT",len(tables))
                    state["database"]=True
    except Exception as e:
        mark("DB_ERROR",type(e).__name__)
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
