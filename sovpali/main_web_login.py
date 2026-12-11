"""Independent, optional browser login using Telegram's official OIDC code flow.

No Telegram Mini App initData is accepted. OAuth state is single-use, bound to
the browser's guest cookie. PKCE and server-only token exchange precede JWT
validation. Session tokens are random and only SHA-256 digests reach storage.
Guest progress remains separate and can be reopened by signing out. No
notification scope, phone number, payment permission or account merge.
"""
import base64
import hashlib
import json
import os
import re
import secrets
import time
from http.cookies import SimpleCookie
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler

import jwt

ISSUER="https://oauth.telegram.org"
ACCOUNT_COOKIE="__Host-sovpali_main_account"
ATTEMPT_TTL=600
SESSION_TTL=30*24*60*60
TOKEN=re.compile(r"[A-Za-z0-9_-]{32}")
PLAYER_ID=re.compile(r"[1-9][0-9]{0,15}")


class LoginError(Exception):
    pass


def credentials(bot_id="",bot_token="",notification_token=""):
    configured=os.environ.get("SOVPALI_WEB_OIDC_CLIENT_ID","").strip()
    secret=os.environ.get("SOVPALI_WEB_OIDC_CLIENT_SECRET","")
    known={x for x in (bot_id,bot_token.partition(":")[0],notification_token.partition(":")[0]) if x}
    # The registered OIDC client must belong to this same existing bot.
    if not PLAYER_ID.fullmatch(configured) or known!={configured} or len(secret)<16:
        raise LoginError("LOGIN_NOT_CONFIGURED")
    return configured,secret


def enabled(*args):
    try:
        credentials(*args)
        return True
    except LoginError:
        return False


def digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def cookie_value(header,name):
    try:
        parsed=SimpleCookie(header)
        value=parsed[name].value if name in parsed else ""
        return value if TOKEN.fullmatch(value) else ""
    except (ValueError,KeyError):
        return ""


