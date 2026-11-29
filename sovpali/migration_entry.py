"""Render entrypoint: keep live behavior until explicit migration freeze."""
import os
import runpy
from flask import Flask,Response
from waitress import serve
from migration_source import mount_transfer

if __name__=="__main__":
    mode=os.getenv("SOVPALI_MIGRATION_MODE","prepare")
    if mode=="freeze":
        app=Flask(__name__)
        mount_transfer(app,True)
        @app.get("/health")
        def health(): return {"ok":True,"bot":False,"mode":"migration-frozen"}
        @app.route("/",defaults={"path":""},methods=["GET","POST","PUT","PATCH","DELETE"])
        @app.route("/<path:path>",methods=["GET","POST","PUT","PATCH","DELETE"])
        def maintenance(path): return Response("Maintenance",503,headers={"Retry-After":"120","Cache-Control":"no-store"})
        serve(app,host="0.0.0.0",port=int(os.getenv("PORT","10000")),threads=4)
    elif mode in ("prepare","disabled"):
        runpy.run_path("setup_runner.py",run_name="__main__")
    else:
        raise SystemExit("Unrecognized migration mode")
