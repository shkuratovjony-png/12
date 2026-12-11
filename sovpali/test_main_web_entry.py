"""Independent browser login tests with a synthetic account, never the live bot."""
import contextlib
import json
import os
import sqlite3
import tempfile
import time
from urllib.parse import urlsplit,parse_qs,urlencode
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from flask import Flask,make_response
import main_web_entry as web
import main_web_login as login

def main():
    os.environ["SOVPALI_WEB_OIDC_CLIENT_ID"]="12345678"
    os.environ["SOVPALI_WEB_OIDC_CLIENT_SECRET"]="synthetic-ci-only-client-secret"
    os.environ["SOVPALI_WEB_MAIN_ENABLED"]="1"
    with tempfile.TemporaryDirectory() as tmp:
        @contextlib.contextmanager
        def db():
            c=sqlite3.connect(tmp+"/auth.sqlite3")
            c.row_factory=sqlite3.Row
            try:
                yield c
                c.commit()
            except BaseException:
                c.rollback()
                raise
            finally:c.close()
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        jwk=json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
        jwk.update(kid="fixture",alg="RS256",use="sig")
        now=int(time.time())
        claims={"iss":login.ISSUER,"aud":"12345678","sub":"fixture-sub","id":123456789,
                "iat":now,"exp":now+300,"given_name":"Test"}
        signed=jwt.encode(claims,key,algorithm="RS256",headers={"kid":"fixture"})
        keys={"keys":[jwk]}
        verified=login.verified_claims(signed,"12345678",keys)
        assert verified=={"player":"tg:123456789","display_name":"Test"}
        for change in ({"aud":"999"},{"exp":now-60},{"iss":"https://invalid.example"},{"id":False}):
            token=jwt.encode({**claims,**change},key,algorithm="RS256",headers={"kid":"fixture"})
            try:login.verified_claims(token,"12345678",keys)
            except login.LoginError:pass
            else:raise AssertionError("Invalid token accepted")
        def exchange(attempt,query,origin,*bot):
            assert len(attempt["verifier"])>=43 and origin==web.ORIGIN and query["code"]==["fixture-code"]
            return login.verified_claims(signed,"12345678",keys)
        login.exchange=exchange
        app=Flask(__name__)
        ns={"TOKEN":"12345678:synthetic-bot-token","db":db}
        @app.post("/s/app/api/cabinet")
        def cabinet():
            account=web.identity()
            return {"account":account["player"] if account else "native-auth-unchanged"}
        @app.post("/s/app/api/checkout/premium")
        def checkout():
            raise AssertionError("Browser checkout must never run")
        web.attach(app,ns,lambda payload:make_response(payload))
        headers={"X-Sovpali-Web":"1","Origin":web.ORIGIN,"Sec-Fetch-Site":"same-origin"}
        with app.test_client() as client:
            def get(path):return client.get(path,base_url=web.ORIGIN)
            def post(path,h=headers):return client.post(path,base_url=web.ORIGIN,headers=h,json={})
            response=get("/s/web")
            assert response.status_code==200 and "Войти через Telegram" in response.get_data(as_text=True)
            assert post("/s/app/api/cabinet").status_code==401
            assert post("/s/app/api/cabinet",{}).json["account"]=="native-auth-unchanged"
            response=get("/s/web/auth/start")
            assert response.status_code==303
            assert any("Secure" in s and "HttpOnly" in s for s in response.headers.getlist("Set-Cookie"))
            target=urlsplit(response.location)
            query=parse_qs(target.query)
            assert target.netloc=="oauth.telegram.org" and query["code_challenge_method"]==["S256"]
            assert query["redirect_uri"]==[web.ORIGIN+"/s/web/auth/callback"]
            cb="/s/web/auth/callback?"+urlencode({"state":query["state"][0],"code":"fixture-code"})
            stranger=app.test_client()
            assert stranger.get(cb,base_url=web.ORIGIN).location.endswith("login_error=1")
            response=get(cb)
            assert response.status_code==303 and response.location=="/s/web"
            account_cookie=next(x for x in response.headers.getlist("Set-Cookie") if x.startswith(login.ACCOUNT_COOKIE+"="))
            assert "Secure" in account_cookie and "HttpOnly" in account_cookie and "SameSite=Lax" in account_cookie
            assert get("/s/web").json["web_mode"] is True
            assert post("/s/app/api/cabinet").json["account"]=="tg:123456789"
            assert post("/s/app/api/checkout/premium").status_code==403
            assert post("/s/app/api/cabinet",{**headers,"Origin":"https://evil.example"}).status_code==403
            assert post("/s/app/api/cabinet",{"X-Sovpali-Web":"1"}).status_code==403
            assert post("/s/web/auth/logout",{}).status_code==403
            assert post("/s/app/api/cabinet").json["account"]=="tg:123456789"
            assert get(cb).location.endswith("login_error=1")
            assert post("/s/web/auth/logout").status_code==200
            assert post("/s/app/api/cabinet").status_code==401
            assert post("/s/app/api/cabinet",{}).json["account"]=="native-auth-unchanged"
        os.environ["SOVPALI_WEB_MAIN_ENABLED"]="0"
        disabled=Flask("disabled")
        web.attach(disabled,{},None)
        assert disabled.test_client().get("/s/web").status_code==404
        print("SOVPALI_INDEPENDENT_WEB_LOGIN_AND_SESSION_GUARDS_VERIFIED",flush=True)
if __name__=="__main__":main()
