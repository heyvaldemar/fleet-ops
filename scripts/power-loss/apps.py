#!/usr/bin/env python3
"""apps.py - the applications that keep a SQLite file of their own.

A template whose restore drill names no database engine is marked by a file
alone. For the applications here the power-loss drill also has the application
write a row, through its own API, on its own connection, and reads the file
afterwards. How soon a commit reaches the disk is set per connection
(PRAGMA synchronous), so a row the drill inserted itself would measure the
drill and not the application.

Imported by guest.py, which runs in the guest. Standard library only.
"""
import http.client
import json
import os
import re
import secrets
import sqlite3
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

# What SQLite says of a file it cannot read as a database. Anything else it
# refuses with (locked, cannot open) says nothing about the file.
DAMAGED = r"malformed|not a database|unsupported file format|file is encrypted"


class Refused(Exception):
    pass


# --- reading -----------------------------------------------------------------
def look(path, find, marks, modes=("ro", "rw")):
    """What a SQLite file holds: {"integrity": "ok"|"damaged"|"absent"|"unknown",
    "detail": str} and, for each name in `marks`, whether `find` finds its mark
    (True, False, or None when the file could not be asked).

    Read only where that opens: such a connection writes no page and runs no
    checkpoint, so it flushes nothing the application has not flushed itself.
    A file left with a hot journal opens only for writing, which is what the
    application does with it too."""
    seen = dict({name: None for name in marks}, integrity="unknown", detail="")
    if not os.path.isfile(path):
        return dict(seen, integrity="absent", **{name: False for name in marks})
    for mode in modes:
        try:
            con = sqlite3.connect("file:%s?mode=%s" % (urllib.parse.quote(path), mode), uri=True, timeout=30)
            try:
                found = [str(row[0]) for row in con.execute("PRAGMA integrity_check(20)")]
                seen["integrity"] = "ok" if found == ["ok"] else "damaged"
                seen["detail"] = "" if found == ["ok"] else "; ".join(found)[:300]
                for name, mark in marks.items():
                    try:
                        seen[name] = con.execute(find, (mark,)).fetchone()[0] > 0
                    except sqlite3.DatabaseError as e:
                        if "no such table" not in str(e):
                            raise
                        seen[name] = False  # a database made anew has no row of ours
                return seen
            finally:
                con.close()
        except sqlite3.DatabaseError as e:
            seen["detail"] = str(e)[:300]
            if re.search(DAMAGED, str(e)):
                seen["integrity"] = "damaged"
                return seen
    return seen


def wait_for(path, find, mark, seconds=120):
    """The row the application was asked for is in its file, and the file is
    sound, before anything is measured by it."""
    until = time.monotonic() + seconds
    while True:
        seen = look(path, find, {"row": mark}, ("ro",))
        if seen["row"] and seen["integrity"] == "ok":
            return
        if time.monotonic() > until:
            raise Refused("the application's row cannot be read back before the power cut (integrity %s, %s)"
                          % (seen["integrity"], seen["detail"] or "no such row"))
        time.sleep(3)


# --- asking the application --------------------------------------------------
def web(url, body=None, headers=None, form=False):
    """(status, text) of one request. A string goes as it is, anything else as
    JSON, or as a form."""
    headers = dict(headers or {})
    data = None
    if isinstance(body, str):
        data, headers["Content-Type"] = body.encode(), "text/plain;charset=UTF-8"
    elif body is not None and form:
        data, headers["Content-Type"] = urllib.parse.urlencode(body).encode(), "application/x-www-form-urlencoded"
    elif body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=60) as r:
            return r.status, r.read(1 << 20).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(300).decode("utf-8", "replace")
    except (OSError, http.client.HTTPException) as e:
        return 0, str(e)[:200]


