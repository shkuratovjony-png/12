"""Production URL regression: no stale domain and no order charge on mismatch."""
import os
from unittest.mock import patch
import ozon_web_checkout as ozon
from flask import Flask, session
AMVERA="https://digital-skill.ru"
OLD="https://one2-1o22.onrender.com"
PREVIOUS="https://sovpali-test-shkuratovjony.msk1.amvera.tech"
env={"SOVPALI_TELEGRAM_TRANSPORT":"polling","PUBLIC_URL":AMVERA,"WEBHOOK_BASE_URL":AMVERA,"OZON_PAY_MODE":"live","OZON_PAY_ACCESS_KEY":"test","OZON_PAY_SECRET_KEY":"test","OZON_PAY_NOTIFICATION_SECRET_KEY":"test","SOVPALI_FISCAL_RECEIPTS_ENABLED":"1"}
with patch.dict(os.environ,env,clear=True):
    assert ozon._public_payment_origin()==AMVERA
    assert ozon._sales_ready()
    for sku,amount in (("contact",10000),("premium",120000)):
        with patch.object(ozon,"_post",return_value={"order":{"payLink":"https://checkout.ozon.ru/pay/test","id":"bank-test"}}) as bank:
            ozon._create_fiscal("a"*32,sku,amount,AMVERA,"receipt@example.ru")
            body=bank.call_args.args[1]
            for key in ("successUrl","failUrl","notificationUrl"):
                assert body[key].startswith(AMVERA+"/"),key
        with patch.object(ozon,"_post") as bank:
            try:ozon._create_fiscal("a"*32,sku,amount,OLD,"receipt@example.ru")
            except ValueError:pass
            else:raise AssertionError("legacy origin accepted")
            bank.assert_not_called()
    app=Flask(__name__);app.secret_key="test-only"
    for host,wanted in ((AMVERA,True),(PREVIOUS,False),(OLD,False),("https://example.org",False)):
        with app.test_request_context("/",method="POST",data={"csrf":"x"},headers={"Origin":host}):
            session["billing_csrf"]="x"
            assert ozon._csrf_ok()==wanted
    with patch.dict(os.environ,{"WEBHOOK_BASE_URL":OLD}):
        assert not ozon._public_payment_origin()
        assert not ozon._sales_ready()
    with patch.dict(os.environ,{"WEBHOOK_BASE_URL":PREVIOUS,"PUBLIC_URL":PREVIOUS}):
        assert not ozon._public_payment_origin()
        assert not ozon._sales_ready()
print("AMVERA_STRICT_ORIGIN_TEST_OK",flush=True)
