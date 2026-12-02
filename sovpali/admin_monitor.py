"""Opt-in private owner bot. A distinct token and allowed chat are required."""
import os,time,re,threading
from datetime import datetime,date,time as day_time,timezone,timedelta
from zoneinfo import ZoneInfo
import requests

SKU={"contact":"Запрос на знакомство","premium":"Premium"}
KEYBOARD={"keyboard":[[{"text":"📊 Сводка"},{"text":"👥 Участники"}],
    [{"text":"🛒 Заказы"},{"text":"💰 Оплаты"}],
    [{"text":"💳 Оборот"},{"text":"🔄 Обновить"}],
    [{"text":"📅 Сегодня"},{"text":"📈 За всё время"}]],
    "resize_keyboard":True,"is_persistent":True}

def clean(value,limit=80):
    return " ".join(str(value or "").split())[:limit] or "Не указано"

def money(kopecks):
    whole,rest=divmod(int(kopecks or 0),100)
    return f"{whole:,}".replace(","," ")+(f",{rest:02d}" if rest else "")+" ₽"

def years(value,today):
    try:
        birthday=datetime.strptime(str(value),"%d.%m.%Y").date()
        age=today.year-birthday.year-((today.month,today.day)<(birthday.month,birthday.day))
        return str(age) if 18<=age<=120 else "Не указан"
    except (ValueError,TypeError):return "Не указан"

def owner_message(update,owner):
    m=update.get("message") or {}
    chat=m.get("chat") or {}
    sender=m.get("from") or {}
    if chat.get("type")!="private" or type(chat.get("id")) is not int or chat["id"]<=0 or sender.get("id")!=chat["id"]:
        return None
    return m if not owner or chat["id"]==owner else None

def install(db):
    # Atomic event capture, no historic backfill; fail quickly on DDL contention.
    with db() as c:
        c.execute("SET LOCAL lock_timeout = '2s'")
        c.execute("SET LOCAL statement_timeout = '10s'")
        c.execute("""CREATE TABLE IF NOT EXISTS sovpali_owner_outbox(
          seq BIGSERIAL PRIMARY KEY, kind TEXT NOT NULL, entity TEXT NOT NULL,
          created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
          sent_at TIMESTAMPTZ, lease_until TIMESTAMPTZ,
          attempts INTEGER NOT NULL DEFAULT 0,
          next_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(), UNIQUE(kind,entity))""")
        c.execute("""CREATE INDEX IF NOT EXISTS sovpali_owner_pending
          ON sovpali_owner_outbox(next_at,seq) WHERE sent_at IS NULL""")
        c.execute("""CREATE OR REPLACE FUNCTION sovpali_owner_enqueue()
          RETURNS trigger LANGUAGE plpgsql AS $$
          BEGIN
            IF TG_TABLE_NAME='users' THEN
              INSERT INTO sovpali_owner_outbox(kind,entity) VALUES('user',NEW.id::text)
                ON CONFLICT(kind,entity) DO NOTHING;
            ELSIF TG_TABLE_NAME='profiles' THEN
              INSERT INTO sovpali_owner_outbox(kind,entity) VALUES('profile',NEW.user_id::text)
                ON CONFLICT(kind,entity) DO NOTHING;
            ELSIF TG_TABLE_NAME='billing_web_orders' THEN
              IF NEW.product_key IN ('contact','premium') AND NEW.currency_code='643' THEN
                IF TG_OP='INSERT' THEN
                  INSERT INTO sovpali_owner_outbox(kind,entity) VALUES('order',NEW.order_id)
                    ON CONFLICT(kind,entity) DO NOTHING;
                  IF NEW.status='paid' AND NEW.paid_at IS NOT NULL AND NEW.paid_at<>'' THEN
                    INSERT INTO sovpali_owner_outbox(kind,entity) VALUES('paid',NEW.order_id)
                      ON CONFLICT(kind,entity) DO NOTHING;
                  END IF;
                ELSIF NEW.status='paid' AND OLD.status IS DISTINCT FROM NEW.status
                    AND NEW.paid_at IS NOT NULL AND NEW.paid_at<>'' THEN
                  INSERT INTO sovpali_owner_outbox(kind,entity) VALUES('paid',NEW.order_id)
                    ON CONFLICT(kind,entity) DO NOTHING;
                END IF;
              END IF;
            END IF;
            RETURN NEW;
          END; $$""")
        for table,trigger,event in (
            ("users","sovpali_owner_user","AFTER INSERT"),
            ("profiles","sovpali_owner_profile","AFTER INSERT"),
            ("billing_web_orders","sovpali_owner_order","AFTER INSERT OR UPDATE OF status")):
            exists=c.execute("""SELECT 1 FROM pg_trigger WHERE tgname=?
                AND tgrelid=to_regclass(?) AND NOT tgisinternal""",(trigger,table)).fetchone()
            if not exists:
                c.execute(f"CREATE TRIGGER {trigger} {event} ON {table} FOR EACH ROW EXECUTE FUNCTION sovpali_owner_enqueue()")

