"""Scoped final migration: extend the previously imported dedicated schema, then
restore a final authenticated snapshot after the source has stopped all workers."""
import io,json,os,re,secrets,stat,time,zipfile,hashlib
from datetime import datetime,timezone
import psycopg
from psycopg import sql
from cryptography.fernet import Fernet
import migration_destination as m

CORE=frozenset("affiliate_codes affiliate_payout_requests affiliate_referrals affiliate_rewards audit_events billing_checkout_revocations billing_checkout_tickets billing_receipt_contacts billing_web_orders cabinet_skipped_candidates city_aliases city_hubs communication_request_deliveries communication_requests friend_invite_codes friend_invite_referrals intro_orders intro_participant_locks lifecycle_prefs lifecycle_sends match_offers pair_direction_locks profile_city_map profile_history profile_photo_uploads profiles referral_source_claims settings users web_coach_reports web_intro_credits web_premium_memberships web_product_grants web_purchase_bindings".split())
LEGACY=frozenset("bot_messages funnel_state match_pair_directions match_push_timezones match_push_views match_pushes natal_profile_data onboarding_drafts pair_read_followups payments project_admin_campaigns project_admin_deliveries project_admin_identities web_checkout_auth_codes".split())
EXPECTED=CORE|LEGACY
BASE=m.BASE
URL="https://sovpali-test-shkuratovjony.msk1.amvera.tech"
SAFE_TYPES=re.compile(r"^(?:text|bigint|integer|smallint|boolean|jsonb?|bytea|uuid|date|real|double precision|numeric(?:\(\d+(?:,\s*\d+)?\))?|character varying(?:\(\d+\))?|character(?:\(\d+\))?|timestamp(?:\(\d+\))? (?:with|without) time zone|time(?:\(\d+\))? (?:with|without) time zone)$")
def require(ok,code):
    if not ok: raise RuntimeError(code)
def mark(k,v=True): print("SOVPALI_CUTOVER",k,v,flush=True)
def secure_read(path):
    require(path.is_file() and not path.is_symlink() and stat.S_IMODE(path.stat().st_mode)==0o600,"UNSAFE_MIGRATION_FILE")
    return path.read_bytes()
def marker(name):
    p=BASE/(name+".json")
    return json.loads(secure_read(p)) if p.exists() else None
def save_marker(name,manifest):
    data={"snapshot":manifest["snapshot"],"table_count":len(manifest["tables"]),
          "frozen":manifest["frozen"],"source_utc":manifest["created_utc"],
          "counts":{t:manifest["tables"][t]["count"] for t in ("users","profiles","billing_web_orders")}}
    p=BASE/(name+".json")
    tmp=BASE/("marker-"+secrets.token_hex(8))
    m.private_write(tmp,json.dumps(data,separators=(",",":")).encode())
    os.replace(tmp,p)
    return data
def manifest_for(rec,key):
    require(rec and re.fullmatch(r"[a-f0-9]{32}",rec.get("snapshot","")),"INVALID_LOCAL_SNAPSHOT")
    data=secure_read(BASE/("source-"+rec["snapshot"]+".fernet"))
    with zipfile.ZipFile(io.BytesIO(Fernet(key).decrypt(data))) as z:
        return m.read_manifest(z)
def setup_dir():
    os.umask(0o077)
    require(not BASE.is_symlink(),"UNSAFE_MIGRATION_DIRECTORY")
    BASE.mkdir(mode=0o700,parents=True,exist_ok=True)
    os.chmod(BASE,0o700)
def expr(value):
    # These are PostgreSQL catalog definitions from the authenticated source.
    # Reject multiple statements, external namespaces, and commands.
    require(isinstance(value,str) and len(value)<=12000 and not any(x in value for x in (";","--","/*","\x00")),"UNSUPPORTED_DDL_EXPRESSION")
    checked=re.sub(r"\bON\s+(?:DELETE|UPDATE)\b","ON_ACTION",value,flags=re.I)
    require(not re.search(r"\b(?:COPY|ALTER|DROP|TRUNCATE|INSERT|DELETE|UPDATE|GRANT|REVOKE|EXECUTE|SECURITY\s+DEFINER)\b",checked,re.I),"UNSAFE_DDL_EXPRESSION")
    return sql.SQL(re.sub(r'\bpublic\.',"sovpali.",value))
