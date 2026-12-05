"""Offline reproducible order, payment and customer-requested partial refund."""
import argparse
import json
import tempfile
from pathlib import Path

from brief import profile
from emulator import Emulator
from workshop import Workshop


def fixture(fields):
    def answer(messages):
        return {"choices":[{"message":{"content": json.dumps(fields,ensure_ascii=False)}}],
                "model":"offline-fixture","usage":{}}
    return answer


def replay(folder, shop):
    product = next(iter(shop["products"]))
    gateway = Emulator(folder / "provider.sqlite")
    service = Workshop(folder / "workshop.sqlite", shop, gateway)
    oid = service.begin("buyer",product)
    first = service.message(oid,"buyer","Поменьше, с инициалами",fixture({"inscription":"АК"}))
    details = {"size":"маленький","inscription":"АК","deadline":"к годовщине"}
    second = service.message(oid,"buyer","Маленький, к годовщине",
                             fixture({k:details[k] for k in shop["required"]}))
    assert first["question"] and second["question"] is None
    service.quote(oid,2,"Маленькое изделие с инициалами, срок согласован",100000,35000)
    service.accept(oid,"buyer",3)
    pending = service.pay(oid,"buyer")
    gateway.settle(shop["id"],pending["id"])
    paid = service.pay(oid,"buyer")
    assert paid["id"] == pending["id"] and paid["status"]=="succeeded"
    rid = service.request_refund(oid,"buyer","partial-refund",15000,"Отказ от части работ")
    state = service.review_refund(rid,15000)
    assert service.review_refund(rid,15000)==state=="succeeded"
    return {"tenant":shop["id"],"clarification":first["question"],"advance":paid["amount"],
            "refund": {"amount":"150.00 RUB","status":state},"gateway":"offline","model":"fixture",
            "model_cost":None}


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile",default="izgib")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as d:
        print(json.dumps(replay(Path(d),profile(args.profile)),ensure_ascii=False,indent=2))