def account_cookie(token):
    if token and not TOKEN.fullmatch(token):raise LoginError("INVALID_SESSION")
    return f"{ACCOUNT_COOKIE}={token}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age={SESSION_TTL if token else 0}"


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS main_web_login_attempts (
        state_hash TEXT PRIMARY KEY, guest_hash TEXT NOT NULL, verifier TEXT NOT NULL,
        return_path TEXT NOT NULL, expires_at INTEGER NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS main_web_account_sessions (
        session_hash TEXT PRIMARY KEY, player TEXT NOT NULL, display_name TEXT NOT NULL,
        expires_at INTEGER NOT NULL
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS main_web_login_attempt_expiry ON main_web_login_attempts(expires_at)")
    db.execute("CREATE INDEX IF NOT EXISTS main_web_account_expiry ON main_web_account_sessions(expires_at)")


def one(query,key):
    values=query.get(key,[])
    return values[0] if isinstance(values,list) and len(values)==1 and isinstance(values[0],str) else ""


def return_path(query):
    return "/s/web"


def begin(db,guest,origin,query,*bot):
    client,_=credentials(*bot)
    if not TOKEN.fullmatch(guest):raise LoginError("INVALID_BROWSER")
    state=secrets.token_urlsafe(24)
    verifier=secrets.token_urlsafe(48)
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    now=int(time.time())
    db.execute("DELETE FROM main_web_login_attempts WHERE expires_at<=?",(now,))
    db.execute("DELETE FROM main_web_login_attempts WHERE guest_hash=?",(digest(guest),))
    db.execute("INSERT INTO main_web_login_attempts VALUES (?,?,?,?,?)",
               (digest(state),digest(guest),verifier,return_path(query),now+ATTEMPT_TTL))
    return ISSUER+"/auth?"+urlencode({"client_id":client,"redirect_uri":origin+"/s/web/auth/callback",
        "response_type":"code","scope":"openid profile","state":state,
        "code_challenge":challenge,"code_challenge_method":"S256"})


def consume(db,guest,query):
    state=one(query,"state")
    if not TOKEN.fullmatch(state) or not TOKEN.fullmatch(guest):raise LoginError("INVALID_STATE")
    row=db.execute("DELETE FROM main_web_login_attempts WHERE state_hash=? AND guest_hash=? AND expires_at>? RETURNING verifier,return_path",
                   (digest(state),digest(guest),int(time.time()))).fetchone()
    if row is None:raise LoginError("INVALID_STATE")
    return {"verifier":row["verifier"],"return_path":row["return_path"]}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


def fetch_json(request):
    try:
        with build_opener(NoRedirect()).open(request,timeout=8) as response:
            if response.status!=200:raise LoginError("OIDC_UNAVAILABLE")
            raw=response.read(65537)
        if len(raw)>65536:raise LoginError("OIDC_RESPONSE_TOO_LARGE")
        value=json.loads(raw)
        if not isinstance(value,dict):raise LoginError("OIDC_RESPONSE_INVALID")
        return value
    except (OSError,ValueError) as error:
        raise LoginError("OIDC_UNAVAILABLE") from None


def verified_claims(token,client,keys):
    if not isinstance(token,str) or not 1<=len(token)<=16384:raise LoginError("INVALID_ID_TOKEN")
    try:
        header=jwt.get_unverified_header(token)
        if header.get("alg")!="RS256" or not isinstance(header.get("kid"),str):
            raise LoginError("UNSUPPORTED_SIGNATURE")
        matching=[k for k in keys.get("keys",[]) if isinstance(k,dict) and k.get("kid")==header["kid"]
                  and k.get("kty")=="RSA" and k.get("use","sig")=="sig" and k.get("alg","RS256")=="RS256"]
        if len(matching)!=1:raise LoginError("UNKNOWN_SIGNING_KEY")
        key=jwt.PyJWK.from_dict(matching[0],algorithm="RS256").key
        claims=jwt.decode(token,key,algorithms=["RS256"],audience=client,issuer=ISSUER,
                          options={"require":["exp","iat","iss","aud","sub","id"]},leeway=15)
        if claims.get("azp",client)!=client:raise LoginError("INVALID_AUDIENCE")
        if not isinstance(claims["sub"],str) or not 1<=len(claims["sub"])<=128:
            raise LoginError("INVALID_SUBJECT")
        if type(claims["iat"]) is not int or int(time.time())-claims["iat"]>ATTEMPT_TTL:
            raise LoginError("STALE_LOGIN")
        user_id=claims["id"]
        if isinstance(user_id,str) and PLAYER_ID.fullmatch(user_id):
            user_id=int(user_id)
        if type(user_id) is not int or not 0<user_id<2**52:raise LoginError("INVALID_PLAYER")
        raw=claims.get("given_name") or claims.get("name") or ""
        name="".join(ch for ch in raw if ch.isprintable()).strip()[:60] if isinstance(raw,str) else ""
        return {"player":"tg:"+str(user_id),"display_name":name or "Участник"}
    except (jwt.PyJWTError,ValueError,TypeError,KeyError,AttributeError):
        raise LoginError("INVALID_ID_TOKEN") from None


def exchange(attempt,query,origin,*bot):
    client,secret=credentials(*bot)
    code=one(query,"code")
    if not 1<=len(code)<=2048 or not code.isascii() or not all(32<ord(c)<127 for c in code):
        raise LoginError("INVALID_CODE")
    basic=base64.b64encode((client+":"+secret).encode()).decode()
    request=Request(ISSUER+"/token",data=urlencode({"grant_type":"authorization_code","code":code,
        "redirect_uri":origin+"/s/web/auth/callback","client_id":client,"code_verifier":attempt["verifier"]}).encode(),
        headers={"Authorization":"Basic "+basic,"Content-Type":"application/x-www-form-urlencoded","Accept":"application/json"})
    token=fetch_json(request).get("id_token")
    keys=fetch_json(Request(ISSUER+"/.well-known/jwks.json",headers={"Accept":"application/json"}))
    return verified_claims(token,client,keys)


def session(db,token):
    if not TOKEN.fullmatch(token):return None
    row=db.execute("SELECT player,display_name FROM main_web_account_sessions WHERE session_hash=? AND expires_at>?",
                   (digest(token),int(time.time()))).fetchone()
    if row is None:return None
    return {"player":row["player"],"display_name":row["display_name"]}


def create_session(db,claims,previous=""):
    if not re.fullmatch(r"tg:[1-9][0-9]{0,15}",claims["player"]):raise LoginError("INVALID_PLAYER")
    now=int(time.time())
    token=secrets.token_urlsafe(24)
    db.execute("DELETE FROM main_web_account_sessions WHERE expires_at<=?",(now,))
    if TOKEN.fullmatch(previous):
        db.execute("DELETE FROM main_web_account_sessions WHERE session_hash=?",(digest(previous),))
    db.execute("INSERT INTO main_web_account_sessions VALUES (?,?,?,?)",
               (digest(token),claims["player"],claims["display_name"],now+SESSION_TTL))
    return token


def revoke(db,token):
    if TOKEN.fullmatch(token):
            db.execute("DELETE FROM main_web_account_sessions WHERE session_hash=?",(digest(token),))