def claim(db):
    with db() as c:
        return c.execute("""WITH picked AS (
            SELECT seq FROM sovpali_owner_outbox
            WHERE sent_at IS NULL AND next_at<=clock_timestamp()
              AND (lease_until IS NULL OR lease_until<clock_timestamp())
            ORDER BY seq LIMIT 1 FOR UPDATE SKIP LOCKED
          ) UPDATE sovpali_owner_outbox AS o
            SET lease_until=clock_timestamp()+interval '90 seconds', attempts=o.attempts+1
            FROM picked WHERE o.seq=picked.seq RETURNING o.seq,o.kind,o.entity,o.attempts""").fetchone()

def delivered(db,seq):
    with db() as c:
        c.execute("UPDATE sovpali_owner_outbox SET sent_at=clock_timestamp(),lease_until=NULL WHERE seq=?",(seq,))

def defer(db,row):
    delay=min(300,2**min(int(row["attempts"]),8))
    with db() as c:
        c.execute("""UPDATE sovpali_owner_outbox SET lease_until=NULL,
           next_at=clock_timestamp()+make_interval(secs=>?) WHERE seq=?""",(delay,row["seq"]))

def read_one(db,sql,args=()):
    with db() as c:return c.execute(sql,args).fetchone()

def text_for(db,event,tz):
    kind,key=event["kind"],event["entity"]
    if kind=="user":
        row=read_one(db,"SELECT first_name FROM users WHERE id=?",(int(key),))
        if not row:return None
        return "👤 Новый участник\nИмя: "+clean(row["first_name"])+"\nРегистрация начата."
    if kind=="profile":
        row=read_one(db,"SELECT name,gender,city,birth_date FROM profiles WHERE user_id=?",(int(key),))
        if not row:return None
        return ("💞 Анкета заполнена\nИмя: "+clean(row["name"])+"\nВозраст: "+years(row["birth_date"],datetime.now(tz).date())
            +"\nПол: "+clean(row["gender"])+"\nГород: "+clean(row["city"]))
    if kind in ("order","paid"):
        row=read_one(db,"""SELECT product_key,amount_kopecks,status,paid_at
          FROM billing_web_orders WHERE order_id=? AND product_key IN ('contact','premium')
          AND currency_code='643'""",(key,))
        if not row:return None
        label=SKU[row["product_key"]]
        if kind=="paid":
            if not row["paid_at"]:return None
            return ("💰 Оплата подтверждена банком\n"+label+" — "+money(row["amount_kopecks"])
                +"\nЗаказ: "+key[:8])
        statuses={"initiating":"оформляется","pending":"ожидает оплаты","paid":"оплачен","init_failed":"ошибка создания в банке"}
        return ("🛒 Создан заказ\nПродукт: "+label+"\nСумма: "+money(row["amount_kopecks"])
                +"\nСтатус: "+statuses.get(row["status"],"проверяется")+"\nЗаказ: "+key[:8])
    return None

def stats(db,tz,today_only=False,instant=None):
    instant=instant or datetime.now(timezone.utc)
    local=instant.astimezone(tz)
    start=datetime.combine(local.date(),day_time.min,tzinfo=tz).astimezone(timezone.utc)
    end=datetime.combine(local.date()+timedelta(days=1),day_time.min,tzinfo=tz).astimezone(timezone.utc)
    bounds=(start,end) if today_only else ()
    def scope(col):
        return f" AND NULLIF({col},'')::timestamptz>=? AND NULLIF({col},'')::timestamptz<?" if today_only else ""
    with db() as c:
        c.execute("SET LOCAL TIME ZONE 'UTC'")
        users=c.execute("SELECT COUNT(*) AS n FROM users WHERE 1=1"+scope("created_at"),bounds).fetchone()["n"]
        profiles=c.execute("SELECT COUNT(*) AS n FROM profiles WHERE 1=1"+scope("completed_at"),bounds).fetchone()["n"]
        base=" FROM billing_web_orders WHERE product_key IN ('contact','premium') AND currency_code='643'"
        orders=c.execute("SELECT COUNT(*) AS n"+base+scope("created_at"),bounds).fetchone()["n"]
        pending=c.execute("SELECT COUNT(*) AS n"+base+" AND status='pending'"+scope("created_at"),bounds).fetchone()["n"]
        paid=c.execute("SELECT COUNT(*) AS n,COALESCE(SUM(amount_kopecks),0) AS amount"+base+
            " AND status='paid' AND paid_at IS NOT NULL AND paid_at<>''"+scope("paid_at"),bounds).fetchone()
        failures=c.execute("SELECT COUNT(*) AS n"+base+" AND status='init_failed'"+scope("created_at"),bounds).fetchone()["n"]
    return {"users":int(users),"profiles":int(profiles),"orders":int(orders),"pending":int(pending),
            "paid":int(paid["n"]),"revenue":int(paid["amount"]),"failed":int(failures)}