def check_baseline(db,baseline,known):
    require(set(known)==set(baseline["tables"]),"LOCAL_SCHEMA_CHANGED")
    for t in known:
        spec=baseline["tables"][t]
        require(count_eq(db,t,spec),"LOCAL_DATA_CHANGED")
    mark("BASELINE_VERIFIED",len(known))
def count_eq(db,t,spec):
    return m.count(db,t)==spec["count"] and m.hash_table(db,t,spec["columns"])[0]==spec["sha256"]
def create_missing(db,manifest,missing):
    if not missing:return
    specs=manifest["tables"]
    require(set(missing).issubset(LEGACY),"UNEXPECTED_NEW_TABLE")
    for seq in manifest["sequences"]:
        if seq["table"] not in missing:continue
        n=seq["name"];p=seq.get("params")
        require(m.safe_name(n) and p and len(p)==7 and p[0] in ("bigint","integer","smallint"),"UNSUPPORTED_SEQUENCE")
        require(all(type(v) is int for v in p[1:6]) and type(p[6]) is bool,"INVALID_SEQUENCE_PARAMETERS")
        db.execute(sql.SQL("CREATE SEQUENCE {} AS {} INCREMENT BY {} MINVALUE {} MAXVALUE {} START WITH {} CACHE {} {}").format(
            sql.Identifier(m.SCHEMA,n),sql.SQL(p[0]),sql.Literal(p[2]),sql.Literal(p[4]),sql.Literal(p[3]),sql.Literal(p[1]),sql.Literal(p[5]),sql.SQL("CYCLE" if p[6] else "NO CYCLE")))
    for t in sorted(missing):
        spec=specs[t];schema=spec.get("schema")
        require(isinstance(schema,dict),"MISSING_SOURCE_SCHEMA")
        defaults=dict(schema.get("defaults",[]));defs=[]
        for name,typ,notnull,identity,generated in spec["columns"]:
            require(m.safe_name(name) and SAFE_TYPES.fullmatch(typ) and not identity and not generated,"UNSUPPORTED_COLUMN_TYPE")
            d=sql.Identifier(name)+sql.SQL(" ")+sql.SQL(typ)
            if name in defaults:d+=sql.SQL(" DEFAULT ")+expr(defaults[name])
            if notnull:d+=sql.SQL(" NOT NULL")
            defs.append(d)
        db.execute(sql.SQL("CREATE TABLE {} ({})").format(sql.Identifier(m.SCHEMA,t),sql.SQL(",").join(defs)))
    for seq in manifest["sequences"]:
        if seq["table"] in missing:
            db.execute(sql.SQL("ALTER SEQUENCE {} OWNED BY {}").format(sql.Identifier(m.SCHEMA,seq["name"]),sql.Identifier(m.SCHEMA,seq["table"],seq["column"])))
    # Create unique / primary / check constraints before foreign keys.
    for want_fk in (False,True):
        for t in sorted(missing):
            for name,typ,definition in specs[t]["schema"]["constraints"]:
                require(m.safe_name(name) and typ in ("p","u","c","f","x"),"UNSUPPORTED_CONSTRAINT")
                if (typ=="f")!=want_fk:continue
                db.execute(sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} {}").format(sql.Identifier(m.SCHEMA,t),sql.Identifier(name),expr(definition)))
    for t in sorted(missing):
        for name,definition in specs[t]["schema"]["indexes"]:
            require(m.safe_name(name) and re.match(r"^CREATE (?:UNIQUE )?INDEX ",definition),"UNSUPPORTED_INDEX")
            db.execute(expr(definition))
    mark("LEGACY_SCHEMA_CREATED",len(missing))

