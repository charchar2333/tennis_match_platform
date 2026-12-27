import http.client
import os
import re
import secrets
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
from urllib.parse import urlencode
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.core.servers.basehttp import ThreadedWSGIServer, WSGIRequestHandler
from django.core.wsgi import get_wsgi_application


class Inputs(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.fields = {}
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and "name" in attrs and "value" in attrs:
            self.fields[attrs["name"]] = attrs["value"]


class Session:
    def __init__(self, port):
        self.port = port
        self.cookies = SimpleCookie()

    def request(self, method, path, data=None, expected=200):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Cookie": "; ".join(f"{key}={value.value}" for key, value in self.cookies.items())}
        if data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            connection.request(method, path, urlencode(data) if data is not None else None, headers)
            response = connection.getresponse()
            for name, value in response.getheaders():
                if name.lower() == "set-cookie":
                    self.cookies.load(value)
            body = response.read().decode()
        finally:
            connection.close()
        if expected is not None and response.status != expected:
            raise AssertionError((method, path, response.status, expected, body[:500]))
        return response.status, response.getheader("Location"), body

    def get(self, path):
        return self.request("GET", path)[2]

    def post(self, path, data=None, expected=302, token=True):
        fields = dict(data or {})
        if token:
            fields["csrfmiddlewaretoken"] = self.cookies["csrftoken"].value
        status, location, body = self.request("POST", path, fields, expected)
        print(f"POST {path} -> {status}")
        return status, location, body

    def sign_in(self, username, password):
        self.get("/accounts/login/")
        self.post("/accounts/login/", {"username": username, "password": password})
        assert username in self.get("/")


def main(scratch):
    source = Path(sys.argv[1]).resolve()
    port = int(sys.argv[2])
    scratch = Path(scratch)
    label = uuid4().hex[:10]
    env = {
        **os.environ,
        "DJANGO_DEBUG": "true",
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "DJANGO_SECRET_KEY": secrets.token_urlsafe(64),
        "DJANGO_DB_PATH": str(scratch / f"smoke-{label}.sqlite3"),
        "AI_ONLINE_ENABLED": "false",
        "PYTHONUTF8": "1",
    }
    password = "Demo1" + secrets.token_urlsafe(22)
    password_file = scratch / f"smoke-{label}.password"
    password_file.write_text(password, encoding="utf-8")
    try:
        for args in (
            ("migrate", "--noinput"),
            ("seed_demo", "--password-file", str(password_file)),
            ("migrate", "--check"),
            ("makemigrations", "--check", "--dry-run"),
        ):
            subprocess.run([sys.executable, "manage.py", *args], cwd=source, env=env, check=True)
    finally:
        password_file.unlink()
    os.environ.update(env)
    sys.path.insert(0, str(source))
    application = get_wsgi_application()
    with ThreadedWSGIServer(("127.0.0.1", port), WSGIRequestHandler) as server:
        server.daemon_threads = False
        server.set_app(application)
        serving = Thread(target=server.serve_forever)
        serving.start()
        try:
            exercise(port, password)
        finally:
            server.shutdown()
            serving.join()


def exercise(port, password):
    names = ["manager", "staff", "player_a", "player_b", "player_c", "ref_a", "ref_b"]
    sessions = {name: Session(port) for name in names}
    for name, session in sessions.items():
        session.sign_in(f"demo_{name}", password)
    staff, manager = sessions["staff"], sessions["manager"]
    a, b, c = (sessions[f"player_{suffix}"] for suffix in "abc")
    refs = {name: sessions[name] for name in ("ref_a", "ref_b")}
    now = datetime.now(ZoneInfo("Asia/Shanghai")).replace(microsecond=0, second=0)

    def stamp(value):
        return value.isoformat(timespec="seconds").split("+")[0]

    def form_field(page, action_path, field_name):
        pattern = rf'<form[^>]*action="{re.escape(action_path)}"[^>]*>(.*?)</form>'
        match = re.search(pattern, page, re.S)
        assert match, (action_path, field_name)
        return Inputs(match.group(1)).fields[field_name]

    # 1. 创建并发布网球单打赛事（含赛制说明）与关联赛事公告
    _, event, _ = staff.post("/matches/new/", {
        "name": "网球社秋季单打现场演示",
        "event_type": "singles",
        "format_note": "一盘 6 局抢七制",
        "signup_start": stamp(now - timedelta(hours=1)),
        "signup_end": stamp(now + timedelta(days=1)),
    })
    a.request("GET", event, expected=404)
    publish_revision = form_field(staff.get(event), event + "publish/", "revision")
    staff.post(event + "publish/", {"return_to": "event", "revision": publish_revision})

    _, notice_url, _ = staff.post("/notices/new/", {
        "title": "秋季单打签到须知",
        "tournament": 1,
        "body": "开赛前 10 分钟在东区球场签到。",
    })
    assert "秋季单打签到须知" in a.get(notice_url)
    assert "网球单打通用计分" in a.get("/guide/")

    # 2. 报名与防跨站保护
    a.post(event + "register/", expected=403, token=False)
    for player in (a, b, c):
        player.post(event + "register/", {"return_to": "event"})
        assert "网球社秋季单打现场演示" in player.get("/matches/registrations/mine/")
    assert all(f"demo_player_{suffix}" in staff.get(event + "registrations/") for suffix in "abc")

    # 3. 并发订场冲突检查（R03）：同球场同时段仅一方成功
    data = {
        "player_a": 3,
        "player_b": 4,
        "referee": "",
        "court": "演示一号场",
        "scheduled_at": stamp(now + timedelta(days=2)),
        "interval_minutes": 60,
    }
    create_gate = Barrier(2)

    def arrange(operator):
        create_gate.wait(timeout=10)
        return operator.post(event + "fixtures/new/", data, expected=None)[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(arrange, (staff, manager))) == [302, 400]

    # 同一对选手在 60 分钟间隔内排第二场被拒绝，间隔 2 小时后成功
    staff.post(event + "fixtures/new/", {**data, "court": "演示二号场"}, expected=400)
    staff.post(event + "fixtures/new/", {
        **data,
        "court": "演示二号场",
        "scheduled_at": stamp(now + timedelta(days=2, hours=2)),
    })
    # 另建一场已开赛完赛的演示场次（第 3 场），用于验证赛果登记与积分榜
    staff.post(event + "fixtures/new/", {
        **data,
        "court": "演示三号场",
        "scheduled_at": stamp(now - timedelta(hours=2)),
    })
    assert "演示一号场" not in a.get(event)
    for fixture in (1, 2, 3):
        pub_rev = form_field(staff.get(event), f"/matches/fixtures/{fixture}/schedule/", "revision")
        staff.post(f"/matches/fixtures/{fixture}/schedule/", {"return_to": "event", "revision": pub_rev})

    # 4. 双裁判并发认领同一场（仅一人成功，携带页面 revision）
    claim_rev_1 = form_field(refs["ref_a"].get(event), "/matches/fixtures/1/claim/", "revision")
    gate = Barrier(2)

    def claim(name):
        gate.wait(timeout=10)
        return name, refs[name].post("/matches/fixtures/1/claim/", {"revision": claim_rev_1}, expected=None)[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = dict(pool.map(claim, refs))
    assert sorted(claims.values()) == [200, 409], claims
    winner_ref = next(name for name, status in claims.items() if status == 200)
    assert "演示一号场" in refs[winner_ref].get("/matches/fixtures/mine/")

    # 5. 未开赛场次拒绝登记赛果；已开赛第 3 场完成比分登记、版本确认与单打积分榜（R04）
    staff.post("/matches/fixtures/1/result/", {
        "winner_id": 3,
        "loser_id": 4,
        "score_summary": "6–4, 6–3",
    }, expected=400)
    staff.post("/matches/fixtures/3/result/", {
        "winner_id": 3,
        "loser_id": 4,
        "score_summary": "6–4, 6–3",
    })
    assert "<td>demo_player_a</td><td>1</td>" not in a.get(event)
    reviewed = form_field(staff.get(event), "/matches/fixtures/3/publish/", "result_revision")
    staff.post("/matches/fixtures/3/publish/", {
        "return_to": "event",
        "winner_id": 3,
        "result_revision": reviewed,
    })
    event_html = a.get(event)
    assert "6–4, 6–3" in event_html
    assert "<td>demo_player_a</td><td>1</td>" in event_html
    assert "<td>demo_player_b</td><td>0</td>" in event_html

    # 6. 请假获批、离线赛事助手查询与调赛
    claim_rev_2 = form_field(refs["ref_a"].get(event), "/matches/fixtures/2/claim/", "revision")
    refs["ref_a"].post("/matches/fixtures/2/claim/", {"return_to": "event", "revision": claim_rev_2})
    refs["ref_a"].post("/leave/apply/", {"fixture_id": 2, "reason": "课程时间冲突"})
    assert "课程时间冲突" in manager.get("/leave/")
    manager.post("/leave/1/review/", {"action": "approve"})
    assert "已批准" in refs["ref_a"].get("/leave/")
    assert "本场有已批准的请假单" in staff.get(event)

    _, _, assistant_body = a.post(
        "/assistant/",
        {"question": "查看我的下一场比赛与报名安排"},
        expected=200,
    )
    assert "演示二号场" in assistant_body

    edit = event + "fixtures/2/edit/"
    revision = Inputs(staff.get(edit)).fields["revision"]
    staff.post(edit, {
        **data,
        "player_a": 5,
        "referee": 7,
        "court": "调整后二号场",
        "scheduled_at": stamp(now + timedelta(days=2, hours=3)),
        "revision": revision,
    })
    assert "调整后二号场" in refs["ref_b"].get("/matches/fixtures/mine/")
    assert "演示二号场" not in refs["ref_a"].get("/matches/fixtures/mine/")
    assert "demo_player_c 对 demo_player_b" in a.get(event)
    assert "本场有已批准的请假单" not in staff.get(event)

    # 7. 撤回公告后旧链接不再展示正文
    staff.post(notice_url + "withdraw/")
    a.request("GET", notice_url, expected=404)
    print("HTTP smoke passed: tennis club singles, notices, guide, offline assistant, concurrent claim/booking, score confirmation, leave and adjustment.")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="tennis-smoke-") as scratch:
        main(scratch)
