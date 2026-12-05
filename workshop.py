"""SQLite workshop orders and reservations. Monetary values are integer kopecks."""
import json
import sqlite3
import uuid
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

from brief import interpret


_INTERNAL = object()


def ident():
    return uuid.uuid4().hex


def positive(value):
    if type(value) is not int or value <= 0 or value > 100_000_000_00:
        raise ValueError("invalid amount in kopecks")
    return value


def money(value):
    return {"value": f"{Decimal(value) / 100:.2f}", "currency": "RUB"}


class Workshop:
    def __init__(self, path, profile, gateway):
        self.path, self.profile, self.gateway = Path(path), profile, gateway
        self.tenant = profile["id"]
        with self.tx() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS orders (
                  tenant TEXT, id TEXT, customer TEXT, product TEXT, fields TEXT, state TEXT,
                  rev INTEGER DEFAULT 0, terms TEXT, total INTEGER, advance INTEGER,
                  payment TEXT, PRIMARY KEY(tenant,id));
                CREATE TABLE IF NOT EXISTS refunds (
                  tenant TEXT, id TEXT, oid TEXT, amount INTEGER, reason TEXT, state TEXT, remote TEXT,
                  PRIMARY KEY(tenant,id));
                CREATE TABLE IF NOT EXISTS calls (
                  tenant TEXT, oid TEXT, model TEXT, usage TEXT, success INTEGER, at TEXT DEFAULT CURRENT_TIMESTAMP);
            """)

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def order(self, db, oid, customer=_INTERNAL):
        row = db.execute("SELECT * FROM orders WHERE tenant=? AND id=?", (self.tenant, oid)).fetchone()
        if row is None or (customer is not _INTERNAL and row["customer"] != customer):
            raise ValueError("order unavailable")
        return row

    def begin(self, customer, product):
        if not customer or product not in self.profile["products"]:
            raise ValueError("invalid customer or product")
        oid = ident()
        with self.tx() as db:
            db.execute("INSERT INTO orders(tenant,id,customer,product,fields,state) VALUES(?,?,?,?,?,?)",
                       (self.tenant, oid, customer, product, "{}", "draft"))
        return oid

    def message(self, oid, customer, text, provider):
        with self.tx() as db:
            row = self.order(db, oid, customer)
            if row["state"] not in ("draft", "quoted", "brief"):
                raise ValueError("brief closed")
        # Count provider responses even when their suggested action fails validation.
        usage, model, ok = None, None, False
        def observed(messages):
            nonlocal usage, model
            response = provider(messages)
            usage = {k: v for k, v in (response.get("usage") or {}).items()
                     if k in ("prompt_cache_hit_tokens","prompt_cache_miss_tokens","completion_tokens") and type(v) is int}
            model = response.get("model")
            return response
        try:
            answer = interpret(self.profile, row["product"], text, json.loads(row["fields"]), observed)
            with self.tx() as db:
                changed = db.execute("""UPDATE orders SET fields=?,state=?,rev=rev+1,terms=NULL,total=NULL,advance=NULL
                    WHERE tenant=? AND id=? AND rev=?""",
                    (json.dumps(answer["fields"],ensure_ascii=False), "draft" if answer["question"] else "brief",
                     self.tenant, oid, row["rev"])).rowcount
                if not changed:
                    raise ValueError("order changed")
            ok = True
            return answer
        finally:
            with self.tx() as db:
                db.execute("INSERT INTO calls(tenant,oid,model,usage,success) VALUES(?,?,?,?,?)",
                           (self.tenant, oid, model, json.dumps(usage), ok))

    def quote(self, oid, revision, terms, total, advance):
        if positive(advance) > positive(total) or not isinstance(terms,str) or not terms.strip():
            raise ValueError("invalid quote")
        with self.tx() as db:
            changed = db.execute("""UPDATE orders SET terms=?,total=?,advance=?,state='quoted',rev=rev+1
                WHERE tenant=? AND id=? AND rev=? AND state IN ('brief','quoted')""",
                (terms,total,advance,self.tenant,oid,revision)).rowcount
            if not changed:
                raise ValueError("quote unavailable")

    def accept(self, oid, customer, revision):
        with self.tx() as db:
            order = self.order(db, oid, customer)
            if order["state"] != "quoted" or order["rev"] != revision:
                raise ValueError("stale quote")
            db.execute("UPDATE orders SET state='accepted',rev=rev+1 WHERE tenant=? AND id=?", (self.tenant,oid))

    def pay(self, oid, customer):
        with self.tx() as db:
            row = self.order(db,oid,customer)
            if row["state"] == "accepted":
                db.execute("UPDATE orders SET state='creating' WHERE tenant=? AND id=?", (self.tenant,oid))
            elif not row["payment"]:
                raise ValueError("payment unavailable or awaiting reconciliation")
        pid = row["payment"]
        if not pid:
            # Reservation is durable before dispatch; unknown outcomes require reconciliation.
            pid = self.gateway.create_payment(self.tenant, oid, row["advance"])["id"]
            with self.tx() as db:
                db.execute("UPDATE orders SET payment=?,state='pending' WHERE tenant=? AND id=?", (pid,self.tenant,oid))
        remote = self.gateway.get_payment(self.tenant, pid)
        if remote["id"] != pid or remote["amount"] != money(row["advance"]):
            raise ValueError("payment mismatch")
        if remote["status"] == "succeeded":
            with self.tx() as db:
                db.execute("UPDATE orders SET state='paid' WHERE tenant=? AND id=?", (self.tenant,oid))
        return remote

    def request_refund(self, oid, customer, request_id, amount, reason):
        positive(amount)
        if not request_id or len(request_id)>80 or not isinstance(reason,str) or not 0<len(reason.strip())<=500:
            raise ValueError("invalid refund request")
        with self.tx() as db:
            row = self.order(db,oid,customer)
            old = db.execute("SELECT * FROM refunds WHERE tenant=? AND id=?", (self.tenant,request_id)).fetchone()
            if old:
                if (old["oid"],old["amount"],old["reason"])!=(oid,amount,reason):
                    raise ValueError("request conflict")
                return old["id"]
            reserved = db.execute("""SELECT COALESCE(SUM(amount),0) FROM refunds
                WHERE tenant=? AND oid=? AND state NOT IN ('rejected','canceled')""",(self.tenant,oid)).fetchone()[0]
            if row["state"]!="paid" or amount>row["advance"]-reserved:
                raise ValueError("insufficient refundable balance")
            db.execute("INSERT INTO refunds VALUES(?,?,?,?,?,'requested',NULL)",
                       (self.tenant,request_id,oid,amount,reason))
        return request_id

    def review_refund(self, rid, approved_amount=None):
        with self.tx() as db:
            row = db.execute("SELECT * FROM refunds WHERE tenant=? AND id=?", (self.tenant,rid)).fetchone()
            if row is None:
                raise ValueError("refund unavailable")
            order = self.order(db,row["oid"])
            if approved_amount is None:
                if row["state"]!="requested":
                    raise ValueError("decision already recorded")
                db.execute("UPDATE refunds SET state='rejected' WHERE tenant=? AND id=?",(self.tenant,rid))
                return "rejected"
            if positive(approved_amount)!=row["amount"]:
                raise ValueError("approval amount mismatch")
            if row["state"]=="requested":
                db.execute("UPDATE refunds SET state='sending' WHERE tenant=? AND id=?", (self.tenant,rid))
            elif not row["remote"]:
                raise ValueError("refund unavailable or awaiting reconciliation")
        remote_id = row["remote"]
        if not remote_id:
            remote_id = self.gateway.create_refund(self.tenant,order["payment"],row["amount"])["id"]
            with self.tx() as db:
                db.execute("UPDATE refunds SET remote=?,state='pending' WHERE tenant=? AND id=?", (remote_id,self.tenant,rid))
        remote = self.gateway.get_refund(self.tenant,remote_id)
        if (remote["id"],remote["payment_id"],remote["amount"])!=(remote_id,order["payment"],money(row["amount"])):
            raise ValueError("refund mismatch")
        if remote["status"] not in ("pending","succeeded","canceled"):
            raise ValueError("unknown refund status")
        with self.tx() as db:
            db.execute("UPDATE refunds SET state=? WHERE tenant=? AND id=? AND state='pending'",
                       (remote["status"],self.tenant,rid))
        return remote["status"]
