"""Read-only, bounded Ozon order diagnostics after the production move."""
import os,re
from datetime import datetime,timezone
from urllib.parse import urlsplit
from collections import Counter

def audit_pending(db):
    from ozon_web_checkout import _post,_public_payment_origin
    counts=Counter()
    try:
        print("AMVERA_PAYMENT_ORIGIN_CANONICAL",bool(_public_payment_origin()),flush=True)
        with db() as c:
            rows=c.execute("""SELECT order_id,provider_payment_id,provider_order_ext_id,amount_kopecks,created_at
                    FROM billing_web_orders WHERE status='pending' AND method='fiscal'
                    ORDER BY created_at ASC LIMIT 12""").fetchall()
        cutoff=datetime(2026,11,30,4,23,tzinfo=timezone.utc)
        for order in rows:
            try:
                stamp=datetime.fromisoformat(str(order["created_at"]))
                if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
                age="before_cutover" if stamp<cutoff else "after_cutover"
                ext=str(order["provider_order_ext_id"] or "")
                provider=str(order["provider_payment_id"] or "")
                if not provider or ext!="sovpali-order-"+str(order["order_id"]):
                    counts[(age,"INVALID_BINDING","unknown","unknown")]+=1;continue
                q=_post("/v1/getOrderDetails",{"accessKey":os.getenv("OZON_PAY_ACCESS_KEY","").strip(),"extId":ext})
                item=q.get("item") or q.get("order") or {}
                if not isinstance(item,dict) or str(item.get("id",""))!=provider or (item.get("extId") and item["extId"]!=ext):
                    counts[(age,"IDENTITY_UNVERIFIED","unknown","unknown")]+=1;continue
                state=str(item.get("status","")).upper()
                if not re.fullmatch(r"[A-Z_]{1,60}",state):state="UNKNOWN"
                origins=set()
                for key in ("successUrl","failUrl","redirectUrl","notificationUrl"):
                    val=item.get(key)
                    if isinstance(val,str):
                        host=urlsplit(val).hostname or ""
                        if host.endswith(".onrender.com"):origins.add("legacy")
                        elif host=="digital-skill.ru":origins.add("digital-skill")
                        elif host=="sovpali-test-shkuratovjony.msk1.amvera.tech":origins.add("amvera")
                        else:origins.add("other")
                origin="+".join(sorted(origins)) or "not_returned"
                rem=item.get("remainingAmount")
                remaining="unknown"
                if isinstance(rem,dict):
                    try:remaining="full" if int(rem.get("value"))==int(order["amount_kopecks"]) and str(rem.get("currencyCode"))=="643" else "not_full"
                    except (ValueError,TypeError):pass
                counts[(age,state,origin,remaining)]+=1
            except Exception as e:
                counts[("query",type(e).__name__,"unknown","unknown")]+=1
        for fields,n in sorted(counts.items()):
            print("AMVERA_PAYMENT_AUDIT",*fields,n,flush=True)
        print("AMVERA_PAYMENT_AUDIT_DONE",len(rows),flush=True)
    except Exception as e:
        print("AMVERA_PAYMENT_AUDIT_ERROR",type(e).__name__,flush=True)