def fetch(key):
    encrypted=m.get_snapshot(key)
    plain=Fernet(key).decrypt(encrypted)
    require(len(plain)<=m.MAX_ARCHIVE,"SNAPSHOT_LIMIT")
    with zipfile.ZipFile(io.BytesIO(plain)) as z:
        manifest=m.read_manifest(z)
    require(set(manifest["tables"])==EXPECTED,"FULL_SOURCE_SCHEMA_NOT_READY")
    # Require the extended format (not an old 34-table source deployment).
    require(all("schema" in x for x in manifest["tables"].values()),"MISSING_SOURCE_SCHEMA")
    dt=datetime.fromisoformat(manifest["created_utc"])
    require(abs((datetime.now(timezone.utc)-dt).total_seconds())<600,"STALE_SOURCE_SNAPSHOT")
    path=BASE/("source-"+manifest["snapshot"]+".fernet")
    m.private_write(path,encrypted)
    return manifest,plain
def restore(manifest,plain,baseline,key,stage):
    specs=manifest["tables"];known0=set(baseline["tables"])
    with zipfile.ZipFile(io.BytesIO(plain)) as z,psycopg.connect(m.destination_url()) as db:
        m.configure(db)
        db.execute("SELECT pg_advisory_xact_lock(5260138204427921)")
        known=m.tables(db)
        require(set(known)==known0,"LOCAL_SCHEMA_CHANGED")
        db.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(sql.SQL(",").join(sql.Identifier(m.SCHEMA,t) for t in known)))
        check_baseline(db,baseline,known)
        m.backup_destination(db,known,m.seqs(db,known),key)
        mark("DESTINATION_BACKUP_SAVED")
        create_missing(db,manifest,set(specs)-set(known))
        known=m.tables(db)
        require(set(known)==set(specs),"DESTINATION_TABLE_MISMATCH")
        for t in known:
            actual={c[0]:c for c in m.columns(db,t)}
            expected={c[0]:c for c in specs[t]["columns"]}
            if actual!=expected:
                mark("COLUMN_MISMATCH_TABLE",t);raise RuntimeError("SOURCE_DESTINATION_COLUMNS_MISMATCH")
        links=m.edges(db,known)
        require(links=={tuple(x) for x in manifest["foreign_keys"]},"FOREIGN_KEY_MISMATCH")
        ordering=m.order_tables(known,links)
        seqmap=m.seqs(db,known)
        srcseq={(s["table"],s["column"]):s for s in manifest["sequences"]}
        require(set(seqmap)==set(srcseq),"SEQUENCE_OWNERSHIP_MISMATCH")
        db.execute(sql.SQL("TRUNCATE {}").format(sql.SQL(",").join(sql.Identifier(m.SCHEMA,t) for t in known)))
        for t in ordering:
            spec=specs[t];cs=spec["columns"]
            q=sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT CSV)").format(sql.Identifier(m.SCHEMA,t),sql.SQL(",").join(sql.Identifier(c[0]) for c in cs))
            h=hashlib.sha256()
            with z.open("tables/"+t+".csv") as inp,db.cursor().copy(q) as cp:
                while True:
                    data=inp.read(65536)
                    if not data:break
                    h.update(data);cp.write(data)
            require(h.hexdigest()==spec["sha256"],"SOURCE_HASH_MISMATCH")
            if not count_eq(db,t,spec):
                mark("RESTORED_TABLE_MISMATCH",t);raise RuntimeError("RESTORED_CONTENT_HASH_MISMATCH")
        # RESTART is transactional, unlike setval. Preserve the next generated value.
        for pair,n in seqmap.items():
            seq=srcseq[pair];p=seq["params"]
            nxt=seq["last_value"]+(p[2] if seq["is_called"] else 0)
            if p[6] and nxt>p[3]:nxt=p[4]
            if p[6] and nxt<p[4]:nxt=p[3]
            require(p[4]<=nxt<=p[3],"SEQUENCE_OUT_OF_RANGE")
            db.execute(sql.SQL("ALTER SEQUENCE {} RESTART WITH {}").format(sql.Identifier(m.SCHEMA,n),sql.Literal(nxt)))
        # Save a pending marker before commit; a restart can recover by verifying hashes.
        pending={"snapshot":manifest["snapshot"],"table_count":len(specs),"frozen":manifest["frozen"],"source_utc":manifest["created_utc"]}
        p=BASE/(stage+".pending.json")
        if p.exists():p.unlink()
        m.private_write(p,json.dumps(pending).encode())
        db.commit()
    rec=save_marker(stage,manifest)
    p=BASE/(stage+".pending.json")
    if p.exists():p.unlink()
    mark("TABLES_HASH_VERIFIED",len(specs))
    for k,v in rec["counts"].items():mark("ROWS_"+k.upper(),v)
    mark("FROZEN_SNAPSHOT_IMPORTED",bool(manifest["frozen"]))
    return manifest
