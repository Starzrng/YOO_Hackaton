import io
import json
import unittest

from contest_mcp import ContestGateway


class ContestContract(unittest.TestCase):
    def test_refund_payload_and_sse(self):
        calls=[]
        def opener(request,timeout):
            body=json.loads(request.data)
            calls.append(body["params"])
            response={"jsonrpc":"2.0","id":body["id"],"result":{
                "content":[{"type":"text","text":json.dumps({"id":"fixture-refund"})}]}}
            raw=io.BytesIO(("event: message\ndata: "+json.dumps(response)+"\n\n").encode())
            raw.headers={"Content-Type":"text/event-stream"}
            return raw
        receipt={"items":[{"description":"Учебная услуга","amount":{"value":"1.00","currency":"RUB"}}]}
        gateway=ContestGateway("demo","fixture",lambda *a:receipt,opener)
        self.assertEqual(gateway.create_refund("demo","fixture-payment",100)["id"],"fixture-refund")
        self.assertEqual(calls,[{"name":"create_refund","arguments":{"payment_id":"fixture-payment",
                         "amount":{"value":"1.00","currency":"RUB"},"receipt":receipt}}])
        with self.assertRaises(ValueError): gateway.get_payment("other","p")
        with self.assertRaises(ValueError): ContestGateway("demo","fixture",opener=opener).create_payment("demo","order",1)
        self.assertEqual(len(calls),1)
