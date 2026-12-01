"""Verify the shell is visible before any script and Amvera uses local SDK."""
import tempfile
from pathlib import Path
from unittest.mock import patch
from flask import Flask
import pair_motion
with tempfile.TemporaryDirectory() as tmp:
    dist=Path(tmp)
    (dist/"assets").mkdir()
    (dist/"assets"/"telegram-web-app.js").write_text("/* fixture, not real SDK */")
    (dist/"assets"/"motion.js").write_text("/* fixture */")
    with patch.object(pair_motion,"MOTION_DIST",dist):
        app=Flask(__name__)
        pair_motion.register_pair_motion(app,{"TOKEN":"test-only","FLASK_SECRET":"test"})
        client=app.test_client()
        for path in ("/s/app","/s/mini/test-token"):
            response=client.get(path)
            body=response.get_data(as_text=True)
            assert response.status_code==200
            assert 'id="boot-fallback"' in body and 'id="boot-message"' in body
            assert body.index('id="boot-fallback"')<body.index('bridge.src=sdk')
            assert "https://telegram.org/js/telegram-web-app.js" not in body
            assert "/s/m/static/assets/telegram-web-app.js?v=amvera-matching-20261201-1" in body
            assert "setTimeout(sdkFailed,5000)" in body
            assert "onrender.com" not in body
            assert "no-store" in response.headers["Cache-Control"]
        health=client.get("/s/m/health").json
        assert health["telegram_sdk_local"] is True
        assert health["version"]=="amvera-matching-20261201-1"
        assert client.get("/s/m/static/assets/telegram-web-app.js").status_code==200
print("AMVERA_BOOT_SHELL_TEST_OK",flush=True)
