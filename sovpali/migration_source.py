"""Temporary authenticated Sovpali-only migration export; no payment or Telegram writes."""
import base64
import hashlib
import hmac
import json
import os
import re
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path
from datetime import datetime, timezone
from flask import request, Response
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from cryptography.fernet import Fernet

SOURCE_DB = "sovpali_db"
SOURCE_ROLE = "sovpali_db_user"
SOURCE_HOST_PREFIX = "dpg-dbitdsks728c7388o5ug-a"
ROUTE = "/internal/sovpali-transfer-v1"
MAX_RAW = 120 * 1024 * 1024
MAX_ARCHIVE = 32 * 1024 * 1024
# Expire automatically after the approved migration window.
EXPIRES = datetime(2026, 12, 1, 23, 59, tzinfo=timezone.utc).timestamp()
LOCK = threading.Lock()
NONCES = {}
EXACT_ENV = {
    "BOT_TOKEN", "ADMIN_USERNAME", "ADMIN_PASSWORD", "FLASK_SECRET", "WEBHOOK_SECRET",
    "OPENAI_API_KEY", "SETUP_SECRET", "SOVPALI_BOT_USERNAME",
}
ALLOWED_PREFIXES = ("OZON_PAY_", "SOVPALI_WEB_", "SOVPALI_FISCAL_", "SOVPALI_RECEIPT_", "SOVPALI_AI_", "LIFECYCLE_")
def auth_key(key):
    return hmac.new(base64.urlsafe_b64decode(key),b"sovpali-migration-auth-v1",hashlib.sha256).digest()

def proof(key, body):
    return hmac.new(auth_key(key),body,hashlib.sha256).hexdigest()

# Exact inventory verified in the dedicated Amvera sovpali schema.
ACTIVE_TABLES = frozenset(["affiliate_codes","affiliate_payout_requests","affiliate_referrals","affiliate_rewards","audit_events","billing_checkout_revocations","billing_checkout_tickets","billing_receipt_contacts","billing_web_orders","cabinet_skipped_candidates","city_aliases","city_hubs","communication_request_deliveries","communication_requests","friend_invite_codes","friend_invite_referrals","intro_orders","intro_participant_locks","lifecycle_prefs","lifecycle_sends","match_offers","pair_direction_locks","profile_city_map","profile_history","profile_photo_uploads","profiles","referral_source_claims","settings","users","web_coach_reports","web_intro_credits","web_premium_memberships","web_product_grants","web_purchase_bindings"])

# Include Sovpali legacy records, but never export the seven Poehali tables.
LEGACY_TABLES = frozenset(["bot_messages","funnel_state","match_pair_directions","match_push_timezones","match_push_views","match_pushes","natal_profile_data","onboarding_drafts","pair_read_followups","payments","project_admin_campaigns","project_admin_deliveries","project_admin_identities","web_checkout_auth_codes"])
ACTIVE_TABLES = ACTIVE_TABLES | LEGACY_TABLES

def row_filter(t):
    if t in ("project_admin_campaigns","project_admin_identities"):
        return sql.SQL(" WHERE r.project = 'sovpali'")
    if t == "project_admin_deliveries":
        return sql.SQL(" WHERE EXISTS (SELECT 1 FROM public.project_admin_campaigns c WHERE c.id=r.campaign AND c.project='sovpali')")
    return sql.SQL("")

def table_schema(db,t):
    defaults=db.execute("""SELECT a.attname,pg_get_expr(d.adbin,d.adrelid)
        FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        WHERE n.nspname='public' AND c.relname=%s AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum""",(t,)).fetchall()
    constraints=db.execute("""SELECT k.conname,k.contype,pg_get_constraintdef(k.oid,true)
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname=%s ORDER BY k.contype,k.conname""",(t,)).fetchall()
    indexes=db.execute("""SELECT idx.relname,pg_get_indexdef(i.indexrelid)
        FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_class idx ON idx.oid=i.indexrelid
        WHERE n.nspname='public' AND c.relname=%s AND i.indisvalid
        AND NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conindid=i.indexrelid)
        ORDER BY idx.relname""",(t,)).fetchall()
    triggers=db.execute("""SELECT count(*) FROM pg_trigger g JOIN pg_class c ON c.oid=g.tgrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relname=%s AND NOT g.tgisinternal""",(t,)).fetchone()[0]
    if triggers: raise RuntimeError("Unsupported source trigger")
    return {"defaults":[list(r) for r in defaults],"constraints":[list(r) for r in constraints],"indexes":[list(r) for r in indexes]}

