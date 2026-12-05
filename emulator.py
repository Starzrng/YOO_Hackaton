"""Local YooKassa-shaped fixture. No HTTP, bank or provider credentials."""
import sqlite3

from workshop import ident, money, positive


class Emulator:
    def __init__(self, path):
        self.path = str(path)
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS operations (
                tenant TEXT, id TEXT, kind TEXT, parent TEXT, amount INTEGER,
                state TEXT, PRIMARY KEY(tenant,id))""")

    def create_payment(self, tenant, order, amount):
        pid = ident()
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO operations VALUES(?,?,'payment',?,?,'pending')",
                       (tenant,pid,order,positive(amount)))
        return {"id":pid}

    def settle(self, tenant, pid):
        with sqlite3.connect(self.path) as db:
            updated = db.execute("""UPDATE operations SET state='succeeded'
                WHERE tenant=? AND id=? AND kind='payment'""",(tenant,pid)).rowcount
            if not updated:
                raise ValueError("payment unavailable")

    def _read(self, tenant, rid, kind):
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT parent,amount,state FROM operations WHERE tenant=? AND id=? AND kind=?",
                             (tenant,rid,kind)).fetchone()
        if row is None:
            raise ValueError("operation unavailable")
        response = {"id":rid,"amount":money(row[1]),"status":row[2]}
        if kind=="refund":
            response["payment_id"] = row[0]
        return response

    def get_payment(self, tenant, pid):
        return self._read(tenant,pid,"payment")

    def create_refund(self, tenant, pid, amount):
        positive(amount)
        rid = ident()
        with sqlite3.connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            paid = db.execute("""SELECT amount FROM operations WHERE tenant=? AND id=?
                AND kind='payment' AND state='succeeded'""",(tenant,pid)).fetchone()
            used = db.execute("""SELECT COALESCE(SUM(amount),0) FROM operations WHERE tenant=?
                AND kind='refund' AND parent=? AND state!='canceled'""",(tenant,pid)).fetchone()[0]
            if not paid or amount>paid[0]-used:
                raise ValueError("refund exceeds payment")
            db.execute("INSERT INTO operations VALUES(?,?,'refund',?,?,'succeeded')",(tenant,rid,pid,amount))
        return {"id":rid}

    def get_refund(self, tenant, rid):
        return self._read(tenant,rid,"refund")
