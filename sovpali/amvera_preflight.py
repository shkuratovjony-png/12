"""Migration coordinator: health-only until a fresh signed frozen source snapshot
is restored, then run one live Telegram long-polling instance on Amvera."""
import json,os,re,sys,time,threading,requests
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import migration_full as full
from cryptography.fernet import Fernet
RELEASE="sovpali-amvera-cutover-v1"
SOURCE_HEALTH="https://one2-1o22.onrender.com/health"
state={"mode":"cutover-staging","staged":False,"error":None}
def mark(k,v=True):print("SOVPALI_CUTOVER",k,v,flush=True)
def code(e):
    return str(e) if isinstance(e,RuntimeError) and re.fullmatch(r"[A-Z_]{3,100}",str(e)) else type(e).__name__
def get_key():
    key=os.environ.get("BACKUP_ENCRYPTION_KEY","").encode()
    Fernet(key);return key
def verify_token(env):
    token=env["BOT_TOKEN"]
    r=requests.get("https://api.telegram.org/bot"+token+"/getMe",timeout=(6,15),allow_redirects=False)
    r.raise_for_status()
    q=r.json()
    if not q.get("ok") or q.get("result",{}).get("username","").lower()!="sovpalibot_bot":
        raise RuntimeError("BOT_IDENTITY_MISMATCH")
    mark("BOT_IDENTITY_VERIFIED")
def launch(manifest):
    env=full.runtime_env(manifest)
    if manifest.get("frozen") is not True:raise RuntimeError("SOURCE_NOT_FROZEN")
    os.environ.update(env)
    # Active entrypoint can no longer import or truncate snapshots.
    mark("ACTIVE_PROCESS_START",len(manifest["tables"]))
    os.execv(sys.executable,[sys.executable,"setup_runner.py"])
class Health(BaseHTTPRequestHandler):
    def answer(self,body=True):
        if self.path not in ("/","/health"):
            self.send_error(503);return
        payload={"ok":True,"project":"sovpali","release":RELEASE,"mode":state["mode"],
                 "database":state["staged"],"bot":False,"payments":False,
                 "staged":state["staged"],"error":state["error"]}
        data=json.dumps(payload).encode()
        self.send_response(200);self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(data)));self.send_header("Cache-Control","no-store")
        self.end_headers()
        if body:self.wfile.write(data)
    def do_GET(self):self.answer()
    def do_HEAD(self):self.answer(False)
    def log_message(self,fmt,*args):pass
def coordinator(server,key):
    try:
        # A previous completed cutover must resume live without reimporting.
        rec=full.marker("final-full")
        if rec:
            m=full.manifest_for(rec,key);verify_token(full.runtime_env(m))
            server.shutdown();launch(m);return
        while not state["staged"]:
            try:
                m=full.prepare(key)
                env=full.runtime_env(m);verify_token(env)
                state.update({"mode":"cutover-ready","staged":True,"error":None})
                mark("STAGED_AND_VALIDATED",len(m["tables"]))
            except Exception as e:
                state["error"]=code(e);mark("STAGE_ERROR",state["error"])
                time.sleep(20)
        # This is deliberately gated on the authorized freeze of the old source.
        while True:
            try:
                gate=full.BASE/"activate.json"
                if not gate.is_file() or gate.is_symlink() or gate.read_text().strip()!="sovpali-cutover-approved-v1":
                    time.sleep(5);continue
                r=requests.get(SOURCE_HEALTH,timeout=(6,12),allow_redirects=False)
                q=r.json() if r.status_code==200 else {}
                if q.get("mode")=="migration-frozen" and q.get("bot") is False:
                    # Allow old Render replica and in-flight database transactions to drain.
                    time.sleep(5)
                    m=full.finalize(key)
                    verify_token(full.runtime_env(m))
                    state.update({"mode":"cutover-finalized","error":None})
                    mark("FINAL_SNAPSHOT_VALIDATED",len(m["tables"]))
                    server.shutdown();launch(m);return
            except Exception as e:
                state["error"]=code(e);mark("FINALIZE_ERROR",state["error"])
            time.sleep(8)
    except Exception as e:
        state["error"]=code(e);mark("STARTUP_ERROR",state["error"])
if __name__=="__main__":
    full.setup_dir()
    key=get_key()
    server=ThreadingHTTPServer(("0.0.0.0",10000),Health)
    mark("COORDINATOR_READY",RELEASE)
    threading.Thread(target=coordinator,args=(server,key),daemon=True).start()
    server.serve_forever()
    server.server_close()
    # The coordinator execs the active process. Keep the main thread alive if needed.
    while True:time.sleep(1)