def export_snapshot(key, frozen, action):
    dsn=os.environ.get("DATABASE_URL","")
    cfg=conninfo_to_dict(dsn)
    print("SOVPALI_SOURCE_SCOPE", "db",cfg.get("dbname")==SOURCE_DB,"role",cfg.get("user")==SOURCE_ROLE,"host",cfg.get("host","").startswith(SOURCE_HOST_PREFIX),flush=True)
    if cfg.get("dbname")!=SOURCE_DB or cfg.get("user")!=SOURCE_ROLE or not cfg.get("host","").startswith(SOURCE_HOST_PREFIX):
        raise RuntimeError("Unexpected source database")
    with psycopg.connect(dsn,connect_timeout=10) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL search_path TO public")
        db.execute("SET LOCAL TIME ZONE 'UTC'")
        db.execute("SET LOCAL DateStyle TO 'ISO, YMD'")
        db.execute("SET LOCAL extra_float_digits=3")
        db.execute("SET LOCAL bytea_output='hex'")
        name,role,ver=db.execute("SELECT current_database(),current_user,current_setting('server_version_num')").fetchone()
        if (name,role)!=(SOURCE_DB,SOURCE_ROLE) or int(ver)//10000!=16:
            raise RuntimeError("Source identity mismatch")
        all_tables=[r[0] for r in db.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY table_name")]
        excluded=sorted(set(all_tables)-ACTIVE_TABLES)
        missing=sorted(ACTIVE_TABLES-set(all_tables))
        print("SOVPALI_SOURCE_TABLE_COUNT",len(all_tables),flush=True)
        if excluded and all(re.fullmatch(r"[a-z][a-z0-9_]{0,62}",n) for n in excluded):
            print("SOVPALI_EXCLUDED_TABLE_METADATA",",".join(excluded),flush=True)
        if missing:
            print("SOVPALI_MISSING_ACTIVE_TABLES",",".join(missing),flush=True)
            raise RuntimeError("Source table scope mismatch")
        tables=sorted(ACTIVE_TABLES)
        print("SOVPALI_ACTIVE_TABLE_COUNT",len(tables),flush=True)
        if action=="probe":
            info={"kind":"sovpali-probe-v1","frozen":frozen,"tables":tables,"version":int(ver)}
            return Fernet(key).encrypt(json.dumps(info,separators=(",",":")).encode())
        manifest={"kind":"sovpali-snapshot-v1","snapshot":uuid.uuid4().hex,
                  "source_db":SOURCE_DB,"source_schema":"public","source_version":int(ver),
                  "frozen":bool(frozen),"created_utc":datetime.now(timezone.utc).isoformat(),
                  "tables":{},"foreign_keys":[],"sequences":[]}
        edges=db.execute("""SELECT a.relname,bn.nspname,b.relname
             FROM pg_constraint k JOIN pg_class a ON a.oid=k.conrelid
             JOIN pg_namespace an ON an.oid=a.relnamespace
             JOIN pg_class b ON b.oid=k.confrelid JOIN pg_namespace bn ON bn.oid=b.relnamespace
             WHERE k.contype='f' AND an.nspname='public' ORDER BY 1,2,3""").fetchall()
        for a,b_schema,b in edges:
            if a not in tables:
                continue
            if b_schema!="public" or b not in tables:
                raise RuntimeError("Cross-project foreign key")
            manifest["foreign_keys"].append([a,b])
        seqs=db.execute("""SELECT s.relname,t.relname,a.attname
             FROM pg_class s JOIN pg_namespace n ON n.oid=s.relnamespace
             JOIN pg_depend d ON d.objid=s.oid AND d.classid='pg_class'::regclass
             AND d.refclassid='pg_class'::regclass AND d.deptype IN ('a','i')
             JOIN pg_class t ON t.oid=d.refobjid JOIN pg_namespace tn ON tn.oid=t.relnamespace
             JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=d.refobjsubid
             WHERE s.relkind='S' AND n.nspname='public' AND tn.nspname='public'
             ORDER BY 1""").fetchall()
        for seq,t,col in seqs:
            if t not in tables: continue
            value,called=db.execute(sql.SQL("SELECT last_value,is_called FROM {}").format(sql.Identifier("public",seq))).fetchone()
            params=db.execute("""SELECT format_type(p.seqtypid,NULL),p.seqstart,p.seqincrement,p.seqmax,p.seqmin,p.seqcache,p.seqcycle
                FROM pg_sequence p JOIN pg_class c ON c.oid=p.seqrelid JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='public' AND c.relname=%s""",(seq,)).fetchone()
            manifest["sequences"].append({"name":seq,"table":t,"column":col,"last_value":int(value),"is_called":bool(called),"params":list(params)})
        manifest["settings"]={k:v for k,v in os.environ.items()
            if k in EXACT_ENV or k.startswith(ALLOWED_PREFIXES)}
        total=0
        with tempfile.TemporaryFile() as tmp:
            with zipfile.ZipFile(tmp,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=5) as z:
                for t in tables:
                    cols=db.execute("""SELECT a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,a.attidentity,a.attgenerated
                        FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
                        JOIN pg_namespace n ON n.oid=c.relnamespace
                        WHERE n.nspname='public' AND c.relname=%s AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum""",(t,)).fetchall()
                    if not cols or any(c[4] for c in cols): raise RuntimeError("Unsupported generated column")
                    where=row_filter(t)
                    count=db.execute(sql.SQL("SELECT count(*) FROM {} AS r{}").format(sql.Identifier("public",t),where)).fetchone()[0]
                    manifest["tables"][t]={"columns":[list(c) for c in cols],"count":count,"schema":table_schema(db,t)}
                    q=sql.SQL("COPY (SELECT {} FROM {} AS r{} ORDER BY to_jsonb(r)::text COLLATE \"C\") TO STDOUT WITH (FORMAT CSV, FORCE_QUOTE *)").format(sql.SQL(",").join(sql.Identifier(c[0]) for c in cols),sql.Identifier("public",t),where)
                    digest=hashlib.sha256()
                    with z.open("tables/"+t+".csv","w") as out,db.cursor().copy(q) as copy:
                        for block in copy:
                            total+=len(block)
                            if total>MAX_RAW: raise RuntimeError("Snapshot too large")
                            digest.update(block)
                            out.write(bytes(block))
                    manifest["tables"][t]["sha256"]=digest.hexdigest()
                z.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False,separators=(",",":")))
            if tmp.tell()>MAX_ARCHIVE: raise RuntimeError("Compressed snapshot too large")
            tmp.seek(0)
            return Fernet(key).encrypt(tmp.read())

