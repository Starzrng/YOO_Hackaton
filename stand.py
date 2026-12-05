"""Loopback-only contest UI. Payment and refund operations use the emulator."""
import argparse
import hmac
import json
import os
import secrets
from decimal import Decimal
from functools import partial
from html import escape
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from brief import complete, profile
from demo import fixture
from emulator import Emulator
from workshop import Workshop, ident


def html(value):
    return escape(str(value), quote=True)


def amount(value):
    value = Decimal(value)
    if not value.is_finite() or not 0 < value <= 100000000 or value != value.quantize(Decimal(".01")):
        raise ValueError("invalid amount")
    return int(value * 100)


def form(action, body, button, **hidden):
    fields = "".join(f'<input type="hidden" name="{html(k)}" value="{html(v)}">' for k,v in hidden.items())
    return f'<form method="post" action="/{action}">{fields}{body}<button>{html(button)}</button></form>'


def input_field(name, title, kind="text"):
    return f'<label>{html(title)} <input required type="{kind}" name="{name}"></label>'


def create_server(app, owner_key, port, use_model=False):
    if not owner_key:
        raise ValueError("WORKSHOP_MASTER_KEY is required for the owner desk")
    owner_cookie = secrets.token_urlsafe(32)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def page(self, code, body, cookie=None):
            content = ("<!doctype html><html lang=ru><meta charset=utf-8>"
                       "<meta name=viewport content='width=device-width, initial-scale=1'><title>Мастерская • конкурсный стенд</title>"
                       "<style>body{max-width:45em;margin:2em auto;padding:0 1em;font:17px/1.5 system-ui;color:#292126}"
                       "form{padding:.55em 0;display:grid;gap:.45em}input,select,button{font:inherit;padding:.25em .6em}"
                       "button{width:fit-content}article{border-top:1px solid #bbb;padding:1em 0}</style>"
                       "<p><a href='/'>Покупатель</a> · <a href='/master'>Мастер</a></p>" + body + "</html>").encode()
            self.send_response(code)
            self.send_header("Content-Type","text/html; charset=utf-8")
            self.send_header("Content-Length",str(len(content)))
            self.send_header("Cache-Control","no-store")
            if cookie: self.send_header("Set-Cookie",cookie+"; Path=/; HttpOnly; SameSite=Strict")
            self.end_headers()
            self.wfile.write(content)

        def session(self):
            c = SimpleCookie(self.headers.get("Cookie",""))
            self.buyer = c["buyer"].value if "buyer" in c else ""
            self.owner = bool("owner" in c and hmac.compare_digest(c["owner"].value,owner_cookie))
            return self.headers.get("Host")==f"127.0.0.1:{self.server.server_port}"

        def do_GET(self):
            if not self.session(): return self.page(403,"Неверный адрес.")
            if self.path not in ("/","/master"): return self.page(404,"Страница отсутствует.")
            master = self.path=="/master"
            if master and not self.owner:
                return self.page(200,form("login",input_field("key","Ключ мастера","password"),"Войти"))
            fresh = not self.buyer
            if fresh: self.buyer = secrets.token_urlsafe(32)
            mode = "DeepSeek" if use_model else "учебные ответы модели"
            parts = [f'<h1>{"Стол мастера" if master else "Мои заказы"}</h1><p>{html(app.tenant)} · {mode} · эмулятор оплаты</p>']
            if not master:
                options = "".join(f'<option value="{html(k)}">{html(v)}</option>' for k,v in app.profile["products"].items())
                parts.append(form("begin",f"<select name=product>{options}</select>","Открыть заявку"))
            with app.tx() as db:
                rows = db.execute("SELECT * FROM orders WHERE tenant=?" + ("" if master else " AND customer=?"),
                                  (app.tenant,) if master else (app.tenant,self.buyer)).fetchall()
                for r in rows:
                    oid = r["id"]
                    parts.append(f'<article><b>{html(app.profile["products"][r["product"]])}</b> · {html(r["state"])}'
                                 f'<br>Заказ <code>{html(oid)}</code><p>{html(json.loads(r["fields"]))}</p>')
                    if r["terms"]:
                        parts.append(f'<p>{html(r["terms"])} · Цена {r["total"]/100:.2f} ₽ · Аванс {r["advance"]/100:.2f} ₽</p>')
                    if master and r["state"] in ("brief","quoted"):
                        fields = input_field("terms","Условия и срок")+input_field("total","Цена, ₽")+input_field("advance","Аванс, ₽")
                        parts.append(form("quote",fields,"Утвердить смету",oid=oid,rev=r["rev"]))
                    if not master:
                        if r["state"] in ("draft","brief","quoted"):
                            parts.append(form("message",input_field("text","Пожелания"),"Передать пожелания",oid=oid))
                        if r["state"]=="quoted": parts.append(form("accept","","Принять смету",oid=oid,rev=r["rev"]))
                        if r["state"]=="accepted": parts.append(form("pay","","Создать учебный платёж",oid=oid))
                        if r["state"]=="pending": parts.append(form("settle","","Оплатить в эмуляторе",oid=oid))
                        if r["state"]=="paid":
                            fields = input_field("amount","Сумма возврата, ₽")+input_field("reason","Причина")
                            parts.append("<h3>Заявка на возврат</h3>"+form("refund",fields,"Запросить возврат",oid=oid,rid=ident()))
                    for f in db.execute("SELECT * FROM refunds WHERE tenant=? AND oid=?",(app.tenant,oid)):
                        parts.append(f'<p>Возврат {f["amount"]/100:.2f} ₽ · {html(f["state"])} · {html(f["reason"])}</p>')
                        if master and f["state"]=="requested":
                            parts.extend((form("approve","","Подтвердить возврат",rid=f["id"],kopecks=f["amount"]),
                                          form("reject","","Отклонить",rid=f["id"])))
                    parts.append("</article>")
            self.page(200,"".join(parts),"buyer="+self.buyer if fresh else None)

        def do_POST(self):
            if not self.session() or self.headers.get("Origin")!="http://"+self.headers["Host"]:
                return self.page(403,"Источник запроса не подтверждён.")
            try:
                length = int(self.headers.get("Content-Length","0"))
                if not 0<length<=16000 or self.headers.get_content_type()!="application/x-www-form-urlencoded":
                    raise ValueError("invalid form")
                data = {k:v[0] for k,v in parse_qs(self.rfile.read(length).decode(),max_num_fields=12).items()}
                action = self.path[1:]
                if action=="login":
                    if not hmac.compare_digest(data["key"].encode(),owner_key.encode()): return self.page(403,"Вход отклонён.")
                    return self.page(200,"<a href='/master'>Открыть стол мастера</a>","owner="+owner_cookie)
                master = action in ("quote","approve","reject")
                if master and not self.owner: return self.page(403,"Требуется подтверждённый мастер.")
                if not master and not self.buyer: return self.page(403,"Откройте витрину.")
                oid = data.get("oid","")
                if action=="begin": app.begin(self.buyer,data["product"])
                elif action=="message":
                    if use_model: provider=complete
                    else:
                        # Scripted demonstration. Each reply fills one missing field.
                        with app.tx() as db: prior=json.loads(app.order(db,oid,self.buyer)["fields"])
                        field=next((k for k in app.profile["required"] if k not in prior),app.profile["required"][0])
                        provider=fixture({field:data["text"]})
                    answer=app.message(oid,self.buyer,data["text"],provider)
                    if answer["question"]:
                        return self.page(200,"<p>"+html(answer["question"])+"</p>"+form("message",input_field("text","Ответ"),"Ответить",oid=oid))
                elif action=="quote": app.quote(oid,int(data["rev"]),data["terms"],amount(data["total"]),amount(data["advance"]))
                elif action=="accept": app.accept(oid,self.buyer,int(data["rev"]))
                elif action=="pay": app.pay(oid,self.buyer)
                elif action=="settle":
                    with app.tx() as db: row=app.order(db,oid,self.buyer)
                    if row["state"]!="pending": raise ValueError("payment not pending")
                    app.gateway.settle(app.tenant,row["payment"])
                    app.pay(oid,self.buyer)
                elif action=="refund": app.request_refund(oid,self.buyer,data["rid"],amount(data["amount"]),data["reason"])
                elif action=="approve": app.review_refund(data["rid"],int(data["kopecks"]))
                elif action=="reject": app.review_refund(data["rid"])
                else: return self.page(404,"Действие отсутствует.")
            except (ValueError, KeyError, ArithmeticError):
                return self.page(409,"Проверьте поля и актуальное состояние заказа.")
            except OSError:
                return self.page(503,"Сервис временно недоступен.")
            self.send_response(303)
            self.send_header("Location","/master" if master else "/")
            self.end_headers()
    return ThreadingHTTPServer(("127.0.0.1",port),Handler)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",type=int,default=18766)
    parser.add_argument("--profile",default="izgib")
    parser.add_argument("--deepseek",action="store_true")
    args=parser.parse_args()
    state=Path(".local")
    state.mkdir(mode=0o700,exist_ok=True)
    shop=Workshop(state/"orders.sqlite",profile(args.profile),Emulator(state/"provider.sqlite"))
    with create_server(shop,os.environ.get("WORKSHOP_MASTER_KEY"),args.port,args.deepseek) as srv:
        print(f"http://127.0.0.1:{srv.server_port}/",flush=True)
        srv.serve_forever()
