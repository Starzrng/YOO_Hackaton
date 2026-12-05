"""Summarize provider usage per order, bounding cost by both Flash rate bands."""
import argparse
import json
import sqlite3
from decimal import Decimal
from pathlib import Path

from brief import token_cost


def summarize(path, tenant):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    totals = {}
    with sqlite3.connect(uri,uri=True) as db:
        for oid,model,usage,success in db.execute(
                "SELECT oid,model,usage,success FROM calls WHERE tenant=? ORDER BY oid,at",(tenant,)):
            row = totals.setdefault(oid,{"calls":0,"failed":0,"unpriced":0,
                                         "known_usd_offpeak":Decimal(0),"known_usd_peak":Decimal(0)})
            row["calls"] += 1
            row["failed"] += not success
            counters=json.loads(usage)
            if model and "flash" in model.lower() and token_cost(counters,False) is not None:
                row["known_usd_offpeak"] += token_cost(counters,False)
                row["known_usd_peak"] += token_cost(counters,True)
            else:
                row["unpriced"] += 1
    return totals


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",default=".local/orders.sqlite")
    parser.add_argument("--profile",default="izgib")
    args=parser.parse_args()
    print(json.dumps(summarize(args.db,args.profile),default=str,indent=2))