def ask(url, body=None, headers=None, form=False, patience=0):
    """The text of a request that was accepted, tried again for `patience`
    seconds while the application is still getting ready."""
    until = time.monotonic() + patience
    while True:
        status, text = web(url, body, headers, form)
        if status in (200, 201, 204):
            return text
        if time.monotonic() >= until:
            raise Refused("%s answered %s: %s" % (urllib.parse.urlsplit(url).path, status, text[:200]))
        time.sleep(3)


def parsed(text):
    try:
        return json.loads(text)
    except ValueError:
        raise Refused("an answer that is not JSON: %s" % text[:100]) from None


class SocketIO:
    """As much of Socket.IO, over long polling, as it takes to call an event and
    read its acknowledgement."""

    def __init__(self, origin, patience=0):
        url = origin + "/socket.io/?EIO=4&transport=polling"
        opened = ask(url, patience=patience)
        self.url = url + "&sid=" + parsed(opened[1:])["sid"]
        self.calls = 0
        ask(self.url, "40")

    def call(self, event, *args):
        number, self.calls = self.calls, self.calls + 1
        ask(self.url, "42%d%s" % (number, json.dumps([event, *args])))
        start = "43%d[" % number
        until = time.monotonic() + 60
        while time.monotonic() < until:
            for packet in ask(self.url).split("\x1e"):
                if packet == "2":
                    ask(self.url, "3")
                elif packet.startswith(start):
                    answer = parsed(packet[len(start) - 1:])
                    return answer[0] if answer else {}
        raise Refused("no answer to the event %s" % event)


def command(what, args):
    """A command of the application's own. What it prints is not repeated: it
    may name a password or a token."""
    try:
        said = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=180)
    except (subprocess.TimeoutExpired, OSError) as e:
        raise Refused("%s did not run: %s" % (what, type(e).__name__)) from None
    if said.returncode:
        raise Refused("%s exited %d" % (what, said.returncode))
    return said.stdout


# --- the applications --------------------------------------------------------
class App:
    """One application: the service and port it answers on, its database file
    inside that container, the query that finds a row by its mark and the
    statement that removes one (for the control only)."""
    service = file = find = delete = ""
    port = 0

    def at(self, container, address):
        self.container, self.origin = container, "http://%s:%d" % (address, self.port)

    def prepare(self):
        """Once, when the stack is ready."""

    def ready(self):
        """Before each row: whatever takes long is done here, not before the cut."""

    def write(self, mark):
        raise NotImplementedError


class Homebox(App):
    """A row in `tags`, made over the API by an account that registered over it."""
    service, port, file = "homebox", 7745, "/data/homebox.db"
    find = "SELECT count(*) FROM tags WHERE name = ?"
    delete = "DELETE FROM tags WHERE name = ?"
    token = ""

    def prepare(self):
        mail, password = "pldrill@example.com", secrets.token_urlsafe(18)
        ask(self.origin + "/api/v1/users/register",
            {"name": "pl", "email": mail, "password": password, "token": ""}, patience=60)
        said = parsed(ask(self.origin + "/api/v1/users/login", {"username": mail, "password": password}))["token"]
        self.token = said if said.startswith("Bearer ") else "Bearer " + said

    def write(self, mark):
        ask(self.origin + "/api/v1/tags", {"name": mark}, {"Authorization": self.token}, patience=60)


class Vaultwarden(App):
    """A row in `users`: an account registers, as a client registers it."""
    service, port, file = "vaultwarden", 80, "/data/db.sqlite3"
    find = "SELECT count(*) FROM users WHERE name = ?"
    delete = "DELETE FROM users WHERE name = ?"

    def write(self, mark):
        mail = mark + "@example.com"
        token = parsed(ask(self.origin + "/identity/accounts/register/send-verification-email",
                           {"email": mail, "name": mark}, {"Accept": "application/json"}, patience=60))
        # the server does not open what a client encrypted: any text will do
        ask(self.origin + "/identity/accounts/register/finish",
            {"email": mail, "emailVerificationToken": token, "kdf": 0, "kdfIterations": 600000,
             "key": "2.cGw=|cGw=|cGw=", "masterPasswordHash": secrets.token_urlsafe(32)})


