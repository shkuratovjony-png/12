"""Import only Sovpali into its existing owned Amvera schema. No live bot/payment startup."""
import base64, hashlib, hmac, io, json, os, re, secrets, stat, time, zipfile
from pathlib import Path
import requests
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from cryptography.fernet import Fernet

SOURCE = "https://one2-1o22.onrender.com/internal/sovpali-transfer-v1"
SCHEMA = "sovpali"
HOST = "cnpg-shared-test-db-rw"
ROLE = "sovpali"
DATABASE = "projects"
BASE = Path("/data/sovpali-migration")
MAX_RAW = 120*1024*1024
MAX_ARCHIVE = 32*1024*1024
MAX_WIRE = 45*1024*1024
SEED = {"settings","city_aliases","city_hubs"}
def mark(name,value=True):
    print("SOVPALI_IMPORT",name,value,flush=True)
def require(cond,code):
    if not cond: raise RuntimeError(code)
def safe_name(n):
    return isinstance(n,str) and re.fullmatch(r"[a-z][a-z0-9_]{0,62}",n) is not None
def private_write(path,data):
    require(not path.is_symlink(),"UNSAFE_LOCAL_FILE")
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"wb") as f:
        f.write(data); f.flush(); os.fsync(f.fileno())
def destination_url():
    cfg=conninfo_to_dict(os.environ.get("DATABASE_URL",""))
    require(cfg.get("host") in (HOST,HOST+".tenant-ru-shkuratovjony.svc",HOST+".tenant-ru-shkuratovjony.svc.cluster.local",
             "amvera-shkuratovjony-cnpg-shared-test-db-rw") and cfg.get("dbname")==DATABASE and cfg.get("user")==ROLE and cfg.get("password"),"UNEXPECTED_DESTINATION_CONFIG")
    return make_conninfo(host=HOST,port=5432,dbname=DATABASE,user=ROLE,password=cfg["password"],
                         sslmode="prefer",connect_timeout=10,options="-c search_path="+SCHEMA)
def configure(db):
    db.execute("SET LOCAL search_path TO sovpali")
    db.execute("SET LOCAL TIME ZONE 'UTC'")
    db.execute("SET LOCAL DateStyle TO 'ISO, YMD'")
    db.execute("SET LOCAL extra_float_digits=3")
    db.execute("SET LOCAL bytea_output='hex'")
    name,role,schema=db.execute("SELECT current_database(),current_user,current_schema()").fetchone()
    require((name,role,schema)==(DATABASE,ROLE,SCHEMA),"DESTINATION_IDENTITY_MISMATCH")
    owner=db.execute("SELECT nspowner=(SELECT oid FROM pg_roles WHERE rolname=current_user) FROM pg_namespace WHERE nspname=%s",(SCHEMA,)).fetchone()
    require(owner and owner[0],"DESTINATION_SCHEMA_NOT_OWNED")
