import http.client
import re
import secrets
import tempfile
import threading
import unittest
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlencode

from brief import profile
from emulator import Emulator
from stand import create_server
from workshop import Workshop


class BrowserFlow(unittest.TestCase):
    def test_customer_and_authorized_master(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            app = Workshop(folder/"orders.db", profile("izgib"), Emulator(folder/"provider.db"))
            key = secrets.token_urlsafe(24)
            server = create_server(app,key,0)
            thread = threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            port = server.server_port
            buyer, master, stranger = {}, {}, {}
            def visit(jar, path, data=None, expected=200, origin=None):
                connection = http.client.HTTPConnection("127.0.0.1",port,timeout=3)
                headers = {"Cookie":"; ".join(k+"="+v for k,v in jar.items())}
                if data is not None:
                    headers.update({"Origin":origin or f"http://127.0.0.1:{port}",
                                    "Content-Type":"application/x-www-form-urlencoded"})
                connection.request("GET" if data is None else "POST",path,
                                   None if data is None else urlencode(data),headers)
                response = connection.getresponse()
                body = response.read().decode()
                for k,v in SimpleCookie(response.getheader("Set-Cookie","")).items(): jar[k]=v.value
                connection.close()
                self.assertEqual(response.status,expected,body[:180])
                return body
            visit(buyer,"/")
            visit(buyer,"/begin",{"product":"drop"},303)
            oid=re.search(r'<code>([0-9a-f]+)</code>',visit(buyer,"/"))[1]
            for i,answer in enumerate(("мини","АБ","зимой")):
                visit(buyer,"/message",{"oid":oid,"text":answer},303 if i==2 else 200)
            visit(master,"/login",{"key":key})
            quote={"oid":oid,"rev":3,"terms":"Мини, зимой","total":"600","advance":"350"}
            visit(buyer,"/quote",quote,403)
            visit(master,"/quote",quote,303)
            visit(buyer,"/accept",{"oid":oid,"rev":4},303)
            visit(buyer,"/pay",{"oid":oid},303)
            visit(buyer,"/settle",{"oid":oid},303)
            page=visit(buyer,"/")
            rid=re.search(r'name="rid" value="([0-9a-f]+)"',page)[1]
            request={"oid":oid,"rid":rid,"amount":"120","reason":"Отмена части заказа"}
            visit(stranger,"/")
            visit(stranger,"/refund",request,409)
            visit(buyer,"/refund",request,403,origin="http://example.invalid")
            visit(buyer,"/refund",request,303)
            visit(buyer,"/refund",request,303)
            visit(buyer,"/approve",{"rid":rid,"kopecks":12000},403)
            visit(master,"/approve",{"rid":rid,"kopecks":12000},303)
            self.assertIn("120.00 ₽ · succeeded",visit(buyer,"/"))
