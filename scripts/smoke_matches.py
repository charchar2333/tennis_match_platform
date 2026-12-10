import http.client
import os
import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from urllib.parse import urlencode
from uuid import uuid4
from zoneinfo import ZoneInfo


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
        **os.environ, "DJANGO_DEBUG": "true", "DJANGO_SETTINGS_MODULE": "config.settings",
        "DJANGO_SECRET_KEY": secrets.token_urlsafe(64),
        "DJANGO_DB_PATH": str(scratch / f"smoke-{label}.sqlite3"),
        "PYTHONUTF8": "1",
    }
    password = "Demo1" + secrets.token_urlsafe(22)
    password_file = scratch / f"smoke-{label}.password"
    password_file.write_text(password, encoding="utf-8")
    try:
        for args in (("migrate", "--noinput"), ("seed_demo", "--password-file", str(password_file)),
                     ("migrate", "--check"), ("makemigrations", "--check", "--dry-run")):
            subprocess.run([sys.executable, "manage.py", *args], cwd=source, env=env, check=True)
    finally:
        password_file.unlink()
    with (scratch / f"server-{label}.log").open("wb") as log:
        server = subprocess.Popen(
            [sys.executable, "manage.py", "runserver", f"127.0.0.1:{port}", "--noreload"],
            cwd=source, env=env, stdout=log, stderr=log,
        )
        try:
            for attempt in range(40):
                try:
                    Session(port).get("/")
                    break
                except ConnectionError:
                    time.sleep(0.25)
            else:
                raise RuntimeError("Local server did not start")
            exercise(port, password)
        finally:
            server.terminate()
            server.wait(timeout=10)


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

    _, event, _ = staff.post("/matches/new/", {
        "name": "网球现场演示", "event_type": "singles",
        "signup_start": stamp(now - timedelta(hours=1)),
        "signup_end": stamp(now + timedelta(days=1)),
    })
    a.request("GET", event, expected=404)
    staff.post(event + "publish/", {"return_to": "event"})
    a.post(event + "register/", expected=403, token=False)
    for player in (a, b, c):
        player.post(event + "register/", {"return_to": "event"})
        assert "网球现场演示" in player.get("/matches/registrations/mine/")
    assert all(f"demo_player_{suffix}" in staff.get(event + "registrations/") for suffix in "abc")

    # Seeded accounts have deterministic IDs in this newly migrated, empty database.
    data = {
        "player_a": 3, "player_b": 4, "referee": "", "court": "演示一号场",
        "scheduled_at": stamp(now + timedelta(days=2)),
    }
    staff.post(event + "fixtures/new/", data)
    staff.post(event + "fixtures/new/", {**data, "court": "演示二号场"})
    assert "演示一号场" not in a.get(event)
    for fixture in (1, 2):
        staff.post(f"/matches/fixtures/{fixture}/schedule/", {"return_to": "event"})

    gate = Barrier(2)

    def claim(name):
        gate.wait(timeout=10)
        return name, refs[name].post("/matches/fixtures/1/claim/", expected=None)[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = dict(pool.map(claim, refs))
    assert sorted(claims.values()) == [200, 409], claims
    winner_ref = next(name for name, status in claims.items() if status == 200)
    assert "演示一号场" in refs[winner_ref].get("/matches/fixtures/mine/")
    staff.post("/matches/fixtures/1/result/", {"winner_id": 3, "loser_id": 4})
    assert "<td>demo_player_a</td><td>1</td>" not in a.get(event)
    staff.post("/matches/fixtures/1/publish/", {"return_to": "event"})
    assert "<td>demo_player_a</td><td>1</td>" in a.get(event)
    assert "<td>demo_player_b</td><td>0</td>" in a.get(event)

    refs["ref_a"].post("/matches/fixtures/2/claim/", {"return_to": "event"})
    refs["ref_a"].post("/leave/apply/", {"fixture_id": 2, "reason": "课程时间冲突"})
    assert "课程时间冲突" in manager.get("/leave/")
    manager.post("/leave/1/review/", {"action": "approve"})
    assert "已批准" in refs["ref_a"].get("/leave/")
    assert "演示二号场" in refs["ref_a"].get("/matches/fixtures/mine/")
    assert "本场有已批准的请假单" in staff.get(event)
    edit = event + "fixtures/2/edit/"
    revision = Inputs(staff.get(edit)).fields["revision"]
    staff.post(edit, {
        **data, "player_a": 5, "referee": 7, "court": "调整后二号场",
        "scheduled_at": stamp(now + timedelta(days=2, hours=1)), "revision": revision,
    })
    assert "调整后二号场" in refs["ref_b"].get("/matches/fixtures/mine/")
    assert "演示二号场" not in refs["ref_a"].get("/matches/fixtures/mine/")
    assert "demo_player_c 对 demo_player_b" in a.get(event)
    print("HTTP smoke passed: event, enrollment, schedule, concurrent claim, result, ranking, leave and manual adjustment.")


if __name__ == "__main__":
    with TemporaryDirectory(prefix='tennis-smoke-') as scratch:
        main(scratch)