def tables(db):
    return [r[0] for r in db.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=%s AND table_type='BASE TABLE' ORDER BY table_name",(SCHEMA,))]
def columns(db,t):
    return [list(r) for r in db.execute("""SELECT a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,a.attidentity,a.attgenerated
        FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=%s AND c.relname=%s AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum""",(SCHEMA,t))]
def edges(db,known):
    rows=db.execute("""SELECT a.relname,bn.nspname,b.relname FROM pg_constraint k
        JOIN pg_class a ON a.oid=k.conrelid JOIN pg_namespace an ON an.oid=a.relnamespace
        JOIN pg_class b ON b.oid=k.confrelid JOIN pg_namespace bn ON bn.oid=b.relnamespace
        WHERE k.contype='f' AND an.nspname=%s ORDER BY 1,2,3""",(SCHEMA,)).fetchall()
    require(all(a in known and bs==SCHEMA and b in known for a,bs,b in rows),"DESTINATION_CROSS_SCHEMA_FK")
    return {(a,b) for a,_,b in rows}
def seqs(db,known):
    rows=db.execute("""SELECT s.relname,t.relname,a.attname FROM pg_class s
        JOIN pg_namespace n ON n.oid=s.relnamespace JOIN pg_depend d ON d.objid=s.oid
        AND d.classid='pg_class'::regclass AND d.refclassid='pg_class'::regclass AND d.deptype IN ('a','i')
        JOIN pg_class t ON t.oid=d.refobjid JOIN pg_namespace tn ON tn.oid=t.relnamespace
        JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=d.refobjsubid
        WHERE s.relkind='S' AND n.nspname=%s AND tn.nspname=%s ORDER BY 1""",(SCHEMA,SCHEMA)).fetchall()
    require(all(t in known for _,t,_ in rows),"DESTINATION_SEQUENCE_SCOPE")
    return {(t,c):s for s,t,c in rows}
def csv_query(t,cols):
    return sql.SQL('COPY (SELECT {} FROM {} AS r ORDER BY to_jsonb(r)::text COLLATE "C") TO STDOUT WITH (FORMAT CSV, FORCE_QUOTE *)').format(
        sql.SQL(",").join(sql.Identifier(c[0]) for c in cols),sql.Identifier(SCHEMA,t))
def hash_table(db,t,cols,out=None):
    h=hashlib.sha256(); size=0
    with db.cursor().copy(csv_query(t,cols)) as cp:
        for chunk in cp:
            size+=len(chunk)
            require(size<=MAX_RAW,"TABLE_TOO_LARGE")
            h.update(chunk)
            if out is not None: out.write(bytes(chunk))
    return h.hexdigest(),size
def count(db,t):
    return db.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(SCHEMA,t))).fetchone()[0]
def order_tables(known,links):
    deps={t:set() for t in known}
    for t,p in links:
        if t!=p: deps[t].add(p)
    order=[]
    while deps:
        ready=sorted(t for t,d in deps.items() if not d)
        require(ready,"FOREIGN_KEY_CYCLE")
        for t in ready: deps.pop(t); order.append(t)
        for d in deps.values(): d.difference_update(ready)
    return order
def get_snapshot(key):
    for attempt in range(8):
        body=json.dumps({"action":"snapshot","nonce":secrets.token_hex(16),"ts":int(time.time())},separators=(",",":")).encode()
        ak=hmac.new(base64.urlsafe_b64decode(key),b"sovpali-migration-auth-v1",hashlib.sha256).digest()
        sig=hmac.new(ak,body,hashlib.sha256).hexdigest()
        try:
            with requests.post(SOURCE,data=body,headers={"X-Sovpali-Migration-Proof":sig,"Content-Type":"application/json"},
                               timeout=(10,90),allow_redirects=False,stream=True) as r:
                mark("SOURCE_HTTP",r.status_code)
                if r.status_code==200:
                    buf=bytearray()
                    for c in r.iter_content(65536):
                        buf.extend(c); require(len(buf)<=MAX_WIRE,"WIRE_LIMIT")
                    return bytes(buf)
                if r.status_code not in (404,429,502,503,504): break
        except requests.RequestException as e:
            mark("SOURCE_CONNECTION_ERROR",type(e).__name__)
        if attempt<7: time.sleep(10)
    raise RuntimeError("SOURCE_EXPORT_NOT_READY")
