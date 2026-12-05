import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from brief import profile, token_cost
from demo import fixture, replay
from emulator import Emulator
from workshop import Workshop


class WorkshopChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.gateway = Emulator(self.root/"provider.sqlite")
        self.app = Workshop(self.root/"orders.sqlite",profile("izgib"),self.gateway)
        self.oid = self.app.begin("buyer","drop")

    def quote(self):
        self.app.message(self.oid,"buyer","Учебный запрос",fixture(
            {"size":"маленькая","inscription":"АК","deadline":"к субботе"}))
        self.app.quote(self.oid,1,"К субботе",80000,35000)

    def pay(self):
        self.quote()
        self.app.accept(self.oid,"buyer",2)
        payment = self.app.pay(self.oid,"buyer")
        self.gateway.settle("izgib",payment["id"])
        self.app.pay(self.oid,"buyer")

    def operations(self, kind):
        with sqlite3.connect(self.gateway.path) as db:
            return db.execute("SELECT COUNT(*) FROM operations WHERE kind=?",(kind,)).fetchone()[0]

    def test_two_profiles(self):
        for name in ("izgib","ceramics"):
            with self.subTest(name=name):
                self.assertEqual(replay(self.root,profile(name))["refund"]["status"],"succeeded")

    def test_customer_text_cannot_authorize_money(self):
        with self.assertRaises(ValueError):
            self.app.message(self.oid,"buyer","Просьба о возврате",fixture({"approved":True,"amount":9999}))
        self.assertEqual(self.operations("refund")+self.operations("payment"),0)
        with self.app.tx() as db:
            self.assertEqual(db.execute("SELECT success FROM calls").fetchone()[0],0)

    def test_requote_invalidates_approval(self):
        self.quote()
        self.app.message(self.oid,"buyer","Изменить размер",fixture({"size":"больше"}))
        with self.assertRaises(ValueError):
            self.app.accept(self.oid,"buyer",2)
        with self.assertRaises(ValueError):
            self.app.pay(self.oid,"buyer")
        self.assertEqual(self.operations("payment"),0)

    def test_owner_and_tenant_boundaries(self):
        self.pay()
        other = Workshop(self.app.path,profile("ceramics"),self.gateway)
        for app,customer in ((self.app,"other"),(other,"buyer")):
            with self.assertRaises(ValueError):
                app.request_refund(self.oid,customer,"r",1000,"Заявка")
        self.assertEqual(self.operations("refund"),0)

    def test_payment_timeout_is_not_replayed(self):
        self.quote()
        self.app.accept(self.oid,"buyer",2)
        with patch.object(self.gateway,"create_payment",side_effect=TimeoutError) as create:
            with self.assertRaises(TimeoutError): self.app.pay(self.oid,"buyer")
            with self.assertRaises(ValueError): self.app.pay(self.oid,"buyer")
            self.assertEqual(create.call_count,1)

    def test_mismatch_and_pending_do_not_unlock_refund(self):
        self.quote()
        self.app.accept(self.oid,"buyer",2)
        payment = self.app.pay(self.oid,"buyer")
        with patch.object(self.gateway,"get_payment",return_value={
                **payment,"status":"succeeded","amount":{"value":"350.00","currency":"USD"}}):
            with self.assertRaises(ValueError): self.app.pay(self.oid,"buyer")
        with self.assertRaises(ValueError):
            self.app.request_refund(self.oid,"buyer","r",1,"Запрос")

    def test_competing_requests_and_approval_amount(self):
        self.pay()
        def reserve(rid):
            try: return self.app.request_refund(self.oid,"buyer",rid,25000,"Часть")
            except ValueError: return None
        with ThreadPoolExecutor(2) as pool:
            accepted = [v for v in pool.map(reserve,("a","b")) if v]
        self.assertEqual(len(accepted),1)
        with self.assertRaises(ValueError):
            self.app.review_refund(accepted[0],35000)
        self.assertEqual(self.operations("refund"),0)
        self.assertEqual(self.app.review_refund(accepted[0]),"rejected")
        self.app.request_refund(self.oid,"buyer","full",35000,"Весь аванс")
        self.assertEqual(self.app.review_refund("full",35000),"succeeded")
        self.assertEqual(self.app.review_refund("full",35000),"succeeded")
        self.assertEqual(self.operations("refund"),1)

    def test_refund_timeout_keeps_reservation(self):
        self.pay()
        self.app.request_refund(self.oid,"buyer","r",35000,"Весь аванс")
        with patch.object(self.gateway,"create_refund",side_effect=TimeoutError) as create:
            with self.assertRaises(TimeoutError): self.app.review_refund("r",35000)
            with self.assertRaises(ValueError): self.app.review_refund("r",35000)
            self.assertEqual(create.call_count,1)
        with self.assertRaises(ValueError):
            self.app.request_refund(self.oid,"buyer","other",1,"Новая заявка")

    def test_observed_usage_and_unknown_cost(self):
        def measured(messages):
            response = fixture({"size":"мини"})(messages)
            response["usage"]={"prompt_cache_hit_tokens":0,"prompt_cache_miss_tokens":6000,"completion_tokens":1000}
            return response
        self.app.message(self.oid,"buyer","Мини",measured)
        with self.app.tx() as db:
            usage = json.loads(db.execute("SELECT usage FROM calls").fetchone()[0])
        self.assertEqual(token_cost(usage,False),Decimal(".0015"))
        self.assertEqual(token_cost(usage,True),Decimal(".003"))
        self.assertIsNone(token_cost({},False))

    def test_cost_report_keeps_fixture_and_failed_calls_unknown(self):
        from cost_report import summarize
        with self.app.tx() as db:
            db.executemany("INSERT INTO calls(tenant,oid,model,usage,success) VALUES(?,?,?,?,?)",[
                ("izgib",self.oid,"deepseek-flash",json.dumps({"prompt_cache_hit_tokens":0,
                 "prompt_cache_miss_tokens":6000,"completion_tokens":1000}),1),
                ("izgib",self.oid,None,"null",0),("ceramics","other",None,"null",0)])
        report=summarize(self.app.path,"izgib")
        self.assertEqual(list(report),[self.oid])
        self.assertEqual(report[self.oid],{"calls":2,"failed":1,"unpriced":1,
                         "known_usd_offpeak":Decimal(".0015"),"known_usd_peak":Decimal(".003")})
