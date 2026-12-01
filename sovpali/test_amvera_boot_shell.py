"""Verify the shell is visible before any script and Amvera uses local SDK."""
import tempfile
import gzip
from pathlib import Path
from unittest.mock import patch
from flask import Flask
import pair_motion
with tempfile.TemporaryDirectory() as tmp:
    dist=Path(tmp)
    (dist/"assets").mkdir()
    (dist/"assets"/"telegram-web-app.js").write_text("/* fixture, not real SDK */")
    (dist/"assets"/"motion.js").write_text("/* fixture */"*1000)
    (dist/"assets"/"motion.css").write_text("body{color:purple}"*1000)
    with patch.object(pair_motion,"MOTION_DIST",dist):
        app=Flask(__name__)
        pair_motion.register_pair_motion(app,{"TOKEN":"test-only","FLASK_SECRET":"test"})
        client=app.test_client()
        for path in ("/s/app","/s/mini/test-token"):
            response=client.get(path)
            body=response.get_data(as_text=True)
            assert response.status_code==200
            assert 'id="boot-fallback"' in body and 'id="boot-message"' in body
            assert body.index('id="boot-fallback"')<body.index('id="telegram-sdk-inline"')
            assert "https://telegram.org/js/telegram-web-app.js" not in body
            assert 'rel="modulepreload"' in body and 'rel="preload" as="style"' in body
            assert 'var sdk="",version="amvera-fastboot-20261201-1"' in body
            compressed=client.get(path,headers={"Accept-Encoding":"gzip"})
            assert compressed.headers["Content-Encoding"]=="gzip"
            assert gzip.decompress(compressed.data)==response.data
            assert "no-store" in compressed.headers["Cache-Control"]
            assert "setTimeout(sdkFailed,5000)" in body
            assert "onrender.com" not in body
            assert "no-store" in response.headers["Cache-Control"]
        health=client.get("/s/m/health").json
        assert health["telegram_sdk_local"] is True
        assert health["version"]=="amvera-fastboot-20261201-1"
        assert client.get("/s/m/static/assets/telegram-web-app.js").status_code==200
        for name in ("motion.js","motion.css","telegram-web-app.js"):
            path="/s/m/static/assets/"+name
            r=client.get(path+"?v=amvera-fastboot-20261201-1",headers={"Accept-Encoding":"gzip"})
            assert r.status_code==200 and r.headers["Content-Encoding"]=="gzip"
            assert "immutable" in r.headers["Cache-Control"]
            assert "Accept-Encoding" in r.headers["Vary"]
            assert gzip.decompress(r.data)==(dist/"assets"/name).read_bytes()
            assert "no-store" in client.get(path).headers["Cache-Control"]
            assert "no-store" in client.get(path+"?v=old").headers["Cache-Control"]
            assert client.get(path,headers={"Accept-Encoding":"gzip;q=0"}).headers.get("Content-Encoding") is None
print("AMVERA_BOOT_SHELL_TEST_OK",flush=True)
