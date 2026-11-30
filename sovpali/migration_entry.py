"""Sovpali Render migration entrypoint. A frozen source never starts Telegram or payment workers."""
import os
import runpy
import requests
from flask import Flask,Response,request,redirect
from waitress import serve
from migration_source import mount_transfer

TARGET="https://sovpali-test-shkuratovjony.msk1.amvera.tech"
def target_active():
    try:
        r=requests.get(TARGET+"/health",timeout=(4,8),allow_redirects=False)
        q=r.json()
        return r.status_code==200 and q.get("mode")=="active-amvera" and q.get("bot") is True
    except Exception: return False

if __name__=="__main__":
    mode=os.getenv("SOVPALI_MIGRATION_MODE","prepare")
    if mode in ("freeze","bridge"):
        app=Flask(__name__)
        mount_transfer(app,True)
        @app.get("/health")
        def health():
            return {"ok":True,"bot":False,"mode":"migration-frozen" if mode=="freeze" else "migration-bridge"}
        @app.post("/billing/ozon/notify")
        def bank_notify():
            if mode!="bridge" or not target_active():
                return Response("Retry",503,headers={"Retry-After":"60"})
            if request.content_length is None or request.content_length>1024*1024:
                return Response("Invalid request",413)
            try:
                # The destination validates the original Ozon notification and verifies payment server-to-server.
                headers={k:v for k,v in request.headers.items() if k.lower() not in ("host","content-length","connection","transfer-encoding","accept-encoding","cookie")}
                r=requests.post(TARGET+"/billing/ozon/notify",data=request.get_data(cache=False),headers=headers,timeout=(6,20),allow_redirects=False)
                return Response(r.content,status=r.status_code,content_type=r.headers.get("Content-Type","text/plain"),headers={"Cache-Control":"no-store"})
            except Exception:
                return Response("Retry",503,headers={"Retry-After":"60"})
        @app.route("/",defaults={"path":""},methods=["GET","POST","PUT","PATCH","DELETE"])
        @app.route("/<path:path>",methods=["GET","POST","PUT","PATCH","DELETE"])
        def maintenance(path):
            if mode=="bridge" and request.method in ("GET","HEAD") and target_active() and not path.startswith("internal/"):
                url=TARGET+"/"+path
                if request.query_string: url+="?"+request.query_string.decode("ascii","ignore")
                return redirect(url,302)
            return Response("Maintenance",503,headers={"Retry-After":"60","Cache-Control":"no-store"})
        serve(app,host="0.0.0.0",port=int(os.getenv("PORT","10000")),threads=4)
    elif mode in ("prepare","disabled"):
        runpy.run_path("setup_runner.py",run_name="__main__")
    else:
        raise SystemExit("Unrecognized migration mode")
