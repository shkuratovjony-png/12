import json,os,time,uuid
from unittest.mock import patch
from flask import Flask
from cryptography.fernet import Fernet
import migration_source as m
key=Fernet.generate_key()
app=Flask(__name__)
m.mount_transfer(app)
body=json.dumps({"action":"probe","nonce":uuid.uuid4().hex,"ts":int(time.time())}).encode()
with patch.dict(os.environ,{"BACKUP_ENCRYPTION_KEY":key.decode(),"SOVPALI_MIGRATION_MODE":"prepare"}),patch.object(m,"EXPIRES",time.time()+60),patch.object(m,"export_snapshot",return_value=b"synthetic") as export:
    with app.test_client() as c:
        assert c.post(m.ROUTE,data=body).status_code==404
        assert export.call_count==0
        r=c.post(m.ROUTE,data=body,headers={"X-Sovpali-Migration-Proof":m.proof(key,body)})
        assert r.status_code==200 and r.data==b"synthetic"
        assert c.post(m.ROUTE,data=body,headers={"X-Sovpali-Migration-Proof":m.proof(key,body)}).status_code==404
        assert export.call_count==1
print("SOVPALI_MIGRATION_AUTH_TEST_OK")