def read_manifest(z):
    infos=z.infolist()
    require(sum(i.file_size for i in infos)<=MAX_RAW+2*1024*1024,"ARCHIVE_LIMIT")
    require(len(infos)==len({i.filename for i in infos}),"DUPLICATE_ARCHIVE_ENTRY")
    raw=z.read("manifest.json")
    require(len(raw)<=2*1024*1024,"MANIFEST_LIMIT")
    m=json.loads(raw)
    require(m.get("kind")=="sovpali-snapshot-v1" and m.get("source_db")=="sovpali_db" and m.get("source_schema")=="public" and int(m.get("source_version",0))//10000==16,"SOURCE_MANIFEST_SCOPE")
    require(re.fullmatch(r"[a-f0-9]{32}",m.get("snapshot","")) is not None,"SNAPSHOT_ID")
    specs=m.get("tables",{})
    require(isinstance(specs,dict) and {"users","profiles","settings"}.issubset(specs) and all(safe_name(t) for t in specs),"SOURCE_TABLE_SCOPE")
    require({i.filename for i in infos}=={"manifest.json"}|{"tables/"+t+".csv" for t in specs},"ARCHIVE_CONTENT_SCOPE")
    for t,s in specs.items():
        require(isinstance(s.get("count"),int) and s["count"]>=0 and re.fullmatch(r"[a-f0-9]{64}",s.get("sha256","")),"INVALID_TABLE_MANIFEST")
        cs=s.get("columns",[])
        require(cs and all(isinstance(c,list) and len(c)==5 and safe_name(c[0]) and not c[4] for c in cs) and len(cs)==len({c[0] for c in cs}),"INVALID_COLUMNS")
    return m
def backup_destination(db,known,seqmap,key):
    with io.BytesIO() as buf:
        meta={"schema":SCHEMA,"tables":{},"sequences":[]}
        total=0
        with zipfile.ZipFile(buf,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=5) as z:
            for t in known:
                cs=columns(db,t)
                with z.open("tables/"+t+".csv","w") as out:
                    sha,n=hash_table(db,t,cs,out)
                total+=n;require(total<=MAX_RAW,"DESTINATION_BACKUP_LIMIT")
                meta["tables"][t]={"columns":cs,"count":count(db,t),"sha256":sha}
            for (t,c),s in seqmap.items():
                v,called=db.execute(sql.SQL("SELECT last_value,is_called FROM {}").format(sql.Identifier(SCHEMA,s))).fetchone()
                meta["sequences"].append({"name":s,"table":t,"column":c,"last_value":int(v),"is_called":bool(called)})
            z.writestr("manifest.json",json.dumps(meta,separators=(",",":")))
        require(buf.tell()<=MAX_ARCHIVE,"DESTINATION_COMPRESSED_LIMIT")
        private_write(BASE/("destination-before-"+secrets.token_hex(8)+".fernet"),Fernet(key).encrypt(buf.getvalue()))
def run_initial_import():
    os.umask(0o077)
    require(not BASE.is_symlink(),"UNSAFE_MIGRATION_DIRECTORY")
    BASE.mkdir(mode=0o700,parents=True,exist_ok=True); os.chmod(BASE,0o700)
    done=BASE/"initial-import.json"
    if done.exists():
        require(not done.is_symlink() and stat.S_IMODE(done.stat().st_mode)==0o600,"UNSAFE_IMPORT_MARKER")
        old=json.loads(done.read_text())
        mark("ALREADY_IMPORTED_TABLES",int(old["table_count"]))
        return True
    key=os.environ.get("BACKUP_ENCRYPTION_KEY","").encode()
    cipher=Fernet(key)
    dsn=destination_url()
    # Read-only verification of the existing dedicated schema before requesting any data.
    with psycopg.connect(dsn) as db:
        db.execute("SET TRANSACTION READ ONLY")
        configure(db)
        known=tables(db)
        require(len(known)>=30 and {"users","profiles","settings"}.issubset(known),"DESTINATION_SCHEMA_NOT_READY")
        nonempty=[t for t in known if count(db,t)>0]
        mark("DESTINATION_NONEMPTY_TABLES",",".join(nonempty))
        require(set(nonempty).issubset(SEED),"DESTINATION_HAS_UNREVIEWED_ROWS")
    encrypted=get_snapshot(key)
    plain=cipher.decrypt(encrypted)
    require(len(plain)<=MAX_ARCHIVE,"SNAPSHOT_LIMIT")
    with zipfile.ZipFile(io.BytesIO(plain)) as z:
        m=read_manifest(z)
        specs=m["tables"]
        mark("SOURCE_TABLE_COUNT",len(specs))
        mark("SOURCE_SNAPSHOT_FROZEN",bool(m.get("frozen")))
        # Preserve the encrypted source snapshot locally, not in GitHub or logs.
        private_write(BASE/("source-"+m["snapshot"]+".fernet"),encrypted)
        with psycopg.connect(dsn) as db:
            configure(db)
            known=tables(db)
            require(set(known)==set(specs),"SOURCE_DESTINATION_TABLE_MISMATCH")
            for t in known:
                actual={c[0]:c for c in columns(db,t)}
                expected={c[0]:c for c in specs[t]["columns"]}
                if actual!=expected:
                    mark("SCHEMA_MISMATCH_TABLE",t)
                    raise RuntimeError("SOURCE_DESTINATION_COLUMNS_MISMATCH")
            links=edges(db,known)
            require(links=={tuple(x) for x in m["foreign_keys"]},"FOREIGN_KEY_MISMATCH")
            ordering=order_tables(known,links)
            seqmap=seqs(db,known)
            source_seq={(s["table"],s["column"]):s for s in m["sequences"]}
            require(set(seqmap)==set(source_seq),"SEQUENCE_OWNERSHIP_MISMATCH")
            # Lock only the dedicated Sovpali tables; never cascade into shared schemas.
            db.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(sql.SQL(",").join(sql.Identifier(SCHEMA,t) for t in known)))
            nonempty=[t for t in known if count(db,t)>0]
            require(set(nonempty).issubset(SEED),"DESTINATION_CHANGED_BEFORE_IMPORT")
            backup_destination(db,known,seqmap,key)
            mark("DESTINATION_BACKUP_ENCRYPTED")
            db.execute(sql.SQL("TRUNCATE {}").format(sql.SQL(",").join(sql.Identifier(SCHEMA,t) for t in known)))
            for t in ordering:
                spec=specs[t]; cs=spec["columns"]
                q=sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT CSV)").format(sql.Identifier(SCHEMA,t),sql.SQL(",").join(sql.Identifier(c[0]) for c in cs))
                h=hashlib.sha256()
                with z.open("tables/"+t+".csv") as inp,db.cursor().copy(q) as cp:
                    while True:
                        block=inp.read(65536)
                        if not block: break
                        h.update(block); cp.write(block)
                require(h.hexdigest()==spec["sha256"],"SOURCE_TABLE_HASH_MISMATCH")
                require(count(db,t)==spec["count"],"RESTORED_ROW_COUNT_MISMATCH")
                actual,_=hash_table(db,t,cs)
                if actual!=spec["sha256"]:
                    mark("RESTORED_HASH_MISMATCH_TABLE",t)
                    raise RuntimeError("RESTORED_CONTENT_HASH_MISMATCH")
            for (t,c),s in seqmap.items():
                src=source_seq[(t,c)]
                qualified=sql.Identifier(SCHEMA,s).as_string(db)
                db.execute("SELECT setval(%s::regclass,%s,%s)",(qualified,src["last_value"],src["is_called"]))
            summary={t:specs[t]["count"] for t in ("users","profiles","billing_web_orders") if t in specs}
            db.commit()
        private_write(done,json.dumps({"snapshot":m["snapshot"],"table_count":len(specs),"counts":summary,"frozen":bool(m.get("frozen")),"source_utc":m["created_utc"]},separators=(",",":")).encode())
        mark("TABLES_RESTORED_AND_HASH_VERIFIED",len(specs))
        for t,n in summary.items(): mark("ROWS_"+t.upper(),n)
        mark("INITIAL_IMPORT_COMPLETE_NO_BOT_OR_PAYMENT_START")
        return True
