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

RELEASE = "sovpali-amvera-20261130-v5"
state = {"complete": False, "database": False, "telegram": False, "ozon_config": False}
def mark(name, value):
    print("SOVPALI_PREFLIGHT", name, value, flush=True)

def check():
    try:
        # Amvera's documented in-region short hostname and legacy service hostname.
        import stat
        from pathlib import Path
        from psycopg import sql
        from psycopg.conninfo import make_conninfo
        cfg=conninfo_to_dict(os.environ.get("DATABASE_URL",""))
        host=cfg.get("host","")
        dbname=cfg.get("dbname","")
        user=cfg.get("user","")
        short="cnpg-shared-test-db-rw"
        legacy="amvera-shkuratovjony-cnpg-shared-test-db-rw"
        allowed={short,legacy,short+".tenant-ru-shkuratovjony.svc",short+".tenant-ru-shkuratovjony.svc.cluster.local",
                 legacy+".tenant-ru-shkuratovjony.svc",legacy+".tenant-ru-shkuratovjony.svc.cluster.local",
                 "shared-test-db-shkuratovjony.db-msk1.amvera.tech",
                 "shared-test-db.shkuratovjony.tcp-msk1.amvera.tech"}
        mark("DB_HOST_KNOWN_CLUSTER",host in allowed)
        mark("DB_NAME_PROJECTS",dbname=="projects")
        mark("DB_USER_KNOWN",user in ("projectsowner","postgres","sovpali","sovpaliapp"))
        if user in ("projectsowner","postgres","sovpali","sovpaliapp"): mark("DB_ROLE",user)
        mark("DB_PASSWORD_PRESENT",bool(cfg.get("password")))
        if host not in allowed or dbname!="projects" or user not in ("projectsowner","postgres","sovpali","sovpaliapp") or not cfg.get("password"):
            mark("DB_NOT_CONNECTED_SCOPE_GUARD",True)
            if re.fullmatch(r"[a-z0-9.-]{1,120}",host) and ("shared-test-db" in host and ("amvera" in host or "cnpg" in host)):
                mark("DB_UNRECOGNIZED_INTERNAL_HOST",host)
        else:
            local={"host":short,"port":5432,"dbname":"projects","user":user,"password":cfg["password"],"connect_timeout":10,"sslmode":"prefer"}
            # This queries only role/database metadata, never other projects' data.
            with psycopg.connect(**local,autocommit=True) as db:
                name, role = db.execute("SELECT current_database(), current_user").fetchone()
                if name!="projects" or role!=user:
                    raise RuntimeError("Unexpected cluster identity")
                r=db.execute("SELECT rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user").fetchone()
                can_create_db=bool(r[0] or r[1])
                can_create_role=bool(r[0] or r[2])
                can_create_schema=bool(db.execute("SELECT has_database_privilege(current_user,current_database(),'CREATE')").fetchone()[0])
                mark("DB_CONNECTED",True)
                mark("DB_CAN_CREATE_DATABASE",can_create_db)
                mark("DB_CAN_CREATE_ROLE",can_create_role)
                mark("DB_CAN_CREATE_SCHEMA",can_create_schema)
                mark("DB_VERSION",str(db.execute("SHOW server_version").fetchone()[0]).split()[0])
                # No existing database/schema is ever truncated or replaced.
                base=Path("/data/sovpali-migration")
                if base.is_symlink(): raise RuntimeError("Unsafe migration directory")
                base.mkdir(mode=0o700,parents=True,exist_ok=True)
                os.chmod(base,0o700)
                path=base/"destination.json"
                if path.exists():
                    if path.is_symlink() or stat.S_IMODE(path.stat().st_mode)!=0o600: raise RuntimeError("Unsafe destination metadata")
                    dest=json.loads(path.read_text())
                    mark("DESTINATION_ALREADY_PREPARED",True)
                else:
                    dest=None
                    # Reuse the pre-existing Sovpali-specific schema and dedicated role.
                    # Never touch the shared public schema or another application's tables.
                    for schema in ("sovpali","sovpali_prod"):
                        row=db.execute("SELECT n.nspowner=(SELECT oid FROM pg_roles WHERE rolname=current_user),has_schema_privilege(current_user,n.oid,'USAGE'),has_schema_privilege(current_user,n.oid,'CREATE') FROM pg_namespace n WHERE n.nspname=%s",(schema,)).fetchone()
                        if row and row[1] and row[2]:
                            dest={"kind":"schema","dbname":"projects","schema":schema,"host":short,"user":user}
                            mark("DESTINATION_EXISTING_SCOPED_SCHEMA",True)
                            mark("DESTINATION_SCHEMA_OWNED_BY_ROLE",bool(row[0]))
                            break
                    if dest is None and can_create_db:
                        exists=db.execute("SELECT 1 FROM pg_database WHERE datname='sovpali'").fetchone()
                        if exists: raise RuntimeError("Existing unreviewed sovpali database")
                        db.execute("CREATE DATABASE sovpali")
                        db.execute("REVOKE CONNECT ON DATABASE sovpali FROM PUBLIC")
                        db.execute(sql.SQL("GRANT CONNECT ON DATABASE sovpali TO {}").format(sql.Identifier(user)))
                        dest={"kind":"database","dbname":"sovpali","schema":"public","host":short,"user":user}
                    elif dest is None and can_create_schema:
                        schema="sovpali_prod"
                        exists=db.execute("SELECT 1 FROM pg_namespace WHERE nspname=%s",(schema,)).fetchone()
                        if exists: raise RuntimeError("Existing unreviewed sovpali_prod schema")
                        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
                        db.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC").format(sql.Identifier(schema)))
                        dest={"kind":"schema","dbname":"projects","schema":schema,"host":short,"user":user}
                    if dest is None: mark("DB_NO_CREATE_PRIVILEGE",True)
                if dest:
                    if dest.get("host")!=short or dest.get("user")!=user or (dest.get("kind"),dest.get("dbname"),dest.get("schema")) not in (("database","sovpali","public"),("schema","projects","sovpali_prod"),("schema","projects","sovpali")):
                        raise RuntimeError("Unexpected destination metadata")
                    verify={**local,"dbname":dest["dbname"],"options":"-c search_path="+dest["schema"]}
                    with psycopg.connect(**verify) as target:
                        target.execute("SET TRANSACTION READ ONLY")
                        n=target.execute("SELECT current_database(),current_schema()").fetchone()
                        if n!=(dest["dbname"],dest["schema"]): raise RuntimeError("Target namespace mismatch")
                        tables=[row[0] for row in target.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=%s AND table_type='BASE TABLE' ORDER BY table_name",(dest["schema"],))]
                        cnt=len(tables)
                        nonempty=0
                        for table in tables:
                            if table=="settings": continue
                            if target.execute(sql.SQL("SELECT EXISTS(SELECT 1 FROM {}.{} LIMIT 1)").format(sql.Identifier(dest["schema"]),sql.Identifier(table))).fetchone()[0]: nonempty+=1
                        mark("DESTINATION_NONEMPTY_BUSINESS_TABLES",nonempty)
                        if all(re.fullmatch(r"[a-z][a-z0-9_]{0,62}",t) for t in tables): mark("DESTINATION_TABLE_NAMES",",".join(tables))
                        mark("DESTINATION_TABLES",cnt)
                        mark("DESTINATION_KIND",dest["kind"])
                        mark("DESTINATION_NAME",dest["dbname"])
                        mark("DESTINATION_SCHEMA",dest["schema"])
                        if nonempty!=0: raise RuntimeError("Destination contains existing business rows; preserve it")
                    if not path.exists():
                        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                        with os.fdopen(fd,"w") as out: json.dump(dest,out)
                    state["database"]=True
                    mark("DESTINATION_READY_EMPTY",True)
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