class Forgejo(App):
    """A row in `user`: an organisation, made over the API by an administrator
    that the application's own command made."""
    service, port, file = "forgejo", 3000, "/data/gitea/forgejo.db"
    find = 'SELECT count(*) FROM "user" WHERE name = ?'
    delete = 'DELETE FROM "user" WHERE name = ?'
    token = ""

    def prepare(self):
        forgejo = ["docker", "exec", "-u", "git", self.container, "forgejo", "admin", "user"]
        command("forgejo admin user create",
                forgejo + ["create", "--admin", "--username", "pldrill", "--email", "pldrill@example.com",
                           "--random-password", "--must-change-password=false"])
        said = command("forgejo admin user generate-access-token",
                       forgejo + ["generate-access-token", "--username", "pldrill", "--token-name", "pl-drill", "--raw"])
        self.token = (said.split() or [""])[-1]

    def write(self, mark):
        ask(self.origin + "/api/v1/orgs", {"username": mark}, {"Authorization": "token " + self.token}, patience=60)


class UptimeKuma(App):
    """A row in `tag`, added over the Socket.IO API the page itself uses. A new
    install first asks which database it gets: SQLite here."""
    service, port, file = "uptime-kuma", 3001, "/app/data/kuma.db"
    find = "SELECT count(*) FROM tag WHERE name = ?"
    delete = "DELETE FROM tag WHERE name = ?"
    session = None

    def prepare(self):
        self.password = "Pl1-" + secrets.token_urlsafe(18)
        status, text = web(self.origin + "/setup-database-info")
        if status == 200 and '"needSetup":true' in text.replace(" ", ""):
            ask(self.origin + "/setup-database", {"dbConfig": {"type": "sqlite"}})
        until = time.monotonic() + 300
        while True:  # the database is made while the server is away
            try:
                made = SocketIO(self.origin).call("setup", "pldrill", self.password)
                if made.get("ok"):
                    return
                why = str(made.get("msg"))[:100]
            except Refused as e:
                why = str(e)
            if time.monotonic() > until:
                raise Refused("uptime-kuma did not take its first account: " + why)
            time.sleep(5)

    def ready(self):
        # A session that sat through the wait before the cut is gone: a new one.
        self.session = SocketIO(self.origin, patience=60)
        said = self.session.call("login", {"username": "pldrill", "password": self.password, "token": ""})
        if not said.get("ok"):
            raise Refused("uptime-kuma did not let its account in")

    def write(self, mark):
        said = self.session.call("addTag", {"name": mark, "color": "#4B5563"})
        if not said.get("ok"):
            raise Refused("uptime-kuma did not add the tag: %s" % str(said.get("msg"))[:100])


class HomeAssistant(App):
    """A row in `states`, written by the recorder for a state set over the API.
    The recorder commits every few seconds, so the answer to the last request
    before the cut does not mean a commit."""
    service, port, file = "homeassistant", 8123, "/config/home-assistant_v2.db"
    find = "SELECT count(*) FROM states WHERE state = ?"
    delete = "DELETE FROM states WHERE state = ?"
    token = ""

    def prepare(self):
        client = self.origin + "/"
        made = parsed(ask(self.origin + "/api/onboarding/users",
                          {"client_id": client, "name": "pl", "username": "pldrill", "language": "en",
                           "password": secrets.token_urlsafe(18)}, patience=300))
        self.token = parsed(ask(self.origin + "/auth/token",
                                {"grant_type": "authorization_code", "code": made["auth_code"], "client_id": client},
                                form=True))["access_token"]

    def write(self, mark):
        ask(self.origin + "/api/states/sensor.pl_drill", {"state": mark}, {"Authorization": "Bearer " + self.token},
            patience=60)


APPS = {"forgejo": Forgejo, "homeassistant": HomeAssistant, "homebox": Homebox, "uptime-kuma": UptimeKuma,
        "vaultwarden": Vaultwarden}
