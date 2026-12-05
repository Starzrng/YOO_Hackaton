"""Transport for the organizers' test server. CLI only discovers its tools."""
import json
import os
import urllib.request
import uuid

from workshop import money, positive


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class ContestGateway:
    endpoint = "https://mcp.yookassa.ru/hackathon"

    def __init__(self, tenant, token, receipt_for=None, opener=None):
        if not tenant or not token:
            raise ValueError("contest tenant and token required")
        self.tenant, self.token, self.receipt_for = tenant, token, receipt_for
        self.open = opener or urllib.request.build_opener(NoRedirect()).open

    def rpc(self, method, params):
        request_id = str(uuid.uuid4())
        body = {"jsonrpc":"2.0","id":request_id,"method":method,"params":params}
        req = urllib.request.Request(self.endpoint,json.dumps(body).encode(),headers={
            "Content-Type":"application/json","Accept":"application/json, text/event-stream",
            "Authorization":"Bearer "+self.token})
        with self.open(req,timeout=15) as response:
            raw=response.read().decode()
            if "text/event-stream" in response.headers.get("Content-Type",""):
                messages=[]
                for event in raw.replace("\r\n","\n").split("\n\n"):
                    data="\n".join(line[5:].lstrip(" ") for line in event.splitlines() if line.startswith("data:"))
                    if data: messages.append(json.loads(data))
            else:
                messages=[json.loads(raw)]
        msg=next((m for m in messages if isinstance(m,dict) and m.get("id")==request_id),{})
        if msg.get("jsonrpc")!="2.0" or "error" in msg or not isinstance(msg.get("result"),dict):
            raise ValueError("invalid or unsuccessful MCP response")
        return msg["result"]

    def list_tools(self):
        return [t["name"] for t in self.rpc("tools/list",{})["tools"]]

    def _call(self,tenant,name,params):
        if tenant!=self.tenant:
            raise ValueError("wrong workshop token binding")
        result=self.rpc("tools/call",{"name":name,"arguments":params})
        if result.get("isError"):
            raise ValueError("MCP tool reported an error")
        if "structuredContent" in result:
            return result["structuredContent"]
        texts=[c["text"] for c in result.get("content",[]) if c.get("type")=="text"]
        return json.loads("\n".join(texts)) if texts else result

    def _create(self, tenant, tool, reference, amount, args):
        if tenant!=self.tenant or self.receipt_for is None:
            raise ValueError("configure a trusted receipt builder before creating an operation")
        args["amount"]=money(positive(amount))
        args["receipt"]=self.receipt_for(tool,reference,amount)
        if not isinstance(args["receipt"],dict) or not args["receipt"].get("items"):
            raise ValueError("missing receipt items")
        return self._call(tenant,tool,args)

    def create_payment(self, tenant, oid, amount):
        return self._create(tenant,"create_payment",oid,amount,{"description":"Аванс за заказ "+oid})

    def get_payment(self, tenant, pid):
        return self._call(tenant,"get_payment",{"id":pid})

    def create_refund(self, tenant, pid, amount):
        return self._create(tenant,"create_refund",pid,amount,{"payment_id":pid})

    def get_refund(self, tenant, rid):
        return self._call(tenant,"get_refund",{"id":rid})

    def get_receipts(self, tenant, *, payment_id=None, refund_id=None):
        if bool(payment_id)==bool(refund_id):
            raise ValueError("provide one operation ID")
        params={"payment_id":payment_id} if payment_id else {"refund_id":refund_id}
        return self._call(tenant,"get_receipts",params)


if __name__=="__main__":
    gateway=ContestGateway("izgib",os.environ.get("YOOKASSA_MCP_TOKEN_HACKATON"))
    print(json.dumps(sorted(gateway.list_tools()),ensure_ascii=False))