def report(s,today_only=False,section="summary"):
    heading="📅 Сегодня" if today_only else "📈 За всё время"
    users=f"👥 Участники: {s['users']}\n💞 Заполненные анкеты: {s['profiles']}"
    orders=f"🛒 Создано заказов: {s['orders']}\n⏳ Ожидают оплаты: {s['pending']}\n⚠️ Ошибки создания: {s['failed']}"
    paid=f"✅ Оплачено заказов: {s['paid']}"
    revenue=f"💳 Подтверждённый оборот: {money(s['revenue'])}\nДо комиссий и возвратов. Не остаток на счёте банка."
    blocks={"users":[users],"orders":[orders],"paid":[paid,revenue],"revenue":[revenue],"summary":[users,orders,paid,revenue]}
    return heading+"\n\n"+"\n\n".join(blocks.get(section,blocks["summary"]))

class Telegram:
    def __init__(self,token):
        if not re.fullmatch(r"\d{5,20}:[A-Za-z0-9_-]{20,100}",token):raise ValueError("INVALID_OWNER_TOKEN")
        self._base="https://api.telegram.org/bot"+token+"/"
        self.session=requests.Session()
    def call(self,method,body=None,timeout=8):
        response=self.session.post(self._base+method,json=body or {},timeout=(4,timeout),allow_redirects=False)
        data=response.json()
        if not response.ok or not isinstance(data,dict) or data.get("ok") is not True:
            raise RuntimeError("OWNER_TELEGRAM_API_ERROR")
        return data.get("result")
    def send(self,chat,text,menu=False):
        body={"chat_id":chat,"text":text}
        if menu:body["reply_markup"]=KEYBOARD
        return self.call("sendMessage",body)

def serve(db,token,owner,main_token,tz):
    if not token or token==main_token or (main_token and token.split(":")[0]==main_token.split(":")[0]):
        print("SOVPALI_OWNER_BOT_CONFIG_REJECTED",flush=True);return
    api=Telegram(token)
    offset=0;initialized=False;today=False;section="summary"
    selections={"📊 Сводка":"summary","👥 Участники":"users","🛒 Заказы":"orders","💰 Оплаты":"paid","💳 Оборот":"revenue"}
    while True:
        try:
            if not initialized:
                me=api.call("getMe")
                if not me.get("is_bot") or str(me.get("username","")).lower()=="sovpalibot_bot":
                    print("SOVPALI_OWNER_BOT_IDENTITY_REJECTED",flush=True);return
                if api.call("getWebhookInfo").get("url"):
                    print("SOVPALI_OWNER_BOT_WEBHOOK_PRESENT",flush=True);return
                if owner:install(db)
                api.call("setMyCommands",{"commands":[{"command":"start","description":"Меню администратора"},{"command":"stats","description":"Сводка проекта"},{"command":"today","description":"Сегодня"},{"command":"total","description":"За всё время"}]})
                initialized=True
                print("SOVPALI_OWNER_BOT_READY" if owner else "SOVPALI_OWNER_BOT_SETUP_ONLY",flush=True)
            updates=api.call("getUpdates",{"offset":offset,"timeout":2,"limit":20,"allowed_updates":["message"]},timeout=6) or []
            for update in updates:
                offset=max(offset,int(update["update_id"])+1)
                message=owner_message(update,owner)
                if message is None:continue
                txt=str(message.get("text") or "").strip()
                if not owner:
                    if txt=="/start":
                        api.send(message["chat"]["id"],"Для подключения администратора нужен твой Telegram ID: "+str(message["chat"]["id"])+". Данные проекта пока недоступны.")
                    continue
                if txt in ("/start","/stats","📊 Сводка"):section="summary"
                elif txt in ("/today","📅 Сегодня"):today=True;section="summary"
                elif txt in ("/total","📈 За всё время"):today=False;section="summary"
                elif txt in selections:section=selections[txt]
                elif txt!="🔄 Обновить":continue
                api.send(owner,report(stats(db,tz,today),today,section),menu=True)
            if owner:
                for _ in range(10):
                    row=claim(db)
                    if not row:break
                    try:
                        msg=text_for(db,row,tz)
                        if msg:api.send(owner,msg)
                        delivered(db,row["seq"])
                    except Exception:
                        defer(db,row)
                        print("SOVPALI_OWNER_DELIVERY_RETRY",flush=True)
                        break
            time.sleep(.25)
        except Exception as exc:
            print("SOVPALI_OWNER_WORKER_RETRY",type(exc).__name__,flush=True)
            time.sleep(5)

def start_if_configured(db,main_token):
    token=os.getenv("SOVPALI_ADMIN_BOT_TOKEN","").strip()
    if not token:return False
    raw=os.getenv("SOVPALI_ADMIN_CHAT_ID","").strip()
    if raw and (not raw.isdigit() or not 0<int(raw)<2**63):
        print("SOVPALI_OWNER_CHAT_ID_INVALID",flush=True);return False
    try:tz=ZoneInfo(os.getenv("SOVPALI_ADMIN_TZ","Asia/Vladivostok"))
    except Exception:
        print("SOVPALI_OWNER_TIMEZONE_INVALID",flush=True);return False
    def worker():
        try:serve(db,token,int(raw or 0),main_token,tz)
        except Exception as exc:print("SOVPALI_OWNER_WORKER_STOPPED",type(exc).__name__,flush=True)
    threading.Thread(target=worker,daemon=True,name="sovpali-owner-bot").start()
    return True