def mount_transfer(app,frozen=False):
    @app.post(ROUTE)
    def sovpali_transfer():
        if time.time()>EXPIRES or os.getenv("SOVPALI_MIGRATION_MODE","prepare")=="disabled":
            return Response("not found",404)
        key=os.getenv("BACKUP_ENCRYPTION_KEY","").encode("ascii")
        try:
            if request.content_length is None or request.content_length>1024: raise ValueError()
            body=request.get_data(cache=False)
            if not hmac.compare_digest(request.headers.get("X-Sovpali-Migration-Proof",""),proof(key,body)): raise ValueError()
            params=json.loads(body)
            nonce=params.get("nonce","")
            stamp=int(params.get("ts",0))
            action=params.get("action")
            if not re.fullmatch(r"[a-f0-9]{32}",nonce) or abs(time.time()-stamp)>180 or action not in ("probe","snapshot"): raise ValueError()
        except Exception:
            return Response("not found",404)
        if not LOCK.acquire(blocking=False): return Response("busy",429)
        try:
            now=time.time()
            for n,ts in list(NONCES.items()):
                if now-ts>360: NONCES.pop(n,None)
            if nonce in NONCES: return Response("not found",404)
            NONCES[nonce]=now
            payload=export_snapshot(key,frozen,action)
            print("SOVPALI_MIGRATION_EXPORT_OK",action,"frozen",bool(frozen),flush=True)
            return Response(payload,200,content_type="application/octet-stream",headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})
        except Exception as e:
            # Never log connection strings, SQL values, customer records, or credential details.
            known={"Unexpected source database","Source identity mismatch","Source table scope mismatch","Cross-project foreign key","Sequence scope mismatch","Unsupported generated column","Snapshot too large","Compressed snapshot too large","Unsupported source trigger"}
            reason=str(e) if isinstance(e,RuntimeError) and str(e) in known else type(e).__name__
            print("SOVPALI_MIGRATION_EXPORT_FAILED",reason,flush=True)
            return Response("migration export unavailable",503)
        finally:
            LOCK.release()