def recover_pending(stage,key):
    rec=marker(stage+".pending")
    if not rec:return None
    candidate=manifest_for(rec,key)
    with psycopg.connect(m.destination_url()) as db:
        m.configure(db)
        db.execute("SET TRANSACTION READ ONLY")
        known=m.tables(db)
        if set(known)==set(candidate["tables"]) and all(count_eq(db,t,candidate["tables"][t]) for t in known):
            save_marker(stage,candidate)
            (BASE/(stage+".pending.json")).unlink()
            mark("COMMITTED_SNAPSHOT_RECOVERED",stage)
            return candidate
    return None

def prepare(key):
    setup_dir()
    rec=marker("staged-full")
    if rec:return manifest_for(rec,key)
    recovered=recover_pending("staged-full",key)
    if recovered:return recovered
    baseline=manifest_for(marker("initial-import"),key)
    require(set(baseline["tables"])==CORE,"INITIAL_IMPORT_SCOPE_MISMATCH")
    manifest,plain=fetch(key)
    # Stage only from the live source. Never silently activate from a stale or unapproved copy.
    require(not manifest["frozen"],"SOURCE_ALREADY_FROZEN_BEFORE_STAGE")
    return restore(manifest,plain,baseline,key,"staged-full")
def finalize(key):
    setup_dir()
    rec=marker("final-full")
    if rec:return manifest_for(rec,key)
    recovered=recover_pending("final-full",key)
    if recovered:return recovered
    baseline=manifest_for(marker("staged-full"),key)
    manifest,plain=fetch(key)
    require(manifest["frozen"] is True,"SOURCE_NOT_FROZEN")
    return restore(manifest,plain,baseline,key,"final-full")

def runtime_env(manifest):
    env=manifest.get("settings",{})
    require(isinstance(env,dict),"SOURCE_SETTINGS_MISSING")
    required=("BOT_TOKEN","FLASK_SECRET","WEBHOOK_SECRET","OZON_PAY_ACCESS_KEY","OZON_PAY_SECRET_KEY","OZON_PAY_NOTIFICATION_SECRET_KEY")
    require(all(isinstance(env.get(k),str) and env[k].strip() for k in required),"SOURCE_REQUIRED_CREDENTIALS_MISSING")
    require(env.get("OZON_PAY_MODE","").strip().lower()=="live" and env.get("SOVPALI_FISCAL_RECEIPTS_ENABLED","").strip()=="1","SOURCE_PAYMENTS_NOT_READY")
    require(env.get("BOT_TOKEN")==os.environ.get("BOT_TOKEN"),"BOT_TOKEN_MISMATCH")
    allowed={"BOT_TOKEN","ADMIN_USERNAME","ADMIN_PASSWORD","FLASK_SECRET","WEBHOOK_SECRET","OPENAI_API_KEY","SETUP_SECRET","SOVPALI_BOT_USERNAME"}
    prefixes=("OZON_PAY_","SOVPALI_WEB_","SOVPALI_FISCAL_","SOVPALI_RECEIPT_","SOVPALI_AI_","LIFECYCLE_")
    values={k:v for k,v in env.items() if isinstance(v,str) and (k in allowed or k.startswith(prefixes))}
    values.update({"DATABASE_URL":m.destination_url(),"PUBLIC_URL":URL,"WEBHOOK_BASE_URL":URL,
                   "SOVPALI_RUNTIME_MODE":"active","SOVPALI_TELEGRAM_TRANSPORT":"polling","PORT":"10000",
                   "SOVPALI_WEB_CONTACTS_LIVE":"1","SOVPALI_WEB_PREMIUM_LIVE":"1","SOVPALI_WEB_COACH_LIVE":"0","SOVPALI_WEB_WORKSHOP_LIVE":"0"})
    return values
