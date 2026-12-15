"""Tests für den NZBLab-Agenten mit nachgebautem /sys und /proc (kein echtes NAS nötig)."""
import calendar
import contextlib
import io
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import nzblab_agent as a
import unittest.mock
from testhelp import Server115      # 1.21: gemeinsam mit test_layouts.py
from unittest.mock import patch

a.KEYS_REQUIRE_TLS = False      # die alten Tests sprechen Klartext; die TLS-Tests von 1.20.0 schalten es mit patch.object wieder an
SHIPPED_PRICE_ALLOWED = {k: v["allowed"] for k, v in a.PRICE_SOURCES.items()}   # Auslieferungs-Stand, vor dem Umschalten für die Tests
for _src in ("toppreise", "geizhals"):   # die Preis-Tests prüfen die Abfrage-Logik mit erlaubten Quellen (keine Netz-Anfragen)
    a.PRICE_SOURCES[_src]["allowed"] = True


class PriceSourcesShippedTest(unittest.TestCase):
    def test_toppreise_und_geizhals_sind_ohne_erlaubnis_aus(self):
        """Ohne schriftliche Erlaubnis keine Abfrage: erst mit Zusage wieder einschalten (dann «terms» anpassen)."""
        self.assertFalse(SHIPPED_PRICE_ALLOWED["toppreise"])
        self.assertFalse(SHIPPED_PRICE_ALLOWED["geizhals"])


def wfile(path, mode, data):
    """Datei schreiben und sofort schliessen (keine ResourceWarning in den Tests)."""
    with open(path, mode) as f:
        f.write(data)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class FakeHost:
    def __init__(self):
        self.dir = tempfile.mkdtemp()
        self.sys = f"{self.dir}/sys"
        self.proc = f"{self.dir}/proc"
        write(f"{self.sys}/class/hwmon/hwmon5/name", "coretemp")
        write(f"{self.sys}/class/hwmon/hwmon5/temp1_label", "Package id 0")
        write(f"{self.sys}/class/hwmon/hwmon5/temp1_input", "71000")
        write(f"{self.sys}/class/hwmon/hwmon5/temp1_crit", "100000")
        write(f"{self.sys}/class/hwmon/hwmon5/temp1_max", "95000")
        write(f"{self.sys}/class/hwmon/hwmon5/temp2_label", "Core 0")
        write(f"{self.sys}/class/hwmon/hwmon5/temp2_input", "69000")
        write(f"{self.sys}/class/hwmon/hwmon0/name", "nvme")
        write(f"{self.sys}/class/hwmon/hwmon0/temp1_label", "Composite")
        write(f"{self.sys}/class/hwmon/hwmon0/temp1_input", "41850")
        os.makedirs(f"{self.sys}/class/drm/card0/gt/gt1", exist_ok=True)
        self.set_gpu(0)
        write(f"{self.sys}/class/drm/card0/gt/gt1/rps_act_freq_mhz", "900")
        write(f"{self.proc}/meminfo", "MemTotal:  1000 kB\nMemAvailable: 250 kB\n")
        self.set_cpu(0, 0)
        self.set_disk(0)
        write(f"{self.proc}/42/stat", "42 (Plex Media Serv) S 1 1 1 0 -1 0 0 0 0 0 100 50 0 0 20 0 1 0 0 0 0")
        write(f"{self.proc}/42/cgroup", "0::/docker/0123456789abcdef")

    def set_gpu(self, rc6_ms):
        write(f"{self.sys}/class/drm/card0/gt/gt1/rc6_residency_ms", str(rc6_ms))

    def set_cpu(self, busy, idle):
        write(f"{self.proc}/stat", f"cpu  {busy} 0 0 {idle} 0 0 0 0 0 0\ncpu0 {busy} 0 0 {idle} 0 0 0 0 0 0\n")

    def set_disk(self, sectors):
        write(f"{self.proc}/diskstats", f"   8      16 sdb 0 0 {sectors} 0 0 0 0 0 0 0 0\n")


class AgentTest(unittest.TestCase):
    def test_messen(self):
        h = FakeHost()
        s = a.Sampler(h.sys, h.proc)
        s.sample()
        time.sleep(1.1)
        h.set_cpu(75, 25)
        h.set_gpu(300)            # 0,3 s Ruhe in ~1,1 s → Medien-Einheit ~73 % beschäftigt
        h.set_disk(2048)
        r = s.sample()
        self.assertEqual(r["cpu"], 75.0)
        self.assertEqual(r["temps"]["CPU"], 71.0)
        self.assertEqual(r["temps"]["CPU Kern 0"], 69.0)
        self.assertIn("NVMe 0", r["temps"])
        # 2.63: Grenzwert laut hwmon (crit vor max), nur für Sensoren, die einen melden
        self.assertEqual(r["limits"]["CPU"], 100.0)
        self.assertNotIn("NVMe 0", r["limits"])
        self.assertTrue(60 < r["gpu"]["Medien"] < 80, r["gpu"])
        self.assertEqual(r["gpu"]["Medien MHz"], 900)
        self.assertGreater(r["disks"]["sdb"], 500)
        self.assertEqual(r["mem"]["percent"], 75.0)

    def test_stunden_und_wecker(self):
        store = a.Store(":memory:")
        alerts = []
        w = a.Watcher(store, lambda t, x: alerts.append(t))
        t0 = 1_760_000_000 // 3600 * 3600
        for i in range(120):                       # eine Stunde, alle 30 s
            t = t0 + i * 30
            busy = 1500.0 if i == 100 else 0.0     # Platte nach 50 Minuten Ruhe angelaufen
            s = {"t": t, "cpu": 20.0, "temps": {"CPU": 97.0 if i > 80 else 60.0}, "gpu": {"Medien": 10.0},
                 "disks": {"sdb": busy}, "top": [["plex", 150.0]]}
            store.add(s)
            w.feed(s)
        store.roll_hour(t0)
        h = store.hourly(0)[0]
        self.assertEqual(h["temps"]["CPU"][0], 97.0)
        self.assertEqual(h["top"][0][0], "plex")
        wakes = store.wakes(0)
        self.assertEqual(len(wakes), 1)
        self.assertEqual(wakes[0]["disk"], "sdb")
        self.assertEqual(alerts, ["NAS zu heiss"])  # genau einmal

    def test_http_mit_token(self):
        store = a.Store(":memory:")
        store.add({"t": int(time.time()), "cpu": 5.0})
        srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(store, lambda: {"cpu": 1.0}, "geheim"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        self.assertTrue(json.load(urllib.request.urlopen(base + "/api/ping"))["ok"])
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/api/now")
        self.assertEqual(e.exception.code, 401)
        req = urllib.request.Request(base + "/api/history?hours=1", headers={"Authorization": "Bearer geheim"})
        self.assertEqual(len(json.load(urllib.request.urlopen(req))["rows"]), 1)
        # Übersicht im Browser: Seite ohne Token, aber mit strenger CSP; Werte bleiben hinter dem Token
        page = urllib.request.urlopen(base + "/")
        self.assertIn("text/html", page.headers["Content-Type"])
        self.assertIn("connect-src 'self'", page.headers["Content-Security-Policy"])
        html = page.read().decode()
        self.assertIn("NASlab", html)
        self.assertNotIn("geheim", html)
        # 1.9.0: Token nur im Tab (sessionStorage), keine NAS-Werte in der Seite, Seite holt alles per Token
        self.assertIn("sessionStorage", html)
        self.assertNotIn("localStorage.setItem", html)
        self.assertNotIn(a.socket.gethostname(), html.replace("NASlab", "").replace("NZBLab", ""))
        self.assertIn("Authorization", html)
        self.assertIn("/api/cache/shares", html)
        page2 = urllib.request.urlopen(base + "/index.html")
        self.assertEqual(page2.read().decode(), html)
        for path in ("/api/info", "/api/now", "/api/history?hours=24", "/api/cache/shares", "/api/today"):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(urllib.request.Request(base + path, headers={"Authorization": "Bearer falsch"}))
            self.assertEqual(e.exception.code, 401, path)
        info = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/info", headers={"Authorization": "Bearer geheim"})))
        self.assertEqual(info["version"], "1.22.0")
        srv.shutdown()


class HelloTest(unittest.TestCase):
    """Heimnetz-Prüfung der App (ab 1.11.0): /api/hello ohne Token, Beweis per HMAC, Token verlässt den Agent nie."""

    # Fester Prüfwert, derselbe steht im Kotlin-Test (HomeCheckTest.hmacWieImAgent)
    VECTOR = ("test-token", "00112233445566778899aabbccddeeff",
              "4f8277a88a5775033e37ff956e881dc823e3898966b2228b11fa617827b563f5")

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cfg = patch.object(a, "CONFIG", self.dir)
        self.cfg.start()
        a.AGENT_ID["v"] = None

    def tearDown(self):
        self.cfg.stop()
        a.AGENT_ID["v"] = None

    def test_fester_pruefwert(self):
        import hashlib, hmac
        tok, nonce, proof = self.VECTOR
        want = hmac.new(tok.encode(), ("nzblab-hello:" + nonce).encode(), hashlib.sha256).hexdigest()
        self.assertEqual(a.hello_proof(tok, nonce), want)
        self.assertEqual(a.hello_proof(tok, nonce), proof)

    def test_hello_endpunkt(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(a.Store(":memory:"), lambda: {}, "geheim"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            nonce = "0123456789abcdef0123456789abcdef"
            r = json.load(urllib.request.urlopen(base + "/api/hello?nonce=" + nonce))
            self.assertEqual(r["proof"], a.hello_proof("geheim", nonce))
            self.assertNotIn("version", r)                   # ab 1.19.0 ohne Version
            self.assertRegex(r["id"], r"^[0-9a-f]{32}$")
            self.assertNotIn("geheim", json.dumps(r))
            # Kennung bleibt fest (settings.json), auch nach einem Neustart des Agents
            a.AGENT_ID["v"] = None
            r2 = json.load(urllib.request.urlopen(base + "/api/hello?nonce=" + "f" * 32))
            self.assertEqual(r2["id"], r["id"])
            self.assertNotEqual(r2["proof"], r["proof"])
            with open(os.path.join(self.dir, "settings.json")) as f:
                self.assertEqual(json.load(f)["agent_id"], r["id"])
            # Ungültige Nonce: 400, fremder Host-Name (DNS-Rebinding): 403
            for bad in ("", "abc", "G" * 32, "A" * 32, "0" * 33, "0" * 31 + "%0a"):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    urllib.request.urlopen(base + "/api/hello?nonce=" + bad)
                self.assertEqual(e.exception.code, 400, bad)
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(urllib.request.Request(base + "/api/hello?nonce=" + nonce, headers={"Host": "evil.example"}))
            self.assertEqual(e.exception.code, 403)
        finally:
            srv.shutdown()


class RequestBoundsTest(unittest.TestCase):
    def test_konfiguration_lehnt_unvollstaendige_und_grosse_requests_ab(self):
        from http.client import HTTPConnection
        from unittest.mock import patch
        store = a.Store(":memory:")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(store, lambda: {}, "geheim"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with patch.object(a, "save_settings") as save:
                for length, body, status in [(10001, b"", 413), (-1, b"", 400), ("abc", b"", 400),
                                             (1, b"{", 400), (2, b"[]", 400), (1, b"\xff", 400)]:
                    conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=3)
                    conn.request("POST", "/api/config", body=body,
                                 headers={"Authorization": "Bearer geheim", "Content-Length": str(length)})
                    response = conn.getresponse()
                    self.assertEqual(response.status, status, (length, response.read()))
                    response.read()
                    conn.close()
                save.assert_not_called()
        finally:
            srv.shutdown()
            srv.server_close()


class FileIndexTest(unittest.TestCase):
    def test_index_und_suche(self):
        import tempfile, nzblab_agent as a
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as cfg:
            for d in ["Media/Serien/One Piece (1999)", "Media/Filme/Tenzing (2026)", "appdata/plex"]:
                os.makedirs(os.path.join(root, d))
            wfile(os.path.join(root, "Media/Serien/One Piece (1999)/One Piece - S01E1023.mkv"), "wb", b"x" * 10)
            wfile(os.path.join(root, "Media/Filme/Tenzing (2026)/Tenzing.mkv"), "wb", b"x")
            wfile(os.path.join(root, "appdata/plex/geheim.db"), "wb", b"x")
            ix = a.FileIndex(os.path.join(cfg, "files.db"), root=root, exclude={"appdata"})
            ix.build()
            st = ix.status()
            self.assertEqual(st["files"], 2)          # appdata ausgelassen
            self.assertFalse(st["running"])
            r = ix.search("one piece 1023")
            self.assertEqual([x["name"] for x in r], ["One Piece - S01E1023.mkv"])
            self.assertEqual(r[0]["path"], "Media/Serien/One Piece (1999)/One Piece - S01E1023.mkv")
            self.assertEqual(r[0]["size"], 10)
            self.assertEqual(ix.search("geheim"), [])
            self.assertTrue(ix.search("tenzing")[0]["dir"])   # Ordner zuerst

    def test_aufraeumen(self):
        import tempfile, nzblab_agent as a
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as cfg:
            os.makedirs(os.path.join(root, "Media/Downloads/alt_film"))
            os.makedirs(os.path.join(root, "Media/_Papierkorb"))
            old = os.path.join(root, "Media/Downloads/alt_film/a.mkv"); wfile(old, "wb", b"x" * 100)
            os.utime(old, (time.time() - 40 * 86400, time.time() - 40 * 86400))
            wfile(os.path.join(root, "Media/Downloads/neu.mkv"), "wb", b"x" * 5)
            wfile(os.path.join(root, "Media/_Papierkorb/weg.mkv"), "wb", b"x" * 7)
            ix = a.FileIndex(os.path.join(cfg, "files.db"), root=root, exclude=set())
            ix.build()
            c = {x["path"]: x for x in ix.cleanup(30)}
            self.assertEqual(c["Media/Downloads"]["size"], 105)
            self.assertEqual(c["Media/Downloads"]["old_size"], 100)
            self.assertEqual(c["Media/_Papierkorb"]["files"], 1)


class ArrayNetTest(unittest.TestCase):
    def md(self, d, state="STARTED", status="DISK_OK", errors=0):
        os.makedirs(d, exist_ok=True)
        wfile(os.path.join(d, "mdstat"), "w", 
            f"mdState={state}\nmdResync=0\ndiskName.1=md1p1\nrdevName.1=sdc\nrdevStatus.1={status}\nrdevNumErrors.1={errors}\n"
            "diskName.0=\nrdevName.0=\nrdevStatus.0=DISK_NP_DSBL\nrdevNumErrors.0=0\n")

    def test_array_alarme(self):
        import tempfile, nzblab_agent as a
        sent = []
        with tempfile.TemporaryDirectory() as proc:
            w = a.ArrayWatch(lambda t, x: sent.append(t), proc=proc)
            self.md(proc); r = w.check()
            self.assertEqual(r["state"], "STARTED"); self.assertEqual([d["device"] for d in r["disks"]], ["sdc"]); self.assertEqual(sent, [])
            self.md(proc, errors=3); w.check()
            self.assertEqual(sent, ["Neue Plattenfehler"])
            self.md(proc, status="DISK_DSBL", errors=3); w.check()
            self.md(proc, state="STOPPED", status="DISK_DSBL", errors=3); w.check()
            self.assertEqual(sent, ["Neue Plattenfehler", "Festplatte ausgefallen", "Array nicht gestartet"])
            w.check()                                     # gleicher Zustand: keine zweite Meldung
            self.assertEqual(len(sent), 3)

    def test_netz(self):
        import tempfile, nzblab_agent as a
        with tempfile.TemporaryDirectory() as root:
            proc, sysd = os.path.join(root, "proc"), os.path.join(root, "sys")
            os.makedirs(os.path.join(proc, "1/net")); os.makedirs(sysd)
            def dev(rx, tx):
                wfile(os.path.join(proc, "1/net/dev"), "w", "h1\nh2\n    lo: 5 0 0 0 0 0 0 0 5 0 0 0 0 0 0 0\n"
                    f"  eth0: {rx} 0 0 0 0 0 0 0 {tx} 0 0 0 0 0 0 0\n docker0: 9 0 0 0 0 0 0 0 9 0 0 0 0 0 0 0\n")
            smp = a.Sampler(sysd, proc)
            dev(1000, 500); smp.net(100.0)
            dev(3000, 1500); n = smp.net(102.0)
            self.assertEqual(n, {"eth0": {"rx": 1000, "tx": 500}})

    def test_netz_gestapelt_nur_einmal(self):
        """Unraid: eth0 → bond0 → br0 tragen denselben Verkehr; nur die oberste Schnittstelle (ohne «master») zählt (1.18.1)."""
        import tempfile, nzblab_agent as a
        with tempfile.TemporaryDirectory() as root:
            proc, sysd = os.path.join(root, "proc"), os.path.join(root, "sys")
            os.makedirs(os.path.join(proc, "1/net"))
            for i in ("eth0", "bond0", "br0", "eth1"):
                os.makedirs(os.path.join(sysd, "class/net", i))
            os.symlink(os.path.join(sysd, "class/net/bond0"), os.path.join(sysd, "class/net/eth0/master"))
            os.symlink(os.path.join(sysd, "class/net/br0"), os.path.join(sysd, "class/net/bond0/master"))
            def dev(rx, tx):
                wfile(os.path.join(proc, "1/net/dev"), "w", "h1\nh2\n    lo: 5 0 0 0 0 0 0 0 5 0 0 0 0 0 0 0\n"
                    f"  eth0: {rx} 0 0 0 0 0 0 0 {tx} 0 0 0 0 0 0 0\n bond0: {rx} 0 0 0 0 0 0 0 {tx} 0 0 0 0 0 0 0\n"
                    f"   br0: {rx} 0 0 0 0 0 0 0 {tx} 0 0 0 0 0 0 0\n  eth1: {rx * 2} 0 0 0 0 0 0 0 {tx} 0 0 0 0 0 0 0\n")
            smp = a.Sampler(sysd, proc)
            dev(1000, 500); smp.net(100.0)
            dev(3000, 1500); n = smp.net(102.0)
            # eth1 hängt an keiner Brücke und zählt eigenständig (Synology-Fall mit zwei Karten)
            self.assertEqual(n, {"br0": {"rx": 1000, "tx": 500}, "eth1": {"rx": 2000, "tx": 500}})



class Agent119RestTest(unittest.TestCase):
    def test_hosts_zu_breit_abgewiesen(self):
        import nzblab_agent as a
        self.assertEqual(a._extra_hosts(".com, *.example.org, nas.example.org, .vpn.example.net"), ("nas.example.org", ".vpn.example.net"))

    def test_hello_ohne_version(self):
        import inspect, nzblab_agent as a
        src = inspect.getsource(a)
        line = [l for l in src.splitlines() if '"proof": hello_proof(tok, nonce)' in l][0]
        self.assertNotIn("VERSION", line)

    def test_ntfy_zahlenname_nie_lokal(self):
        import nzblab_agent as a
        old = a.ntfy_url
        try:
            for u in ("https://2915221794/thema12345", "https://0xadc0ffee/thema12345"):
                a.ntfy_url = lambda u=u: u
                self.assertFalse(a.ntfy_names_allowed(), u)
            a.ntfy_url = lambda: "https://nas/thema12345"
            self.assertTrue(a.ntfy_names_allowed())
        finally:
            a.ntfy_url = old


class TodayTest(unittest.TestCase):
    def test_plattenpreise(self):
        d = tempfile.mkdtemp()
        days = [time.strftime("%Y-%m-%d", time.localtime(time.time() - i * 86400)) for i in range(20, -1, -1)]
        hist = [{"d": x, "chf": 1000.0 - (50 if i == 20 else 0), "per_tb": 35.0} for i, x in enumerate(days)]
        write(f"{d}/prices.json", json.dumps({"updated": int(time.time()), "queries": {
            "hdd28": {"label": "28 TB Festplatte", "tb": 28, "history": hist, "best": {"name": "Seagate Exos", "chf": 950.0, "per_tb": 33.9}},
            "hdd3": {"label": "3 TB Festplatte", "tb": 3, "history": hist[-3:], "best": {"name": "WD Blue", "chf": 120.0, "per_tb": 40.0}}}}))
        old = a.PRICES_FILE, a.CONFIG
        a.PRICES_FILE, a.CONFIG = f"{d}/prices.json", d
        try:
            s = {x["key"]: x for x in a.price_summary()["sizes"]}
            # 28 TB: heute tiefster Preis seit 90 Tagen und > 3 % unter dem Mittel → günstig
            self.assertTrue(s["hdd28"]["cheap"]); self.assertEqual(s["hdd28"]["low90"], 950.0); self.assertEqual(s["hdd28"]["high90"], 1000.0)
            # 3 TB: zu wenig Verlauf, keine Grenze → nicht günstig
            self.assertFalse(s["hdd3"]["cheap"])
            # Eigene Grenze aus der App
            a.save_settings({"price_alerts": {"hdd3": 130}})
            s = {x["key"]: x for x in a.price_summary()["sizes"]}
            self.assertTrue(s["hdd3"]["cheap"]); self.assertIn("Grenze", s["hdd3"]["reason"])
            # Beobachtete Serie aus der App: erscheint sofort (noch ohne Preis), mit fertiger Suche für den Preis-Wächter
            a.save_settings({"price_watch": [{"series": "ironwolfpro", "tb": 16}, {"series": "ironwolf", "tb": 99}]})
            w = a.price_watchlist()
            self.assertEqual([x["key"] for x in w], ["w_ironwolfpro_16"])
            self.assertEqual(w[0]["q"], "Seagate IronWolf Pro 16TB")
            s = {x["key"]: x for x in a.price_summary()["sizes"]}
            self.assertTrue(s["w_ironwolfpro_16"]["pending"]); self.assertTrue(s["w_ironwolfpro_16"]["watch"])
            # «Alle NAS-Platten» einer Grösse: eine Suche über alle Serien, Treffer passt zu irgendeiner davon
            a.save_settings({"price_watch": [{"series": "allnas", "tb": 28}]})
            w = a.price_watchlist()
            self.assertEqual([x["key"] for x in w], ["w_allnas_28"])
            self.assertEqual(w[0]["q"], "28TB HDD intern")
            self.assertTrue(any("exos" in x["must"] for x in w[0]["any"]))
            self.assertTrue(a.from_private_net("192.168.1.10")); self.assertFalse(a.from_private_net("8.8.8.8"))
            a.PRICES_FILE = f"{d}/fehlt.json"
            a.save_settings({"price_watch": []})
            self.assertFalse(a.price_summary()["available"])
        finally:
            a.PRICES_FILE, a.CONFIG = old

    def test_heute_aus_allen_quellen(self):
        import calendar, sqlite3, tempfile
        d = tempfile.mkdtemp()
        now = int(time.time())
        # Unraid-Meldung (ungelesen)
        os.makedirs(f"{d}/notify/unread"); os.makedirs(f"{d}/notify/archive")
        with open(f"{d}/notify/unread/a.notify", "w") as f:
            f.write(f'timestamp={now - 60}\nevent=Docker\nsubject="Docker-Image fast voll"\ndescription="92 % belegt"\nimportance="warning"\n')
        with open(f"{d}/notify/archive/alt.notify", "w") as f:
            f.write(f"timestamp={now - 3 * 86400}\nsubject=Alt\nimportance=normal\n")
        # SABnzbd-Verlauf
        os.makedirs(f"{d}/shares/appdata/binhex-sabnzbd/data/admin")
        db = sqlite3.connect(f"{d}/shares/appdata/binhex-sabnzbd/data/admin/history1.db")
        db.execute("CREATE TABLE history (completed INTEGER, name TEXT, category TEXT, status TEXT, bytes INTEGER, fail_message TEXT)")
        db.execute("INSERT INTO history VALUES (?,?,?,?,?,?)", (now - 120, "Film.2025.German.1080p", "movies", "Completed", 4_200_000_000, ""))
        db.execute("INSERT INTO history VALUES (?,?,?,?,?,?)", (now - 300, "Serie.S01E02.German", "tv", "Failed", 0, "Fehlende Blöcke"))
        db.commit(); db.close()
        # Docker: einer abgestürzt
        os.makedirs(f"{d}/docker/abc")
        iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now - 600))
        with open(f"{d}/docker/abc/config.v2.json", "w") as f:
            json.dump({"Name": "/plex", "State": {"Running": False, "ExitCode": 1, "StartedAt": iso, "FinishedAt": iso}}, f)
        # Systemprotokoll
        os.makedirs(f"{d}/log")
        stamp = time.strftime("%b %d %H:%M:%S", time.localtime(now - 30))
        with open(f"{d}/log/syslog", "w") as f:
            for _ in range(3):
                f.write(f"{stamp} nas kernel: sdb: I/O error, dev sdb, sector 1234\n")
            f.write(f"{stamp} nas emhttpd: alles gut\n")
        store = a.Store(":memory:")
        store.add_event("heat", "err", "NAS zu heiss", "CPU über 95 °C")
        t = a.Today(store, files_root=f"{d}/shares", notify_dir=f"{d}/notify", log_dir=f"{d}/log", docker_dir=f"{d}/docker")
        with patch.object(a, "LOGS_ON", True):
            r = t.collect(24)
        titles = [e["title"] for e in r["items"]]
        self.assertIn("Docker-Image fast voll", titles)
        self.assertNotIn("Alt", titles)                         # älter als 24 Std.
        self.assertIn("Heruntergeladen: Film.2025.German.1080p", titles)
        self.assertIn("Download fehlgeschlagen: Serie.S01E02.German", titles)
        self.assertIn("plex abgestürzt", titles)
        self.assertIn("NAS zu heiss", titles)
        sys_items = [e for e in r["items"] if e["kind"] == "syslog"]
        self.assertEqual(len(sys_items), 1)                     # dreimal dieselbe Meldung = eine Zeile
        self.assertIn("(3×)", sys_items[0]["text"])
        self.assertEqual(r["summary"]["downloads"], 1)
        self.assertEqual(r["summary"]["failed"], 1)
        self.assertEqual(r["summary"]["unread"], 1)
        self.assertTrue(all(r["sources"].values()))
        self.assertEqual(r["items"], sorted(r["items"], key=lambda e: -e["t"]))



class NicTest(unittest.TestCase):
    def test_karte_hinter_bruecke_und_bond(self):
        import tempfile
        d = tempfile.mkdtemp()
        os.makedirs(f"{d}/proc/1/net")
        with open(f"{d}/proc/1/net/route", "w") as f:
            f.write("Iface\tDestination\tGateway\n shim-br0\t00000000\t0101A8C0\nbr0\t00000000\t0101A8C0\n".replace("\n shim", "\nshim"))
        net = f"{d}/sys/class/net"
        os.makedirs(f"{net}/br0/brif/bond0"); os.makedirs(f"{net}/bond0/bonding")
        with open(f"{net}/bond0/bonding/slaves", "w") as f:
            f.write("eth0 eth1\n")
        for i, sp, st in (("eth0", "10000", "up"), ("eth1", "-1", "down")):
            os.makedirs(f"{net}/{i}/device")
            for k, v in (("speed", sp), ("operstate", st), ("device/vendor", "0x1d6a"), ("device/device", "0x04c0")):
                with open(f"{net}/{i}/{k}", "w") as f:
                    f.write(v + "\n")
        n = a.nic_info(f"{d}/sys", f"{d}/proc")
        self.assertEqual(n["iface"], "eth0")
        self.assertEqual(n["via"], "br0")
        self.assertEqual(n["speed_mbit"], 10000)
        self.assertEqual(n["model"], "Marvell AQtion AQC113")



class StorageTreeTest(unittest.TestCase):
    """Speicher-Analyse (1.7.0): Ordnergrössen aus dem Index, direkt und aufsummiert."""

    def test_tree_and_largest(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "root")
            os.makedirs(os.path.join(root, "Media", "Filme", "A"))
            os.makedirs(os.path.join(root, "Dokumente"))
            with open(os.path.join(root, "Media", "Filme", "A", "a.mkv"), "wb") as f:
                f.write(b"x" * 5000)
            with open(os.path.join(root, "Dokumente", "x_y.txt"), "wb") as f:
                f.write(b"x" * 100)
            idx = a.FileIndex(os.path.join(d, "i.db"), root=root, exclude=set())
            self.assertFalse(idx.tree("")["ready"])
            idx.build()
            t = idx.tree("")
            self.assertEqual(t["size"], 5100)
            self.assertEqual([c["name"] for c in t["children"]], ["Media", "Dokumente"])
            self.assertEqual(idx.tree("Media/Filme")["children"][0]["size"], 5000)
            # «_» im Namen darf nicht als Platzhalter wirken
            self.assertEqual([c["name"] for c in idx.tree("Dokumente")["children"]], ["x_y.txt"])
            self.assertEqual(idx.largest("", 1)[0]["name"], "a.mkv")



class MoverUndAbstuerzeTest(unittest.TestCase):
    def test_mover_erkennen(self):
        h = FakeHost()
        smp = a.Sampler(h.sys, h.proc)
        self.assertFalse(smp.sample()["mover"])
        write(f"{h.proc}/77/stat", "77 (move) R 1 1 1 0 -1 0 0 0 0 0 10 5 0 0 20 0 1 0 0 0 0")
        write(f"{h.proc}/77/cmdline", "/usr/libexec/unraid/move\0-e\0")
        self.assertTrue(smp.sample()["mover"])
        # «mover status» (nur Abfrage) zählt nicht
        write(f"{h.proc}/77/stat", "77 (mover) S 1 1 1 0 -1 0 0 0 0 0 10 5 0 0 20 0 1 0 0 0 0")
        write(f"{h.proc}/77/cmdline", "/bin/bash\0/usr/local/sbin/mover\0status\0")
        self.assertFalse(smp.sample()["mover"])

    def test_absturzberichte(self):
        crashes = a.CrashStore(tempfile.mkdtemp())
        srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(a.Store(":memory:"), lambda: {}, "geheim", crashes=crashes))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        body = json.dumps({"version": "2.18.14", "screen": "dashboard", "kind": "crash", "trace": "java.lang.IllegalStateException"}).encode()
        # Ohne Token: abgelehnt
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(base + "/api/crash", data=body, method="POST"))
        self.assertEqual(e.exception.code, 401)
        req = urllib.request.Request(base + "/api/crash", data=body, method="POST", headers={"Authorization": "Bearer geheim", "Content-Type": "application/json"})
        self.assertTrue(json.load(urllib.request.urlopen(req))["ok"])
        # Lesen: ab 1.16.1 (Audit Lauf 2) immer mit Token, auch vom NAS selbst (Loopback) und hinter einem Proxy
        for hdr in ({}, {"Host": "127.0.0.1:8099"}, {"Host": "evil.example:8099"}, {"X-Forwarded-For": "203.0.113.9"}):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(urllib.request.Request(base + "/api/crashes", headers=hdr))
            self.assertEqual(e.exception.code, 401, hdr)
            self.assertNotIn("IllegalStateException", e.exception.read().decode())
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(base + "/api/crashes", headers={"Authorization": "Bearer falsch"}))
        self.assertEqual(e.exception.code, 401)
        got = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/crashes", headers={"Authorization": "Bearer geheim"})))["crashes"]
        self.assertEqual(got[0]["version"], "2.18.14")
        self.assertIn("IllegalStateException", got[0]["trace"])
        # Preis-Beobachtungsliste bleibt ohne Token aus dem Heimnetz, aber nicht mit fremdem Host-Namen (DNS-Rebinding)
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(base + "/api/prices/watch", headers={"Host": "evil.example:8099"}))
        self.assertEqual(e.exception.code, 403)
        ok = urllib.request.Request(base + "/api/crashes", headers={"Host": "evil.example", "Authorization": "Bearer geheim"})
        self.assertEqual(json.load(urllib.request.urlopen(ok))["crashes"][0]["version"], "2.18.14")
        srv.shutdown()

    def test_host_header_gegen_dns_rebinding(self):
        for h in ("127.0.0.1:8099", "192.168.1.10", "[::1]:8099", "localhost:8099", "nas", "tower:8099", "nas.local",
                  "nas.lan:8099", "nas.home.arpa", "box.internal"):
            self.assertTrue(a.local_host_header(h), h)
        for h in ("", "evil.example", "evil.example:8099", "192.168.1.10.evil.example", "nas.local.evil.example",
                  "a b", "x/y", "[::1"):
            self.assertFalse(a.local_host_header(h), h)

    def test_externe_preisliste_wird_in_freigabe_gefunden(self):
        d = tempfile.mkdtemp()
        os.makedirs(f"{d}/Medien"); os.makedirs(f"{d}/daten/nzblab-prices")
        write(f"{d}/daten/nzblab-prices/prices.json", "{}")
        old = (a.PRICES_FILE, a.FILES_ROOT, dict(a._PRICES_FOUND), a.CONFIG)
        os.environ["NZBLAB_PRICES_SCAN_SHARES"] = "1"      # ab 1.20.4 sucht der Agent nur mit dieser Einstellung in Freigaben
        try:
            a.PRICES_FILE, a.FILES_ROOT, a.CONFIG = "", d, tempfile.mkdtemp()
            a._PRICES_FOUND.update(path="", checked=None)
            self.assertEqual(a.prices_path(now=1000), f"{d}/daten/nzblab-prices/prices.json")
            a.PRICES_FILE = "/x/prices.json"
            self.assertEqual(a.prices_path(), "/x/prices.json")
            # nichts da: Rückfall auf <CONFIG>/prices.json, neue Suche erst nach 6 Stunden
            a.PRICES_FILE, a.FILES_ROOT = "", tempfile.mkdtemp()
            a._PRICES_FOUND.update(path="", checked=None)
            self.assertEqual(a.prices_path(now=1000), f"{a.CONFIG}/prices.json")
            os.makedirs(f"{a.FILES_ROOT}/s/nzblab-prices"); write(f"{a.FILES_ROOT}/s/nzblab-prices/prices.json", "{}")
            self.assertEqual(a.prices_path(now=2000), f"{a.CONFIG}/prices.json")
            self.assertEqual(a.prices_path(now=1000 + 6 * 3600), f"{a.FILES_ROOT}/s/nzblab-prices/prices.json")
        finally:
            os.environ.pop("NZBLAB_PRICES_SCAN_SHARES", None)
            a.PRICES_FILE, a.FILES_ROOT, a.CONFIG = old[0], old[1], old[3]
            a._PRICES_FOUND.clear(); a._PRICES_FOUND.update(old[2])


class Agent18Test(unittest.TestCase):
    """1.8.0: doppelte Dateien, Medien-Bestand, WireGuard."""

    def put(self, root, rel, data=b"x"):
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def test_doppelte_dateien(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "root")
            same = os.urandom(3 * 1024 * 1024)            # grösser als 2 MiB: erstes und letztes MiB zählen
            self.put(root, "Media/Filme/A/a.mkv", same)
            self.put(root, "Backup/a-kopie.mkv", same)
            other = bytearray(same)
            other[-1] ^= 0xFF                             # gleiche Grösse, anderes Ende
            self.put(root, "Media/Filme/B/b.mkv", bytes(other))
            self.put(root, "klein1.txt", b"abc")
            self.put(root, "klein2.txt", b"abc")          # unter min_mb: keine Kandidaten
            ix = a.FileIndex(os.path.join(d, "i.db"), root=root, exclude=set())
            ix.build()
            first = ix.duplicates(min_mb=1, limit=10)
            self.assertEqual(first["groups"], [])          # noch keine Prüfsummen
            self.assertEqual(first["pending"], 3)
            ix.hasher.join(10)
            run1 = ix.hasher
            r = ix.duplicates(min_mb=1, limit=10)
            self.assertFalse(r["running"])
            self.assertEqual(r["pending"], 0)
            self.assertEqual(r["checked_groups"], 1)
            self.assertEqual(len(r["groups"]), 1)
            self.assertEqual(sorted(f["path"] for f in r["groups"][0]["files"]), ["Backup/a-kopie.mkv", "Media/Filme/A/a.mkv"])
            self.assertEqual(r["wasted"], len(same))
            self.assertIs(ix.hasher, run1)                 # alles im Cache: kein zweiter Prüflauf
            # Höchstens 2 MiB pro Datei gelesen: Prüfsumme hängt nicht von der Mitte ab
            mid = bytearray(same)
            mid[len(same) // 2] ^= 0xFF
            self.put(root, "x.bin", bytes(mid))
            self.assertEqual(a.partial_hash(os.path.join(root, "x.bin"), len(same)),
                             a.partial_hash(os.path.join(root, "Backup/a-kopie.mkv"), len(same)))

    def test_bestand_und_neu(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "root")
            self.put(root, "Media/Filme/Babylon (1994) [imdbid-tt0105946]/Babylon (1994).mkv", b"x" * 10)
            self.put(root, "Media/Filme/Babylon (1994) [imdbid-tt0105946]/Babylon.de.srt", b"s")
            self.put(root, "Media/Serien/Test Serie (2001)/Season 1/Test Serie - S01E01.mkv", b"x" * 5)
            self.put(root, "Media/Serien/Test Serie (2001)/Season 1/Test Serie - S01E03.mkv", b"x" * 5)
            self.put(root, "Media/Serien/One Piece (1999)/One Piece - S01E001.mkv")
            self.put(root, "Media/Serien/One Piece (1999)/One Piece - S01E003.mkv")
            ix = a.FileIndex(os.path.join(d, "i.db"), root=root, exclude=set())
            ix.build()
            inv = ix.inventory()
            self.assertEqual(inv["previous"], 0)
            self.assertEqual(len(inv["movies"]), 1)
            m = inv["movies"][0]
            self.assertEqual((m["title"], m["year"], m["imdb"], m["files"], m["size"]), ("Babylon", 1994, "tt0105946", 1, 10))
            self.assertEqual(m["folder"], "Media/Filme/Babylon (1994) [imdbid-tt0105946]")
            self.assertFalse(m["new"])                      # erster Lauf: nichts ist «neu»
            series = {s["title"]: s for s in inv["series"]}
            t = series["Test Serie"]
            self.assertEqual((t["year"], t["episodes"], t["seasons"], t["gaps"]), (2001, 2, {"1": 2}, ["S01E02"]))
            self.assertFalse(t["mixed_numbering"])
            self.assertEqual(series["One Piece"]["gaps"], ["S01E002"])   # durchlaufende Nummern
            # Zweiter Lauf mit neuem Film und neuer Folge: «neu» vergleicht die letzten zwei Läufe
            self.put(root, "Media/Filme/Neu.Film.2020.1080p/Neu.Film.2020.1080p.mkv")
            self.put(root, "Media/Serien/Test Serie (2001)/Season 1/Test Serie - S01E02.mkv")
            time.sleep(1.1)                                  # anderer Zeitstempel für «last»
            ix.build()
            inv = ix.inventory()
            self.assertGreater(inv["previous"], 0)
            self.assertEqual(inv["new"]["movies"], ["Neu Film (2020)"])
            self.assertEqual(inv["new"]["episodes"], ["Test Serie – S01E02"])
            t = {s["title"]: s for s in inv["series"]}["Test Serie"]
            self.assertEqual((t["gaps"], t["new_episodes"]), ([], 1))
            self.assertFalse({m["title"]: m for m in inv["movies"]}["Babylon"]["new"])

    def test_folgen_erkennen(self):
        self.assertEqual(a.parse_episodes("show.s1e2.mkv"), [(1, 2, False)])
        self.assertEqual(a.parse_episodes("Show 2x05 Titel.mkv"), [(2, 5, False)])
        self.assertEqual(a.parse_episodes("Show S01E01E02.mkv"), [(1, 1, False), (1, 2, False)])
        self.assertEqual(a.parse_episodes("Film 1920x1080.mkv"), [])
        self.assertEqual(a.compact([2, 3, 4, 9], lambda n: f"S03E{n:02d}"), ["S03E02-S03E04", "S03E09"])

    PRIV = "cPrIvAtEkEyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    PSK = "pReShArEdAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    PUB_IF = "SeRvErPuBlIcAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    PUB1 = "HaNdYpUbLiCAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    PUB2 = "MaCpUbLiCkEyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="

    def test_wireguard_ohne_private_schluessel(self):
        now = 1_800_000_000
        dump = "\n".join([
            "\t".join(["wg0", self.PRIV, self.PUB_IF, "51820", "off"]),
            "\t".join(["wg0", self.PUB1, self.PSK, "203.0.113.5:40000", "10.8.0.2/32", str(now - 30), "1000", "2000", "off"]),
            "\t".join(["wg0", self.PUB2, "(none)", "(none)", "10.8.0.3/32", "0", "0", "0", "25"]),
        ]) + "\n"
        with tempfile.TemporaryDirectory() as conf:
            write(f"{conf}/wg0.conf", f"[Interface]\n#Heim\nPrivateKey={self.PRIV}\nListenPort=51820\n"
                                      f"[Peer]\n#Peer 1\nPublicKey={self.PUB1}\nPresharedKey={self.PSK}\nAllowedIPs=10.8.0.2\n"
                                      f"#Peer 2\n[Peer]\nPublicKey={self.PUB2}\nAllowedIPs=10.8.0.3\n")
            r = a.wireguard_status(run=lambda: (0, dump), conf_dir=conf, now=now)
        text = json.dumps(r)
        for secret in (self.PRIV, self.PSK, self.PUB1, self.PUB2, self.PUB_IF):
            self.assertNotIn(secret, text)
        self.assertEqual((r["available"], r["reason"]), (True, "ok"))
        wg0 = r["interfaces"][0]
        self.assertEqual((wg0["name"], wg0["listen_port"]), ("wg0", 51820))
        p1, p2 = wg0["peers"]
        self.assertEqual((p1["id"], p1["name"], p1["endpoint"], p1["rx"], p1["tx"], p1["online"]),
                         (self.PUB1[:8], "Peer 1", "203.0.113.5:40000", 1000, 2000, True))
        self.assertEqual((p2["name"], p2["endpoint"], p2["handshake"], p2["online"]), ("Peer 2", None, 0, False))
        self.assertEqual(set(p1), {"id", "name", "endpoint", "allowed_ips", "handshake", "rx", "tx", "online"})

    def test_wireguard_gruende(self):
        def missing():
            raise FileNotFoundError("wg")
        self.assertEqual(a.wireguard_status(run=missing)["reason"], "no_wg")
        self.assertEqual(a.wireguard_status(run=lambda: (1, ""))["reason"], "no_permission")
        self.assertEqual(a.wireguard_status(run=lambda: (0, ""))["reason"], "no_interfaces")

    def test_http_neue_pfade(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "root")
            self.put(root, "Media/Filme/X (2000)/x.mkv")
            ix = a.FileIndex(os.path.join(d, "i.db"), root=root, exclude=set())
            ix.build()
            srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(a.Store(":memory:"), lambda: {}, "geheim", index=ix))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"

            def get(path):
                req = urllib.request.Request(base + path, headers={"Authorization": "Bearer geheim"})
                return json.load(urllib.request.urlopen(req))
            try:
                with self.assertRaises(urllib.error.HTTPError) as e:
                    urllib.request.urlopen(base + "/api/inventory")
                self.assertEqual(e.exception.code, 401)
                self.assertEqual(get("/api/inventory")["movies"][0]["title"], "X")
                self.assertEqual(get("/api/files/duplicates?min_mb=100")["groups"], [])
                self.assertIn(get("/api/wireguard")["reason"], ("ok", "no_wg", "no_permission", "no_interfaces"))
                with self.assertRaises(urllib.error.HTTPError) as e:
                    get("/api/files/duplicates?min_mb=abc")
                self.assertEqual(e.exception.code, 400)
            finally:
                srv.shutdown()
                srv.server_close()



class CacheSharesTest(unittest.TestCase):
    """1.8.1: Grösse jeder Freigabe auf dem Cache."""

    def test_sizes_per_share(self):
        with tempfile.TemporaryDirectory() as d:
            for share, n in (("Dokumente", 3), ("system", 1)):
                os.makedirs(os.path.join(d, share, "sub"))
                for i in range(n):
                    with open(os.path.join(d, share, "sub", f"f{i}"), "wb") as f:
                        f.write(b"x" * 8192)
            r = a.CacheShares(roots=[d], ttl=0).get()
            self.assertTrue(r["available"])
            names = [x["name"] for x in r["shares"]]
            self.assertEqual(names[0], "Dokumente")
            self.assertEqual(r["shares"][0]["files"], 3)
            self.assertGreaterEqual(r["shares"][0]["bytes"], 3 * 8192)

    def test_missing_root(self):
        r = a.CacheShares(roots=["/nicht/da"], ttl=0).get()
        self.assertFalse(r["available"])
        self.assertEqual(r["shares"], [])

class AppdataSizesTest(unittest.TestCase):
    """1.8.2: Grösse jedes Container-Ordners unter appdata, im Hintergrund gemessen."""

    def test_sizes_per_container(self):
        with tempfile.TemporaryDirectory() as d:
            for name, n in (("plex", 4), ("sonarr", 1)):
                os.makedirs(os.path.join(d, name, "db"))
                for i in range(n):
                    with open(os.path.join(d, name, "db", f"f{i}"), "wb") as f:
                        f.write(b"x" * 8192)
            s = a.AppdataSizes(root=d, ttl=3600)
            r = s.get(wait=10)
            self.assertTrue(r["available"])
            self.assertFalse(r["measuring"])
            self.assertEqual([x["name"] for x in r["containers"]], ["plex", "sonarr"])
            self.assertEqual(r["containers"][0]["files"], 4)
            self.assertGreaterEqual(r["containers"][0]["bytes"], 4 * 8192)
            first = r["at"]
            self.assertEqual(s.get()["at"], first)          # innerhalb der Frist: kein neues Messen

    def test_missing_root(self):
        r = a.AppdataSizes(root="/nicht/da").get()
        self.assertFalse(r["available"])
        self.assertEqual(r["containers"], [])

    def test_endpoint(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "jellyfin"))
            with open(os.path.join(d, "jellyfin", "x"), "wb") as f:
                f.write(b"y" * 4096)
            old = a.APPDATA_SIZES
            a.APPDATA_SIZES = a.AppdataSizes(root=d)
            a.APPDATA_SIZES.get(wait=10)
            try:
                store = a.Store(os.path.join(d, "s.db"))
                srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(store, lambda: {}, "tok"))
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                self.addCleanup(srv.server_close)
                self.addCleanup(srv.shutdown)
                req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/api/appdata", headers={"Authorization": "Bearer tok"})
                body = json.loads(urllib.request.urlopen(req, timeout=5).read())
                srv.shutdown()
                self.assertEqual(body["containers"][0]["name"], "jellyfin")
            finally:
                a.APPDATA_SIZES = old


class PriceFetchTest(unittest.TestCase):
    """Eigene Preisabfrage (ab 1.10.0): Leser mit gespeicherten Beispielseiten (test_fixtures/), keine Netz-Anfragen."""
    FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_fixtures")

    def fx(self, name):
        with open(os.path.join(self.FIX, name), encoding="utf-8") as f:
            return f.read()

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.old = a.CONFIG, a.PRICES_FILE, a.HOST_SYS, os.environ.pop("PRICE_COUNTRY", None)
        a.CONFIG, a.PRICES_FILE, a.HOST_SYS = self.d, f"{self.d}/kein-tool.json", f"{self.d}/sys"
        # Ein NAS mit 28-TB-HDD, 3-TB-HDD, 2-TB-NVMe und einem USB-Stick (zu klein)
        for dev, tb, rot in (("sdb", 28e12, 1), ("sdc", 3e12, 1), ("nvme0n1", 2e12, 0), ("sda", 32e9, 1), ("loop0", 5e12, 0), ("md1p1", 28e12, 1)):
            write(f"{self.d}/sys/block/{dev}/size", str(int(tb // 512)))
            write(f"{self.d}/sys/block/{dev}/queue/rotational", str(rot))

    def tearDown(self):
        a.CONFIG, a.PRICES_FILE, a.HOST_SYS, env = self.old
        if env is not None:
            os.environ["PRICE_COUNTRY"] = env

    def test_platten_aus_sys_block(self):
        g = {x["key"]: x for x in a.local_disk_groups()}
        self.assertEqual(sorted(g), ["hdd28", "hdd3", "nvme2"])
        self.assertEqual(g["hdd28"]["disks"], ["sdb"])

    def test_quelle_nach_land(self):
        self.assertEqual(a.price_source("CH")["id"], "toppreise")
        self.assertEqual(a.price_source("DE")["base"], "https://geizhals.de")
        self.assertEqual(a.price_source("AT")["base"], "https://geizhals.at")
        us = a.price_source("US"); self.assertEqual((us["id"], us["locale"], us["currency"]), ("diskprices", "us", "USD"))
        self.assertEqual(a.price_source("GB")["locale"], "uk")
        self.assertEqual(a.price_source("JP")["locale"], "us")        # unbekannt: Amazon USA, als Ersatz markiert
        self.assertTrue(a.price_source("JP")["fallback"])
        self.assertIn("toppreise.ch/produktsuche?q=28TB+HDD+intern", a.price_search_url(a.price_source("CH"), 28, "hdd"))
        self.assertIn("geizhals.at/?fs=28TB&cat=hde7s", a.price_search_url(a.price_source("AT"), 28, "hdd"))

    def test_toppreise_leser(self):
        o = a.parse_toppreise(self.fx("toppreise_search.html"), 28)
        names = [x["name"] for x in o]
        self.assertEqual(len(o), 3)                                    # 20-TB-Karte fällt weg
        self.assertIn("SEAGATE Exos M, 28 TB (ST28000NM003K)", names)
        ex = next(x for x in o if "Exos" in x["name"])
        self.assertEqual((ex["price"], ex["per_tb"]), (1019.0, 36.39))
        self.assertTrue(ex["link"].startswith("https://www.toppreise.ch/preisvergleich/"))

    def test_geizhals_leser(self):
        o = a.parse_geizhals(self.fx("geizhals_list.html"), 28, "https://geizhals.de")
        self.assertEqual([x["price"] for x in o], [479.9, 399.0, 1029.0])
        self.assertEqual(o[0]["link"], "https://geizhals.de/seagate-exos-m-x28-28tb-st28000nm000c-a3200000.html")
        self.assertEqual(o[0]["shop"], "Geizhals (34 Angebote)")

    def test_diskprices_leser(self):
        rows = a.parse_diskprices(self.fx("diskprices_us.html"))
        self.assertEqual(len(rows), 6)
        hdd = a.diskprices_pick(rows, 28, "hdd")
        self.assertEqual([x["price"] for x in hdd], [369.99])          # gebraucht, recertified, extern fallen weg
        self.assertEqual(hdd[0]["link"], "https://www.amazon.com/dp/B0D1234567")
        self.assertEqual(a.diskprices_pick(rows, 2, "nvme")[0]["name"], "Samsung 990 PRO 2TB")

    def test_geld(self):
        for s, v in (("€ 1.029,00", 1029.0), ("$1,234.56", 1234.56), ("1'019.00", 1019.0), ("£99", 99.0), ("₹1,45,999", 145999.0), ("", None)):
            self.assertEqual(a.money(s), v, s)

    def test_gesperrt_und_pruefseite(self):
        self.assertTrue(a.page_blocked(403, self.fx("toppreise_blocked.html")))
        self.assertTrue(a.page_blocked(200, self.fx("geizhals_challenge.html")))
        self.assertFalse(a.page_blocked(200, self.fx("geizhals_list.html") * 20))

    def run_country(self, country, pages):
        calls = []

        def fake(url, lang):
            if not url.endswith("/robots.txt"):
                calls.append(url)
            for key, (status, name) in pages.items():
                if key in url:
                    return status, self.fx(name) if name else ""
            return 404, ""
        a.save_settings({"price_country": country})
        a.fetch_own_prices(country, fetch=fake, pause=0)
        return calls, {x["key"]: x for x in a.price_summary()["sizes"]}

    def test_ablauf_schweiz(self):
        calls, s = self.run_country("CH", {"28TB": (200, "toppreise_search.html"), "3TB": (403, "toppreise_blocked.html"), "2TB": (200, "geizhals_list.html")})
        self.assertEqual(len(calls), 3)                                # eine Anfrage pro Grösse
        self.assertEqual(s["hdd28"]["best"]["name"], "SEAGATE IronWolf Pro, 28 TB (ST28000NT000)")   # günstigster pro TB
        self.assertEqual(s["hdd28"]["best"]["currency"], "CHF")
        self.assertEqual(len(s["hdd28"]["history"]), 1)
        # Gesperrt: keine Zahl, aber Hinweis und Link für den Browser
        self.assertIsNone(s["hdd3"]["best"]); self.assertTrue(s["hdd3"]["unreadable"])
        self.assertTrue(s["hdd3"]["error"].startswith("Preise gerade nicht lesbar"))
        self.assertIn("toppreise.ch/produktsuche?q=3TB", s["hdd3"]["browser_url"])
        # Seite ohne Toppreise-Karten (anderes Layout): ebenfalls nicht lesbar, nicht «keine Angebote»
        self.assertTrue(s["nvme2"]["unreadable"])
        p = a.price_summary()
        self.assertEqual((p["country"], p["currency"], p["source"]), ("CH", "CHF", "Toppreise.ch"))
        self.assertTrue(p["available"])

    def test_ablauf_usa_eine_anfrage(self):
        calls, s = self.run_country("US", {"diskprices.com": (200, "diskprices_us.html")})
        self.assertEqual(len(calls), 1)                                # eine Seite für alle Grössen
        self.assertEqual(s["hdd28"]["best"]["chf"], 369.99)
        self.assertEqual(s["hdd28"]["best"]["shop"], "Amazon.com")
        self.assertEqual(s["hdd3"]["best"]["price"], 64.99)
        self.assertEqual(a.price_summary()["currency"], "USD")

    def test_robots(self):
        g = a.robots_rules(self.fx("robots_geizhals.txt"))
        self.assertFalse(a.robots_allows(g, "https://geizhals.de/?fs=28TB&cat=hde7s&sort=p"))
        self.assertFalse(a.robots_allows(g, "https://geizhals.de/?cat=hde7s&sort=p"))
        self.assertTrue(a.robots_allows(g, "https://geizhals.de/?cat=hde7s"))
        self.assertFalse(a.robots_allows(a.robots_rules(self.fx("robots_geizhals.txt"), "claudebot"), "https://geizhals.de/"))
        t = a.robots_rules(self.fx("robots_toppreise.txt"))
        self.assertTrue(a.robots_allows(t, a.price_search_url(a.price_source("CH"), 28, "hdd")))
        self.assertFalse(a.robots_allows(t, "https://www.toppreise.ch/ext_de/123"))
        self.assertTrue(a.robots_allows([], "https://diskprices.com/?locale=us"))

    def test_deutschland_geizhals_verboten_dann_amazon_de(self):
        calls, s = self.run_country("DE", {"geizhals.de/robots.txt": (200, "robots_geizhals.txt"), "diskprices.com/?locale=de": (200, "diskprices_us.html")})
        self.assertEqual(calls, ["https://diskprices.com/?locale=de&condition=new"])   # Geizhals-Suche nie abgefragt
        self.assertEqual(s["hdd28"]["best"]["shop"], "Amazon.de")
        self.assertTrue(s["hdd28"]["search_url"].startswith("https://geizhals.de/"))     # Browser-Link bleibt Geizhals
        self.assertEqual(a.price_summary()["source"], "Amazon.de (diskprices.com)")

    # ---- Plattenpreise P1: Quelle und Zeit, abgeschaltete Quellen, Werbelinks
    def test_p1_quelle_und_zeit_pro_angebot(self):
        calls, s = self.run_country("CH", {"28TB": (200, "toppreise_search.html")})
        b = s["hdd28"]
        self.assertEqual((b["source"], b["source_id"]), ("Toppreise.ch", "toppreise"))
        self.assertAlmostEqual(b["fetched_at"], time.time(), delta=30)
        self.assertFalse(b["search_only"]); self.assertFalse(b["no_alert"])
        p = a.price_summary()
        self.assertEqual([x["id"] for x in p["sources"]], ["toppreise"])
        self.assertEqual(p["sources"][0]["url"], "https://www.toppreise.ch")
        self.assertTrue(p["sources"][0]["allowed"]); self.assertFalse(p["search_only"])

    def test_p1_quelle_aus_kein_abruf_nur_suchlink(self):
        a.save_settings({"price_country": "CH", "price_sources_off": ["toppreise"]})
        def boom(url, lang):
            raise AssertionError("abgeschaltete Quelle darf nicht abgefragt werden: " + url)
        self.assertIsNone(a.fetch_own_prices("CH", fetch=boom, pause=0))
        p = a.price_summary()
        self.assertTrue(p["search_only"]); self.assertFalse(p["sources"][0]["allowed"])
        for x in p["sizes"]:
            self.assertIsNone(x["best"]); self.assertTrue(x["search_only"]); self.assertFalse(x["unreadable"])
            self.assertIn("toppreise.ch/produktsuche", x["search_url"]); self.assertFalse(x["cheap"])
        # auch eine frische externe prices.json ändert daran nichts
        write(f"{a.CONFIG}/prices.json", json.dumps({"updated": int(time.time()), "queries": {
            "hdd28": {"label": "28 TB", "tb": 28, "history": [], "best": {"name": "X", "chf": 900.0}}}}))
        a.PRICES_FILE = f"{a.CONFIG}/prices.json"
        self.assertTrue(all(x["best"] is None for x in a.price_summary()["sizes"]))
        # Wieder an: Zahlen kommen zurück
        a.save_settings({"price_sources_off": []})
        self.assertFalse(a.price_summary()["search_only"])

    def test_p1_amazon_quelle_ohne_meldung_und_ohne_werbelink(self):
        calls, s = self.run_country("US", {"diskprices.com": (200, "diskprices_us.html")})
        b = s["hdd28"]
        self.assertEqual(b["source"], "Amazon.com (diskprices.com)")
        self.assertTrue(b["no_alert"])
        a.save_settings({"price_alerts": {"hdd28": 1000}})              # weit über dem Preis: bei Toppreise wäre das «günstig»
        self.assertFalse({x["key"]: x for x in a.price_summary()["sizes"]}["hdd28"]["cheap"])
        self.assertNotIn("ad_link", b["best"])

    def test_p1_alte_datei_amazon_ersatz_ohne_meldung(self):
        # Datei ohne source_id (vor P1): Amazon.de als Ersatz bei DE erkennt man am Shop
        self.assertTrue(a.AMAZON_HOST.search("www.amazon.de"))
        calls, s = self.run_country("DE", {"geizhals.de/robots.txt": (200, "robots_geizhals.txt"), "diskprices.com/?locale=de": (200, "diskprices_us.html")})
        path = a.own_prices_path("DE"); d = None
        with open(path) as f:
            d = json.load(f)
        for q in d["queries"].values():
            if q.get("best"): q["best"].pop("source_id", None); q["best"].pop("source", None)
        wfile(path, "w", json.dumps(d))
        a.save_settings({"price_alerts": {"hdd28": 1000}})
        x = {y["key"]: y for y in a.price_summary()["sizes"]}["hdd28"]
        self.assertTrue(x["no_alert"]); self.assertFalse(x["cheap"])

    def test_p1_werbelink_aufbau(self):
        pub = lambda h: ["93.184.216.34"]                               # noqa: E731
        link = "https://www.galaxus.ch/de/s1/product/seagate-ironwolf-pro-28tb-123?x=1&y=2"
        # ohne Kennung: kein Werbelink
        self.assertEqual(a.affiliate_url(link, pub), "")
        self.assertFalse(a.ads_available())
        write(f"{a.CONFIG}/affiliate.json", json.dumps({"galaxus": {"id": "12345", "program": "98765"},
                                                          "awin": {"id": "777"}}))     # awin unvollständig (mid fehlt)
        self.assertTrue(a.ads_available())
        ad = a.affiliate_url(link, pub)
        self.assertTrue(ad.startswith("https://clk.tradedoubler.com/click?p=98765&a=12345&url=https%3A%2F%2Fwww.galaxus.ch"))
        self.assertIn("%3Fx%3D1%26y%3D2", ad)                          # Ziel vollständig kodiert, keine fremden Parameter
        self.assertEqual(a.affiliate_url("https://www.reichelt.de/x", pub), "")        # Awin ohne Händler-ID
        # Amazon nie, auch nicht mit Eintrag; andere Shops, http und private Ziele nie
        write(f"{a.CONFIG}/affiliate.json", json.dumps({"galaxus": {"id": "12345", "program": "98765"},
                                                          "amazon": {"id": "x-21", "program": "1"}}))
        for bad in ("https://www.amazon.com/dp/B0D1234567", "https://www.amazon.de/dp/B0D1", "https://amzn.to/abc",
                    "https://www.toppreise.ch/x", "http://www.galaxus.ch/x", "https://user:pw@" + "www.galaxus.ch/x"):
            self.assertEqual(a.affiliate_url(bad, pub), "", bad)
        self.assertEqual(a.affiliate_url(link, lambda h: ["192.168.1.5"]), "")        # Host zeigt ins Heimnetz
        # Ungültige Kennung (Sonderzeichen) wird nicht eingebaut
        write(f"{a.CONFIG}/affiliate.json", json.dumps({"galaxus": {"id": "1&evil=1", "program": "9"}}))
        self.assertEqual(a.affiliate_url(link, pub), "")
        # with_ad lässt den normalen Link unverändert
        write(f"{a.CONFIG}/affiliate.json", json.dumps({"galaxus": {"id": "12345", "program": "98765"}}))
        o = a.with_ad({"name": "X", "link": link}, pub)
        self.assertEqual(o["link"], link); self.assertIn("ad_link", o)
        self.assertNotIn("ad_link", a.with_ad({"name": "X", "link": "https://www.toppreise.ch/x"}, pub))

    def test_ablauf_deutschland_pruefseite(self):
        calls, s = self.run_country("DE", {"geizhals.de": (200, "geizhals_challenge.html")})
        self.assertEqual(len([c for c in calls if "geizhals" in c]), 0)   # Prüfseite statt robots.txt: vorsichtshalber nicht abfragen
        self.assertTrue(all(x["unreadable"] and x["best"] is None for x in s.values()))
        self.assertTrue(s["hdd28"]["browser_url"].startswith("https://geizhals.de/?fs=28TB"))

    def test_land_per_api(self):
        store = a.Store(f"{self.d}/h.db")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(store, lambda: {}, "geheim"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_address[1]}"

        def post(body):
            r = urllib.request.Request(base + "/api/config", data=json.dumps(body).encode(), method="POST",
                                       headers={"Authorization": "Bearer geheim", "Content-Type": "application/json"})
            try:
                return 200, json.load(urllib.request.urlopen(r))
            except urllib.error.HTTPError as e:
                return e.code, json.load(e)
        try:
            self.assertEqual(post({"price_country": "de", "price_country_if_unset": True})[1]["country"], "DE")
            self.assertEqual(post({"price_country": "US", "price_country_if_unset": True})[1]["country"], "DE")  # schon gesetzt
            self.assertEqual(post({"price_country": "US"})[1]["source"], "Amazon.com (diskprices.com)")
            self.assertEqual(post({"price_country": "USA"})[0], 400)
            self.assertNotIn("ntfy_url", a.settings())                 # Land allein ändert ntfy nicht
            p = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/prices", headers={"Authorization": "Bearer geheim"})))
            self.assertEqual((p["country"], p["currency"]), ("US", "USD"))
        finally:
            srv.shutdown()

    def test_ohne_land_nichts(self):
        p = a.price_summary()
        self.assertFalse(p["available"]); self.assertFalse(p["country_set"])
        self.assertTrue(any(c["code"] == "US" for c in p["countries"]))

    def test_land_gewaehlt_vor_erstem_lauf(self):
        a.save_settings({"price_country": "AT"})
        s = {x["key"]: x for x in a.price_summary()["sizes"]}
        self.assertTrue(s["hdd28"]["pending"]); self.assertIsNone(s["hdd28"]["best"])
        self.assertIn("geizhals.at", s["hdd28"]["search_url"])

    def test_frische_tool_datei_hat_vorrang_in_ch(self):
        write(a.PRICES_FILE, json.dumps({"updated": int(time.time()), "source": "Toppreise.ch, Geizhals, Amazon (diskprices.com)",
                                         "queries": {"hdd28": {"label": "28 TB", "tb": 28, "history": [], "best": {"name": "X", "chf": 1.0, "per_tb": 0.1}}}}))
        a.save_settings({"price_country": "CH"})
        p = a.price_summary()
        self.assertEqual(p["source"], "Toppreise.ch, Geizhals, Amazon (diskprices.com)")
        self.assertEqual([x["key"] for x in p["sizes"]], ["hdd28"])
        a.save_settings({"price_country": "US"})                      # anderes Land: eigene Abfrage
        self.assertIn("diskprices", a.price_summary()["source"])

    def test_preisdatei_ohne_queries(self):
        # Kaputte oder alte Datei ohne «queries»: kein KeyError, weder beim Abfragen noch für die App
        a.save_settings({"price_country": "US"})
        write(a.own_prices_path("US"), json.dumps({"updated": 1}))
        p = a.price_summary()
        self.assertTrue(p["available"])
        write(a.own_prices_path("US"), json.dumps({"queries": None}))
        self.assertTrue(a.price_summary()["available"])
        write(a.own_prices_path("US"), json.dumps([1, 2]))
        self.assertTrue(a.price_summary()["available"])
        a.fetch_own_prices("US", fetch=lambda url, lang: (503, ""), pause=0)
        with open(a.own_prices_path("US")) as f:
            self.assertIn("queries", json.load(f))

    def test_robots_pruefseite_eigene_meldung(self):
        cache = {}
        why = a._robots_check("https://geizhals.de/?fs=28TB", lambda url, lang: (200, self.fx("geizhals_challenge.html")), cache)
        self.assertIn("Prüfseite", why)
        self.assertNotIn("erlaubt keine", why)
        self.assertIn("nicht erreichbar", a._robots_check("https://x.example/", lambda url, lang: (503, ""), {}))
        self.assertIsNone(a._robots_check("https://y.example/a", lambda url, lang: (404, ""), {}))

    def test_preisfaden_endet_bei_stop(self):
        stop = threading.Event()
        t = threading.Thread(target=a.run_prices, args=(stop, lambda *x: None), daemon=True)
        old = a.price_country
        a.price_country = lambda: ""
        try:
            t.start()
            time.sleep(0.3)
            stop.set()
            t.join(8)
            self.assertFalse(t.is_alive())
        finally:
            a.price_country = old


def vpd89(model, serial="SERIAL-GEHEIM-123"):
    """ATA-Informationsseite (VPD 89h) wie im Kernel: IDENTIFY ab Byte 60, Wörter je zwei Bytes vertauscht."""
    ident = bytearray(512)

    def put(word, text, n):
        raw = text.ljust(n * 2).encode()
        for i in range(0, n * 2, 2):
            ident[word * 2 + i], ident[word * 2 + i + 1] = raw[i + 1], raw[i]
    put(10, serial, 10)
    put(27, model, 20)
    return bytes([0, 0x89, 0x02, 0x38]) + bytes(56) + bytes(ident)


class DiskModelPriceTest(unittest.TestCase):
    """Ab 1.12.0: Preis des eigenen Plattenmodells (aus sysfs), nicht «günstigste Platte gleicher Grösse»."""
    FIX = PriceFetchTest.FIX
    fx = PriceFetchTest.fx

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.old = a.CONFIG, a.PRICES_FILE, a.HOST_SYS, os.environ.pop("PRICE_COUNTRY", None)
        # wie im Container: /host/sys statt /sys
        a.CONFIG, a.PRICES_FILE, a.HOST_SYS = self.d, f"{self.d}/kein-tool.json", f"{self.d}/host/sys"
        sysd = a.HOST_SYS

        def disk(dev, size, rot, model=None, vpd=None, vendor="ATA"):
            write(f"{sysd}/block/{dev}/size", str(int(size // 512)))
            write(f"{sysd}/block/{dev}/queue/rotational", str(rot))
            if model is not None:
                write(f"{sysd}/block/{dev}/device/model", model)
                write(f"{sysd}/block/{dev}/device/vendor", vendor)
            if vpd is not None:
                with open(f"{sysd}/block/{dev}/device/vpd_pg89", "wb") as f:
                    f.write(vpd)
        # IronWolf Pro 28 TB: device/model nur 16 Zeichen, der volle Name steht in VPD 89h
        disk("sdc", 28e12, 1, "ST28000NT000-4AB", vpd89("ST28000NT000-4AB103"))
        disk("sdd", 4e12, 1, "WDC WD40EFPX-68C")                        # zwei WD Red Plus 4 TB
        disk("sde", 4e12, 1, "WDC WD40EFPX-68C")
        disk("sdf", 8e12, 1, "HX8000Q", vendor="ACME")                  # unbekanntes Modell
        disk("nvme0n1", 2e12, 0)                                         # NVMe: Modell nur unter class/nvme
        write(f"{sysd}/class/nvme/nvme0/model", "Samsung SSD 990 PRO 2TB                 ")
        self.pages = {"q=ST28000NT000": "toppreise_product_ST28000NT000.html", "q=28TB+HDD+intern": "toppreise_28tb.html",
                      "q=WD40EFPX": "toppreise_wd40efpx.html", "q=4TB+HDD+intern": "toppreise_4tb.html",
                      "q=Samsung+990+PRO+2TB": "toppreise_990pro_2tb.html", "q=2TB+NVMe+SSD+M.2": "toppreise_2tb_nvme.html",
                      "q=ACME+HX8000Q": "toppreise_no_hits.html", "q=8TB+HDD+intern": "toppreise_8tb.html",
                      "q=Seagate+IronWolf+Pro+28TB": "toppreise_ironwolfpro_28tb.html"}

    def tearDown(self):
        a.CONFIG, a.PRICES_FILE, a.HOST_SYS, env = self.old
        if env is not None:
            os.environ["PRICE_COUNTRY"] = env

    def run_ch(self, pages=None):
        calls = []

        def fake(url, lang):
            if url.endswith("/robots.txt"):
                return 404, ""
            calls.append(url)
            for key, name in (pages or self.pages).items():
                if key in url:
                    return 200, self.fx(name)
            return 404, ""
        a.save_settings({"price_country": "CH"})
        a.fetch_own_prices("CH", fetch=fake, pause=0)
        return calls, {x["key"]: x for x in a.price_summary()["sizes"]}

    def test_modelle_erkennen(self):
        g = {x["key"]: x for x in a.local_disk_groups()}
        self.assertEqual(sorted(g), ["hdd28", "hdd4", "hdd8", "nvme2"])
        self.assertEqual(g["hdd28"]["model"]["part"], "ST28000NT000")
        self.assertEqual(g["hdd28"]["label"], "Seagate IronWolf Pro 28 TB")
        self.assertEqual(g["hdd28"]["model"]["warranty_years"], 5)
        self.assertEqual(g["hdd4"]["disks"], ["sdd", "sde"])            # zwei gleiche Platten → ein Ziel
        self.assertEqual((g["hdd4"]["model"]["series"], g["hdd4"]["model"]["warranty_years"]), ("redplus", 3))
        self.assertEqual(g["nvme2"]["label"], "Samsung 990 PRO 2 TB")
        self.assertEqual(g["hdd8"]["model"]["series"], "")
        self.assertEqual(g["hdd8"]["model"]["part"], "ACME HX8000Q")     # unbekannt: Suche nach dem Namen selbst
        # Seriennummer aus VPD 89h wird nie gelesen oder weitergegeben
        self.assertNotIn("GEHEIM", json.dumps(a.local_disk_groups()))
        # gleiche Erkennung mit /sys (ohne /host)
        self.assertEqual(sorted(x["key"] for x in a.local_disk_groups(a.HOST_SYS)), sorted(g))

    def test_teilenummern(self):
        cases = {"ST4000VN006-3CW104": ("ironwolf", 3), "ST16000NE000-2RW103": ("ironwolfpro", 5), "ST20000NM007D-3DJ103": ("exos", 5),
                 "ST3000DM001-9YN166": ("barracuda", 2), "ST8000VE001-3EM101": ("skyhawkai", None), "ST4000VX016-3CV104": ("skyhawk", None),
                 "WDC WD40EFAX-68JH4N1": ("red", None), "WDC WD40EFZX-68AWUN0": ("redplus", 3), "WDC WD201KFGX-68BKJN0": ("redpro", 5),
                 "WDC WD4003FFBX-68MU3N0": ("redpro", 5), "WDC WD43PURZ-74BWPY0": ("purple", None), "WDC WUH722020BLE6L4": ("ultrastar", 5),
                 "TOSHIBA HDWG480": ("n300", 3), "TOSHIBA HDWR480": ("x300", None), "TOSHIBA HDWT140": ("s300", None),
                 "TOSHIBA MG09ACA18TE": ("toshibamg", 5), "WD Red SN700 1000GB": ("sn700", None), "CT2000P3PSSD8": ("crucialp3plus", None)}
        for raw, (series, warranty) in cases.items():
            m = a.model_info(raw, 4)
            self.assertEqual((m["series"], m["warranty_years"]), (series, warranty), raw)
        self.assertEqual(a.model_info("WDC WD30EZRX-00MMMB0", 3)["part"], "WD30EZRX")
        self.assertIsNone(a.model_info("", 4))

    def test_eigenes_modell_statt_exos(self):
        calls, s = self.run_ch()
        iw = s["hdd28"]
        self.assertEqual(iw["model"], "Seagate IronWolf Pro 28 TB")
        self.assertEqual((iw["part"], iw["series"], iw["warranty_years"]), ("ST28000NT000", "ironwolfpro", 5))
        self.assertEqual(iw["best"]["chf"], 955.0)                      # Produktseite der genauen Teilenummer
        self.assertIn("ST28000NT000", iw["best"]["name"])
        self.assertNotIn("Exos", iw["best"]["name"])
        self.assertEqual((iw["match"], iw["match_label"]), ("exact", "exakt"))
        # Die Exos ist billiger, erscheint aber nur als Alternative mit eigenem Modellnamen
        self.assertEqual(iw["alternative"]["chf"], 889.0)
        self.assertEqual(iw["alternative"]["model"], "Seagate Exos M 28 TB")
        self.assertTrue(all("Exos" not in o["name"] for o in iw["offers"]))
        self.assertEqual([h["chf"] for h in iw["history"]], [955.0])
        # Red Plus: genaue Teilenummer, nicht der SMR-Red und nicht WD40EFZX
        rp = s["hdd4"]
        self.assertEqual((rp["best"]["chf"], rp["match"], rp["disks"]), (109.0, "exact", ["sdd", "sde"]))
        self.assertEqual(rp["alternative"]["model"], "Seagate IronWolf 4 TB")
        # 990 PRO: Serie + Grösse bestimmen das Produkt, Heatsink-Version zählt nicht
        nv = s["nvme2"]
        self.assertEqual((nv["best"]["chf"], nv["match"]), (179.0, "exact"))
        self.assertEqual(nv["alternative"]["chf"], 119.0)
        # unbekanntes Modell: Suche nach dem Namen, nichts gefunden → kein Preis, aber die Alternative
        un = s["hdd8"]
        self.assertIsNone(un["best"])
        self.assertIn("nirgends", un["error"])
        self.assertEqual(un["alternative"]["chf"], 179.0)
        self.assertIn("toppreise.ch/produktsuche?q=ACME+HX8000Q", un["browser_url"])
        # Höflich: jede Suche höchstens einmal pro Lauf
        self.assertEqual(len(calls), len(set(calls)))
        self.assertNotIn("GEHEIM", json.dumps(a.price_summary()))
        with open(a.own_prices_path("CH")) as f:
            self.assertNotIn("GEHEIM", f.read())

    def test_rueckfall_auf_serie_nie_exos(self):
        pages = dict(self.pages)
        pages["q=ST28000NT000"] = "toppreise_no_hits.html"
        calls, s = self.run_ch(pages)
        iw = s["hdd28"]
        self.assertIn("https://www.toppreise.ch/produktsuche?q=Seagate+IronWolf+Pro+28TB&o=preis_pro_einheit", calls)
        self.assertEqual((iw["best"]["chf"], iw["match"], iw["match_label"]), (969.0, "series", "gleiche Serie"))
        self.assertIn("ST28000NT001", iw["best"]["name"])
        self.assertEqual(iw["alternative"]["chf"], 889.0)
        self.assertIn("q=ST28000NT000", iw["search_url"])                # Browser-Link: genaue Teilenummer

    def test_eigenes_modell_gesperrt(self):
        pages = dict(self.pages)
        del pages["q=ST28000NT000"]
        calls, s = self.run_ch(dict(pages, **{"q=ST28000NT000": "toppreise_blocked.html"}))
        iw = s["hdd28"]
        self.assertIsNone(iw["best"]); self.assertTrue(iw["unreadable"])
        self.assertTrue(iw["error"].startswith("Preise gerade nicht lesbar"))
        self.assertEqual(iw["alternative"]["chf"], 889.0)
        self.assertNotIn("https://www.toppreise.ch/produktsuche?q=Seagate+IronWolf+Pro+28TB&o=preis_pro_einheit", calls)

    def test_alte_preisdatei(self):
        days = [time.strftime("%Y-%m-%d", time.localtime(time.time() - i * 86400)) for i in range(9, 0, -1)]
        write(a.own_prices_path("CH"), json.dumps({"updated": 1, "source": "Toppreise.ch", "queries": {
            "hdd28": {"label": "28 TB Festplatte", "tb": 28, "kind": "hdd", "disks": ["sdc"],
                      "history": [{"d": x, "chf": 900.0, "per_tb": 32.1, "name": "SEAGATE Exos M, 28 TB"} for x in days],
                      "best": {"name": "SEAGATE Exos M, 28 TB (ST28000NM003K)", "chf": 899.0, "price": 899.0, "per_tb": 32.1, "link": ""}},
            "hdd3": {"label": "3 TB Festplatte", "tb": 3, "history": [], "best": {"name": "WD Blue 3TB", "chf": 60.0}}}}))
        a.save_settings({"price_country": "CH", "price_alerts": {"hdd28": 1000}})
        s = {x["key"]: x for x in a.price_summary()["sizes"]}
        self.assertNotIn("hdd3", s)                                       # Platte steckt nicht mehr im NAS
        iw = s["hdd28"]
        self.assertIsNone(iw["best"]); self.assertTrue(iw["pending"]); self.assertFalse(iw["cheap"])
        self.assertEqual(iw["alternative"]["model"], "Seagate Exos M 28 TB")
        self.assertEqual(iw["history"], [])
        calls, s = self.run_ch()
        with open(a.own_prices_path("CH")) as f:
            e = json.load(f)["queries"]["hdd28"]
        self.assertEqual(e["mode"], "model")
        self.assertEqual(len(e["alt_history"]), 10)                      # alter Verlauf + heute
        self.assertEqual([h["chf"] for h in e["history"]], [955.0])
        iw = s["hdd28"]
        self.assertTrue(iw["cheap"]); self.assertIn("Grenze", iw["reason"])   # Grenze gilt für den eigenen Preis
        self.assertEqual(iw["best"]["chf"], 955.0)

    def test_externe_liste_mit_eigenem_modell(self):
        write(a.PRICES_FILE, json.dumps({"updated": int(time.time()), "source": "Toppreise.ch, Geizhals, Amazon (diskprices.com)", "queries": {
            "hdd28": {"label": "28 TB Festplatte", "tb": 28, "history": [{"d": "2026-10-29", "chf": 1019.0}],
                      "best": {"name": "SEAGATE Exos M, 28 TB (ST28000NM003K)", "chf": 889.0, "per_tb": 31.75, "link": "x"},
                      "shops": [{"shop": "digitec", "chf": 889.0, "link": "x"}],
                      "models_now": [{"model": "ST28000NT000", "name": "SEAGATE IronWolf Pro NAS HDD + Rescue, 28 TB (ST28000NT000)",
                                      "chf": 954.9, "per_tb": 34.1, "link": "y"}],
                      "model_history": {"ST28000NT000": [{"d": "2026-10-29", "chf": 960.0}, {"d": "2026-10-30", "chf": 954.9}]}},
            "nvme2": {"label": "2 TB NVMe-SSD", "tb": 2, "history": [], "best": {"name": "KIOXIA Exceria, 2 TB", "chf": 218.25, "per_tb": 109.1},
                      "models_now": [{"model": "Samsung 990 PRO", "name": "SAMSUNG 990 PRO, 2 TB", "chf": 346.0, "per_tb": 173.0, "link": ""}]},
            "hdd4": {"label": "4 TB Festplatte", "tb": 4, "history": [], "best": {"name": "Seagate IronWolf 4TB", "chf": 95.0, "per_tb": 23.75},
                     "models_now": [{"model": "WD40EFPX", "chf": None, "name": "nicht mehr im Handel", "link": ""}]}}}))
        a.save_settings({"price_country": "CH"})
        s = {x["key"]: x for x in a.price_summary()["sizes"]}
        iw = s["hdd28"]
        self.assertEqual((iw["best"]["chf"], iw["match"], iw["model"]), (954.9, "exact", "Seagate IronWolf Pro 28 TB"))
        self.assertEqual(iw["alternative"]["model"], "Seagate Exos M 28 TB")
        self.assertEqual(iw["shops"], [])                                  # Shops gehörten zur Exos
        self.assertEqual([h["chf"] for h in iw["history"]], [960.0, 954.9])
        self.assertEqual((s["nvme2"]["best"]["chf"], s["nvme2"]["alternative"]["chf"]), (346.0, 218.25))
        self.assertIsNone(s["hdd4"]["best"]); self.assertIn("nicht mehr im Handel", s["hdd4"]["error"])
        self.assertEqual(s["hdd4"]["alternative"]["chf"], 95.0)


class InstallTest(unittest.TestCase):
    """Installation für andere (eigenes Image): Token beim ersten Start einmal im Log, Datei nur für den Besitzer,
    Wechsel auf PUID/PGID, Synology-Ordner auslassen."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.old = a.CONFIG, os.environ.pop("NZBLAB_AGENT_TOKEN", None), os.environ.pop("PUID", None), os.environ.pop("PGID", None)
        a.CONFIG = self.d

    def tearDown(self):
        a.CONFIG = self.old[0]
        for k, v in zip(("NZBLAB_AGENT_TOKEN", "PUID", "PGID"), self.old[1:]):
            if v is not None:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)

    def test_token_einmal_im_log(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            t1 = a.token()
        self.assertIn(f"NZBLab-Agent Token: {t1}", out.getvalue())
        self.assertGreaterEqual(len(t1), 32)
        self.assertEqual(os.stat(f"{self.d}/token.txt").st_mode & 0o777, 0o600)
        out2 = io.StringIO()
        with contextlib.redirect_stdout(out2):
            t2 = a.token()
        self.assertEqual(t1, t2)
        self.assertNotIn(t1, out2.getvalue())       # zweiter Start: Token nicht nochmals im Log
        os.environ["NZBLAB_AGENT_TOKEN"] = "vorgegeben-" + "x" * 24
        self.assertEqual(a.token(), "vorgegeben-" + "x" * 24)

    def test_ohne_puid_bleibt_alles(self):
        self.assertIsNone(a.drop_privileges())
        os.environ["PUID"] = "0"
        self.assertIsNone(a.drop_privileges())
        os.environ["PUID"] = "abc"
        self.assertIsNone(a.drop_privileges())

    @unittest.skipUnless(hasattr(os, "fork") and os.geteuid() == 0, "nur als root prüfbar")
    def test_wechsel_auf_puid(self):
        write(f"{self.d}/token.txt", "x")
        write(f"{self.d}/crashes/1.json", "{}")
        os.environ["PUID"], os.environ["PGID"] = "65534", "65534"
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                who = a.drop_privileges()
                ok = who == (65534, 65534) and os.getuid() == 65534 and os.getgid() == 65534
                with open(f"{self.d}/neu.txt", "w") as f:       # /config bleibt schreibbar
                    f.write("ok")
                a.Store(f"{self.d}/history.db")                 # Verlauf (SQLite) lässt sich als Benutzer anlegen
                os.write(w, b"1" if ok else b"0")
            except Exception as e:
                os.write(w, repr(e).encode())
            os._exit(0)
        os.close(w)
        os.waitpid(pid, 0)
        self.assertEqual(os.read(r, 200), b"1")
        for f in ("token.txt", "crashes", "crashes/1.json", "neu.txt", "history.db"):
            self.assertEqual(os.stat(f"{self.d}/{f}").st_uid, 65534, f)

    def test_synology_ordner_ausgelassen(self):
        root = f"{self.d}/share"
        write(f"{root}/Filme/A (2020)/a.mkv", "x")
        write(f"{root}/Filme/A (2020)/@eaDir/a.mkv/SYNOVIDEO_THUMB.jpg", "x")
        write(f"{root}/#recycle/alt.mkv", "x")
        idx = a.FileIndex(f"{self.d}/files.db", root=root, exclude=set())
        idx.build()
        names = {r["name"] for r in idx.search("a", 50)} | {r["name"] for r in idx.search("alt", 50)}
        self.assertIn("a.mkv", names)
        self.assertNotIn("alt.mkv", names)
        self.assertNotIn("SYNOVIDEO_THUMB.jpg", {r["name"] for r in idx.search("SYNO", 50)})
        # Muster für Systemordner auf der obersten Ebene (Synology: @appstore, @docker …)
        self.assertTrue(a.top_excluded("@appstore", {"@*", "docker"}))
        self.assertTrue(a.top_excluded("docker", {"@*", "docker"}))
        self.assertFalse(a.top_excluded("Filme", {"@*", "docker"}))
        self.assertFalse(a.top_excluded("x@y", {"@*"}))


class Chaos28Test(unittest.TestCase):
    """Regressionen aus dem Chaos-Test vom 28.10.2026."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        root = os.path.join(self.dir, "root")
        for p in ("Downloads/a_b%c.txt", "Downloads/abxc.txt", "Media/Filme/X/x.mkv"):
            os.makedirs(os.path.dirname(os.path.join(root, p)), exist_ok=True)
            with open(os.path.join(root, p), "wb") as f:
                f.write(b"x" * 10)
        self.ix = a.FileIndex(os.path.join(self.dir, "i.db"), root=root, exclude=set())
        self.ix.build()
        self.crashes = a.CrashStore(os.path.join(self.dir, "crashes"))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(a.Store(":memory:"), lambda: {}, "geheim",
                                                                          index=self.ix, crashes=self.crashes))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def call(self, method, path, body=None):
        r = urllib.request.Request(self.base + path, data=body, method=method,
                                   headers={"Authorization": "Bearer geheim", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_handler_hat_lese_timeout(self):
        import socket
        self.assertEqual(a.make_handler(None, None, "x").timeout, 10)
        # Content-Length grösser als der Körper: der Agent schliesst nach dem Timeout, statt ewig zu warten
        H = a.make_handler(a.Store(":memory:"), lambda: {}, "geheim", crashes=self.crashes)
        H.timeout = 1
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            s = socket.create_connection(("127.0.0.1", srv.server_address[1]), timeout=5)
            s.sendall(b"POST /api/crash HTTP/1.1\r\nAuthorization: Bearer geheim\r\nContent-Length: 5000\r\n\r\n{\"trace\":")
            t0 = time.time()
            self.assertEqual(s.recv(100), b"")          # Verbindung zu, keine Antwort, kein Hänger
            self.assertLess(time.time() - t0, 4)
            s.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_absturz_mit_ersatzzeichen_und_tiefer_verschachtelung(self):
        st, _ = self.call("POST", "/api/crash", '{"trace": "x\\ud800y", "version": "\\udfff"}'.encode())
        self.assertEqual(st, 200)
        st, got = self.call("GET", "/api/crashes")
        self.assertEqual(st, 200)
        self.assertTrue(got["crashes"][0]["trace"].startswith("x"))
        st, _ = self.call("POST", "/api/crash", b'{"a":' * 5000 + b"1" + b"}" * 5000)
        self.assertEqual(st, 400)
        st, _ = self.call("POST", "/api/config", b"[" * 3000 + b"]" * 3000)
        self.assertEqual(st, 400)
        self.assertEqual([f for f in os.listdir(self.crashes.dir) if f.endswith(".tmp")], [])
        # Schreibfehler: keine halbe .tmp-Datei zurücklassen
        with patch.object(a.json, "dump", side_effect=OSError("voll")):
            with self.assertRaises(OSError):
                self.crashes.add({"trace": "x"})
        self.assertEqual([f for f in os.listdir(self.crashes.dir) if f.endswith(".tmp")], [])

    def test_config_ohne_bekannten_schluessel_loescht_ntfy_nicht(self):
        with patch.object(a, "save_settings") as save:
            for body in (b"{}", b'{"foo": 1}', b'{"price_country_if_unset": true}'):
                st, _ = self.call("POST", "/api/config", body)
                self.assertEqual(st, 400, body)
            save.assert_not_called()
            st, _ = self.call("POST", "/api/config", b'{"ntfy_url": ""}')   # bewusst leeren geht weiter
            self.assertEqual(st, 200)
            save.assert_called_once_with({"ntfy_url": ""})
            st, _ = self.call("POST", "/api/config", b'{"price_alerts": {"8": true}}')   # true ist kein Betrag
            self.assertEqual(st, 400)

    def test_cleanup_riesige_tage_und_suche_mit_platzhaltern(self):
        for d in ("99999999999999999999999", "-99999999999999999999", "0"):
            st, got = self.call("GET", "/api/files/cleanup?days=" + d)
            self.assertEqual(st, 200, d)
            self.assertTrue(all(0 <= f["old_days"] <= 36500 for f in got["folders"]))
        self.assertEqual(self.ix.cleanup(10 ** 30)[0]["old_days"], 36500)
        names = lambda q: sorted(r["name"] for r in self.ix.search(q))
        self.assertEqual(names("%"), ["a_b%c.txt"])
        self.assertEqual(names("_"), ["a_b%c.txt"])
        self.assertEqual(names("a_b"), ["a_b%c.txt"])                      # «_» nicht als beliebiges Zeichen
        self.assertEqual(names("abxc"), ["abxc.txt"])
        self.assertEqual(names("\\"), [])


# Auszüge aus echten /proc/self/mountinfo (Unraid 7, docker.img als btrfs auf /dev/loop2)
MI_HEAD = ("133 77 0:59 /btrfs/subvolumes/a3caea23f7a5f43192b94003e4e9c53482ab3d60eb2fd9a6fbb2e525c29729aa / rw,noatime - btrfs /dev/loop2 rw,ssd,subvolid=1564\n"
           "135 133 0:74 / /proc rw,nosuid,nodev,noexec,relatime - proc proc rw\n"
           "138 133 0:22 / /host/sys ro,nosuid,nodev,noexec,relatime - sysfs sysfs rw\n"
           "145 133 0:59 /containers/5c56b599ffab222718d98790bf5b915fd34657849ae858161a7658820576843a/hostname /etc/hostname rw,noatime - btrfs /dev/loop2 rw\n")
MI_BIND = MI_HEAD + "143 133 0:58 /appdata/nzblab-agent /config rw,nosuid,nodev,noatime - fuse.shfs shfs rw,user_id=0,group_id=0\n"
MI_ANON = MI_HEAD + ("150 133 0:59 /volumes/0b6f3c2a8d1e4f5a6b7c8d9e0f1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a/_data /config rw,noatime - "
                     "btrfs /dev/loop2 rw\n")
MI_NAMED = MI_HEAD + "150 133 0:59 /volumes/nzblab-config/_data /config rw,noatime - btrfs /dev/loop2 rw\n"
MI_TMPFS = MI_HEAD + "151 133 0:120 / /config rw,relatime - tmpfs tmpfs rw,size=65536k\n"
MI_RO = MI_HEAD + "143 133 0:58 /appdata/nzblab-agent /config ro,nosuid,nodev,noatime - fuse.shfs shfs rw\n"
MI_PARENT = MI_HEAD + "160 133 0:58 /appdata /data rw,noatime - fuse.shfs shfs rw\n"
MI_SPACE = MI_HEAD + "161 133 0:58 /appdata/mein\\040agent /mein\\040ordner rw,noatime - fuse.shfs shfs rw\n"


class ConfigPersistTest(unittest.TestCase):
    """Ab 1.13.0: Token ändert sich nie mehr von selbst; Warnung, wenn /config nicht auf dem NAS liegt."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.old = a.CONFIG, os.environ.pop("NZBLAB_AGENT_TOKEN", None), dict(a.CONFIG_STATE)
        a.CONFIG = self.d

    def tearDown(self):
        a.CONFIG = self.old[0]
        if self.old[1] is not None:
            os.environ["NZBLAB_AGENT_TOKEN"] = self.old[1]
        else:
            os.environ.pop("NZBLAB_AGENT_TOKEN", None)
        a.CONFIG_STATE.clear(); a.CONFIG_STATE.update(self.old[2])
        a.TOKEN_STATE.update(error="", source="")

    def mount(self, text, path="/config"):
        f = os.path.join(self.d, "mountinfo")
        write(f, text)
        return a.config_mount(path, f)

    def quiet(self, fn, *args):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            r = fn(*args)
        return r, out.getvalue()

    def test_mountinfo_bind_mount_bleibt(self):
        m = self.mount(MI_BIND)
        self.assertEqual((m["persistent"], m["mount"], m["reason"]), (True, "/config", "none"))
        self.assertEqual(a.config_warnings(m), [])
        # Elternordner als eigener Mount (CONFIG_DIR=/data/nzblab-agent) zählt auch, «/» nicht
        self.assertTrue(self.mount(MI_PARENT, "/data/nzblab-agent")["persistent"])
        self.assertTrue(self.mount(MI_NAMED)["persistent"])                      # benannter Volume überlebt Neuerstellen
        self.assertTrue(self.mount(MI_SPACE, "/mein ordner/x")["persistent"])    # \040 = Leerzeichen

    def test_mountinfo_nicht_bleibend(self):
        for text, reason in ((MI_HEAD, "root"), (MI_ANON, "anonymous"), (MI_TMPFS, "tmpfs"), (MI_RO, "ro")):
            m = self.mount(text)
            self.assertEqual((m["persistent"], m["reason"]), (False, reason), reason)
        # /data allein ist kein Mount von /database (nur ganze Ordnernamen)
        self.assertFalse(self.mount(MI_PARENT, "/database")["persistent"])
        # Kein Linux / nicht lesbar: unbekannt, keine Warnung
        m = a.config_mount("/config", os.path.join(self.d, "fehlt"))
        self.assertIsNone(m["persistent"])
        self.assertEqual(a.config_warnings(m), [])

    def test_warnung_mit_loesung(self):
        w = a.config_warnings(self.mount(MI_HEAD), "new")
        self.assertEqual(len(w), 1)
        self.assertEqual(w[0]["code"], "config_not_persistent")
        for k in ("de", "en"):
            self.assertIn("/mnt/user/appdata/nzblab-agent", w[0][k])
            self.assertIn("nzblab-agent", w[0][k])
        self.assertIn("Lesen/Schreiben", w[0]["de"])
        self.assertIn("Read/Write", w[0]["en"])
        self.assertIn("neuen Token", w[0]["de"])
        self.assertIn("Variable NZBLAB_AGENT_TOKEN", a.config_warnings(self.mount(MI_HEAD), "env")[0]["de"])
        a.CONFIG_STATE.update(self.mount(MI_HEAD))
        shown, log = self.quiet(a.announce_config)
        self.assertTrue(shown)
        self.assertIn("ACHTUNG: /config bleibt nicht erhalten", log)
        self.assertIn("WARNING: /config is not persistent", log)
        self.assertGreater(log.count("\n"), 5)
        a.CONFIG_STATE.update(self.mount(MI_BIND))
        self.assertEqual(self.quiet(a.announce_config), (False, ""))

    def test_token_bleibt_ueber_zwei_starts(self):
        t1, log1 = self.quiet(a.token)
        self.assertIn(t1, log1)
        self.assertEqual(a.TOKEN_STATE["source"], "new")
        t2, log2 = self.quiet(a.token)
        self.assertEqual(t1, t2)
        self.assertEqual(a.TOKEN_STATE["source"], "file")
        self.assertNotIn(t1, log2)
        with open(f"{self.d}/token.txt") as f:
            self.assertEqual(f.read(), t1)

    def test_leere_oder_kaputte_datei_nie_ueberschrieben(self):
        for content in (b"", b"  \n", b"\x00\x01\xff\xfe", b"zeile1\nzeile2", b"x" * 5000):
            with open(f"{self.d}/token.txt", "wb") as f:
                f.write(content)
            t, log = self.quiet(a.token)
            self.assertEqual(t, "", content)
            self.assertIn("FEHLER: Token nicht nutzbar", log)
            self.assertIn("keinen neuen Token", a.TOKEN_STATE["error"])
            with open(f"{self.d}/token.txt", "rb") as f:
                self.assertEqual(f.read(), content)                 # unangetastet

    @unittest.skipUnless(hasattr(os, "fork") and os.geteuid() == 0, "nur als root prüfbar")
    def test_unlesbare_datei_nie_ueberschrieben(self):
        write(f"{self.d}/token.txt", "alter-token-" + "a" * 24)
        os.chmod(f"{self.d}/token.txt", 0o000)
        os.chmod(self.d, 0o777)
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.setgid(65534); os.setuid(65534)
                import contextlib
                import io
                with contextlib.redirect_stdout(io.StringIO()):
                    t = a.token()
                os.write(w, (repr(t) + "|" + a.TOKEN_STATE["error"]).encode())
            except Exception as e:
                os.write(w, repr(e).encode())
            os._exit(0)
        os.close(w)
        os.waitpid(pid, 0)
        res = os.read(r, 2000).decode()
        self.assertTrue(res.startswith("''|"), res)
        self.assertIn("nicht lesbar", res)
        os.chmod(f"{self.d}/token.txt", 0o600)
        with open(f"{self.d}/token.txt") as f:
            self.assertEqual(f.read(), "alter-token-" + "a" * 24)

    def test_verzeichnis_statt_datei(self):
        os.makedirs(f"{self.d}/token.txt")
        t, _ = self.quiet(a.token)
        self.assertEqual(t, "")
        self.assertTrue(os.path.isdir(f"{self.d}/token.txt"))

    def test_variable_gewinnt(self):
        write(f"{self.d}/token.txt", "aus-datei")
        os.environ["NZBLAB_AGENT_TOKEN"] = "  aus-variable-" + "v" * 20 + " "
        self.assertEqual(a.token(), "aus-variable-" + "v" * 20)
        self.assertEqual(a.TOKEN_STATE["source"], "env")
        # auch bei leerer Datei: Variable gilt, Datei bleibt, kein Fehler
        write(f"{self.d}/token.txt", "")
        self.assertEqual(a.token(), "aus-variable-" + "v" * 20)
        self.assertEqual(a.TOKEN_STATE["error"], "")
        self.assertFalse(os.path.getsize(f"{self.d}/token.txt"))

    def test_http_ping_info_und_503(self):
        a.CONFIG_STATE.update(self.mount(MI_HEAD))
        a.TOKEN_STATE.update(source="file", error="")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(a.Store(":memory:"), lambda: {}, "geheim"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            ping = json.load(urllib.request.urlopen(base + "/api/ping"))
            self.assertEqual(set(ping), {"ok", "config_persistent", "api_level", "sampling_ok"})   # ohne Token keine Version (ab 1.19.0)
            self.assertIs(ping["config_persistent"], False)
            info = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/info", headers={"Authorization": "Bearer geheim"})))
            self.assertIs(info["config_persistent"], False)
            self.assertEqual(info["warnings"][0]["code"], "config_not_persistent")
            self.assertEqual(info["token_source"], "file")
            a.CONFIG_STATE.update(self.mount(MI_BIND))
            self.assertIs(json.load(urllib.request.urlopen(base + "/api/ping"))["config_persistent"], True)
            info = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/info", headers={"Authorization": "Bearer geheim"})))
            self.assertEqual(info["warnings"], [])
        finally:
            srv.shutdown()
            srv.server_close()
        # Kein Token geladen: nie «Bearer » mit leerem Token annehmen, sondern 503 mit Grund
        a.TOKEN_STATE["error"] = "/config/token.txt ist leer."
        srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(a.Store(":memory:"), lambda: {}, ""))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            self.assertTrue(json.load(urllib.request.urlopen(base + "/api/ping"))["ok"])
            for path, hdr in (("/api/info", "Bearer "), ("/api/now", ""), ("/api/hello?nonce=" + "0" * 32, "")):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    urllib.request.urlopen(urllib.request.Request(base + path, headers={"Authorization": hdr}))
                self.assertEqual(e.exception.code, 503, path)
                body = json.load(e.exception)                  # ab 1.19.0 auch von 127.0.0.1 nur der Code
                self.assertNotIn("token_error_detail", body)
                self.assertNotIn("token.txt", json.dumps(body))
                self.assertTrue(body["token_error"])
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(urllib.request.Request(base + "/api/config", data=b"{}", headers={"Authorization": "Bearer "}))
            self.assertEqual(e.exception.code, 503)
        finally:
            srv.shutdown()
            srv.server_close()


class Precompute113Test(unittest.TestCase):
    """Ab 1.13.0: Bestand und Duplikate rechnet der Agent nach dem Index-Lauf im Hintergrund; eine Anfrage wartet nie lange."""

    def put(self, root, rel, data=b"x"):
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def index(self, d):
        root = os.path.join(d, "root")
        self.put(root, "Media/Filme/X (2000)/x.mkv", b"x" * 10)
        self.put(root, "Media/Serien/S (2001)/S - S01E01.mkv", b"x" * 5)
        return a.FileIndex(os.path.join(d, "i.db"), root=root, exclude=set())

    def test_nach_dem_index_fertig_ohne_neu_rechnen(self):
        with tempfile.TemporaryDirectory() as d:
            ix = self.index(d)
            ix.build()                                       # rechnet Bestand und Kandidaten gleich mit
            with patch.object(ix, "_inventory_compute", side_effect=AssertionError("Anfrage darf nicht rechnen")), \
                    patch.object(ix, "_dup_compute", side_effect=AssertionError("Anfrage darf nicht rechnen")):
                inv = ix.inventory()
                dup = ix.duplicates(min_mb=100)
            self.assertFalse(inv["building"])
            self.assertGreater(inv["computed_at"], 0)
            self.assertEqual([m["title"] for m in inv["movies"]], ["X"])
            self.assertEqual(set(inv) - {"building", "computed_at"}, {"last", "previous", "movies", "series", "new", "roots"})
            self.assertFalse(dup["building"])
            self.assertEqual(dup["groups"], [])
            for k in ("last", "running", "groups", "wasted", "checked_groups", "candidate_groups", "pending", "min_mb", "error"):
                self.assertIn(k, dup)

    def test_ohne_ergebnis_sofort_building_dann_fertig(self):
        with tempfile.TemporaryDirectory() as d:
            ix = self.index(d)
            with patch.object(ix, "precompute"):
                ix.build()                                   # Neustart-Fall: Index da, aber noch nichts gerechnet
            go = threading.Event()
            real = ix._inventory_compute

            def slow():
                go.wait(10)
                return real()
            with patch.object(a, "CALC_WAIT", 0.2), patch.object(ix, "_inventory_compute", side_effect=slow):
                t0 = time.time()
                r = ix.inventory()
                self.assertLess(time.time() - t0, 2)
                self.assertTrue(r["building"])
                self.assertEqual((r["movies"], r["series"]), ([], []))
                self.assertGreater(r["last"], 0)
                self.assertEqual(r["status"]["files"], 2)
                self.assertTrue(ix.calculating("inventory"))
                # Rechnet der Hintergrund, bleibt der Index frei: die Suche antwortet sofort
                self.assertTrue(ix.search("x (2000)"))
                ix.inventory()                               # zweite Anfrage startet keinen zweiten Rechen-Thread
                go.set()
                ix._calc["inventory"].join(5)
            r = ix.inventory()
            self.assertFalse(r["building"])
            self.assertEqual([m["title"] for m in r["movies"]], ["X"])

    def test_duplikate_building_und_kleinere_stufe(self):
        with tempfile.TemporaryDirectory() as d:
            ix = self.index(d)
            with patch.object(ix, "precompute"):
                ix.build()
            go = threading.Event()
            real = ix._dup_compute
            with patch.object(a, "CALC_WAIT", 0.1), patch.object(ix, "_dup_compute", side_effect=lambda m: (go.wait(10), real(m))[1]):
                r = ix.duplicates(min_mb=100)
                self.assertTrue(r["building"])
                self.assertTrue(r["running"])                # ältere Apps fragen dann alle 5 Sekunden nach
                self.assertEqual((r["groups"], r["min_mb"]), ([], 100))
                go.set()
                ix._calc["dup"].join(5)
            self.assertFalse(ix.duplicates(min_mb=500)["building"])     # 100-MB-Kandidaten gelten auch für 500 MB
            self.assertEqual(ix._cached("dup")["value"]["min_size"], 100 * 1024 * 1024)

    def test_rechenfehler_wird_gemeldet_und_nicht_bei_jeder_abfrage_neu_gerechnet(self):
        with tempfile.TemporaryDirectory() as d:
            ix = self.index(d)
            with patch.object(ix, "precompute"):
                ix.build()
            calls = []

            def boom(*_):
                calls.append(1)
                raise RuntimeError("kaputt")
            with patch.object(ix, "_inventory_compute", side_effect=boom), patch.object(ix, "_dup_compute", side_effect=boom):
                with self.assertRaises(a.CalcError) as e:
                    ix.inventory()
                self.assertIn("kaputt", str(e.exception))
                self.assertIn("Bestandsliste", str(e.exception))
                for _ in range(3):                            # weitere Abfragen: Fehler aus dem Speicher, kein neuer Rechen-Thread
                    with self.assertRaises(a.CalcError):
                        ix.inventory()
                self.assertEqual(len(calls), 1)
                with self.assertRaises(a.CalcError) as e2:
                    ix.duplicates(min_mb=100)
                self.assertIn("Duplikat", str(e2.exception))
                with self.assertRaises(a.CalcError):
                    ix.duplicates(min_mb=100)
                self.assertEqual(len(calls), 2)
                # Nach CALC_RETRY wird neu versucht
                with patch.object(a, "CALC_RETRY", 0.3):
                    time.sleep(0.4)
                    with self.assertRaises(a.CalcError):
                        ix.inventory()
                self.assertEqual(len(calls), 3)
            # Nächster Index-Lauf rechnet wieder (diesmal erfolgreich)
            ix.build()
            r = ix.inventory()
            self.assertFalse(r["building"])
            self.assertEqual([m["title"] for m in r["movies"]], ["X"])
            self.assertFalse(ix.duplicates(min_mb=100)["building"])

    def test_rechenfehler_als_http_500(self):
        with tempfile.TemporaryDirectory() as d:
            ix = self.index(d)
            with patch.object(ix, "precompute"):
                ix.build()
            srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(a.Store(":memory:"), lambda: {}, "geheim", index=ix))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                with patch.object(ix, "_inventory_compute", side_effect=RuntimeError("Speicher voll")), \
                        patch.object(ix, "_dup_compute", side_effect=RuntimeError("Speicher voll")):
                    for path in ("/api/inventory", "/api/files/duplicates"):
                        req = urllib.request.Request(base + path, headers={"Authorization": "Bearer geheim"})
                        with self.assertRaises(urllib.error.HTTPError) as e:
                            urllib.request.urlopen(req, timeout=10)
                        self.assertEqual(e.exception.code, 500)
                        body = json.load(e.exception)
                        self.assertTrue(body["calc_failed"])
                        self.assertIn("Speicher voll", body["error"])
                        self.assertNotIn("CalcError", body["error"])
            finally:
                srv.shutdown()
                srv.server_close()

    def test_kaputte_einstellungen_werden_aufgehoben(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as d, patch.object(a, "CONFIG", d):
            for broken in ('{"ntfy_url": "https://ntfy.example/x", ', "[1, 2]"):
                write(f"{d}/settings.json", broken)
                self.assertEqual(a.settings(), {})
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    a.save_settings({"price_country": "CH"})
                kept = [f for f in os.listdir(d) if f.startswith("settings.json.broken-")]
                self.assertEqual(len(kept), 1, kept)
                with open(os.path.join(d, kept[0])) as f:
                    self.assertEqual(f.read(), broken)
                self.assertIn("beschädigt", out.getvalue())
                self.assertEqual(a.settings(), {"price_country": "CH"})
                os.remove(os.path.join(d, kept[0]))
            # Gültige Datei: nichts aufheben, Werte bleiben
            a.save_settings({"agent_id": "a" * 32})
            self.assertEqual(a.settings(), {"price_country": "CH", "agent_id": "a" * 32})
            self.assertFalse([f for f in os.listdir(d) if ".broken-" in f])



class LinuxHostTest(unittest.TestCase):
    """1.14.0: Linux-Server (Debian, Ubuntu) mit nachgebautem /host/proc, /host/sys, os-release und /host/fs."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.proc, self.sys = f"{self.dir}/proc", f"{self.dir}/sys"
        self.osr = f"{self.dir}/os-release"
        self.fs = f"{self.dir}/fs"
        p, s = self.proc, self.sys
        write(self.osr, 'PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nNAME="Debian GNU/Linux"\nVERSION_ID="13"\n'
                        'VERSION="13 (trixie)"\nID=debian\n# Kommentar\nkaputt\n')
        write(f"{p}/sys/kernel/hostname", "debianvm")
        write(f"{p}/sys/kernel/osrelease", "6.12.38+deb13-amd64")
        write(f"{p}/uptime", "93784.51 180000.00")
        write(f"{p}/loadavg", "0.52 0.41 0.30 1/321 4242")
        write(f"{p}/meminfo", "MemTotal: 8000000 kB\nMemFree: 1000000 kB\nMemAvailable: 6000000 kB\nCached: 2000000 kB\n"
                              "SwapTotal: 1000000 kB\nSwapFree: 750000 kB\n")
        write(f"{p}/cpuinfo", "".join(f"processor\t: {i}\nmodel name\t: Intel(R) Core(TM) i5-8500T CPU @ 2.10GHz\n"
                                      f"physical id\t: 0\ncore id\t\t: {i // 2}\n\n" for i in range(4)))
        # Routing und eigene Adressen: 192.168.1.50 auf eth0, Docker-Brücke wird ausgeblendet
        write(f"{p}/1/net/route", "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
                                  "eth0\t00000000\t0101A8C0\t0003\t0\t0\t0\t00000000\n"
                                  "eth0\t0001A8C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\n"
                                  "docker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\n")
        write(f"{p}/1/net/fib_trie", "Main:\n  +-- 0.0.0.0/0 3 0 5\n     |-- 192.168.1.50\n        /32 host LOCAL\n"
                                     "     |-- 172.17.0.1\n        /32 host LOCAL\n     |-- 127.0.0.1\n        /32 host LOCAL\n")
        for n, mac, st, sp in (("eth0", "52:54:00:12:34:56", "up", "1000"), ("lo", "00:00:00:00:00:00", "unknown", ""),
                               ("docker0", "02:42:ac:11:00:01", "up", ""), ("veth1a2b", "aa:bb:cc:dd:ee:ff", "up", "10000")):
            write(f"{s}/class/net/{n}/address", mac)
            write(f"{s}/class/net/{n}/operstate", st)
            if sp:
                write(f"{s}/class/net/{n}/speed", sp)
        # Platten: SATA-HDD mit Temperatur (drivetemp), NVMe, loop wird ausgelassen
        write(f"{s}/block/sda/size", str(4_000_000_000_000 // 512))
        write(f"{s}/block/sda/queue/rotational", "1")
        write(f"{s}/block/sda/device/model", "WDC WD40EFPX-68C")
        write(f"{s}/block/sda/device/vendor", "ATA")
        write(f"{s}/block/sda/device/hwmon/hwmon3/temp1_input", "38000")
        write(f"{s}/block/nvme0n1/size", str(500_000_000_000 // 512))
        write(f"{s}/block/nvme0n1/queue/rotational", "0")
        write(f"{s}/block/nvme0n1/device/model", "Samsung SSD 980 500GB")
        write(f"{s}/block/loop0/size", "1000")
        write(f"{s}/class/block/sda1/size", str(3_999_000_000_000 // 512))
        write(f"{s}/class/block/nvme0n1p2/size", str(480_000_000_000 // 512))
        write(f"{s}/class/block/dm-0/size", str(100_000_000_000 // 512))
        write(f"{s}/class/block/dm-0/dm/name", "vg-home")
        os.makedirs(f"{self.fs}/data")
        self.data_dev = a._dev_of(f"{self.fs}/data")
        write(f"{p}/1/mountinfo",
              "22 1 259:2 / / rw,relatime shared:1 - ext4 /dev/nvme0n1p2 rw\n"
              "23 22 0:21 / /proc rw - proc proc rw\n"
              "24 22 0:22 / /sys rw - sysfs sysfs rw\n"
              "25 22 0:23 / /run rw - tmpfs tmpfs rw\n"
              f"30 22 {self.data_dev} / /srv rw,noatime shared:5 - ext4 /dev/sda1 rw\n"
              "31 22 253:0 / /home\\040daten rw - xfs /dev/mapper/vg-home rw\n"
              "32 22 259:1 / /boot/efi rw - vfat /dev/nvme0n1p1 rw\n"
              "33 22 0:50 / /var/lib/docker/overlay2/abc/merged rw - overlay overlay rw\n"
              f"34 30 {self.data_dev} /backup /mnt/backup rw - ext4 /dev/sda1 rw\n")

    def test_host_info(self):
        h = a.host_info(self.proc, self.sys, self.osr, now=100000)
        self.assertEqual(h["hostname"], "debianvm")
        self.assertEqual(h["os"]["pretty"], "Debian GNU/Linux 13 (trixie)")
        self.assertEqual(h["os"]["version"], "13 (trixie)")
        self.assertEqual(h["os"]["id"], "debian")
        self.assertEqual(h["kernel"], "6.12.38+deb13-amd64")
        self.assertEqual(h["uptime_s"], 93784)
        self.assertEqual(h["boot_time"], 100000 - 93784)
        self.assertEqual(h["cpu"], {"model": "Intel(R) Core(TM) i5-8500T CPU @ 2.10GHz", "threads": 4, "cores": 2})
        self.assertEqual(h["load"], [0.52, 0.41, 0.30])
        self.assertEqual(h["mem"]["total"], 8000000 * 1024)
        self.assertEqual(h["mem"]["used"], 2000000 * 1024)
        self.assertEqual(h["mem"]["swap_used"], 250000 * 1024)
        self.assertEqual([n["name"] for n in h["net"]], ["eth0"])
        self.assertEqual(h["net"][0]["ips"], ["192.168.1.50"])
        self.assertEqual(h["net"][0]["speed_mbit"], 1000)
        self.assertEqual(h["net"][0]["mac"], "52:54:00:12:34:56")

    def test_ohne_os_release_und_ohne_host_ordner(self):
        """Fehlt alles (kein /host-Ordner eingebunden), kommt trotzdem eine Antwort, nie das os-release des Containers."""
        h = a.host_info(f"{self.dir}/leer", f"{self.dir}/leer", f"{self.dir}/fehlt")
        self.assertFalse(h["os"]["available"])
        self.assertEqual(h["os"]["name"], "")
        self.assertIsNone(h["uptime_s"])
        self.assertEqual(h["net"], [])
        self.assertEqual(a.parse_os_release('A="x\\"y"\nb=klein\nLANG=' + "z" * 500)["A"], 'x"y')

    def test_dateisysteme(self):
        r = a.filesystems(self.proc, self.sys, self.fs, f"{self.dir}/kein-docker")
        mounts = {f["mount"]: f for f in r["filesystems"]}
        # Pseudo-Dateisysteme, /proc, /sys, /run, Docker-Overlays und /boot/efi nicht; Bind-Mount von /dev/sda1 nur einmal
        self.assertEqual(sorted(mounts), ["/", "/home daten", "/srv"])
        self.assertEqual(r["mounts_from"], "host")
        # Nur der ausdrücklich eingebundene Ordner (/host/fs/data → /srv) hat eine Belegung
        srv = mounts["/srv"]
        self.assertTrue(srv["measured"])
        self.assertEqual(srv["label"], "data")
        self.assertGreater(srv["size"], 0)
        self.assertIsNotNone(srv["free"])
        root = mounts["/"]
        self.assertFalse(root["measured"])
        self.assertIsNone(root["used"])
        self.assertEqual(root["size"], 480_000_000_000 // 512 * 512)
        self.assertEqual(mounts["/home daten"]["size"], 100_000_000_000 // 512 * 512)   # /dev/mapper → dm-0
        self.assertEqual(mounts["/home daten"]["fstype"], "xfs")
        disks = {d["dev"]: d for d in r["disks"]}
        self.assertEqual(sorted(disks), ["nvme0n1", "sda"])
        self.assertEqual(disks["sda"]["model"], "WDC WD40EFPX-68C")
        self.assertTrue(disks["sda"]["rotational"])
        self.assertEqual(disks["sda"]["temp"], 38)
        self.assertEqual(disks["nvme0n1"]["kind"], "nvme")
        self.assertIsNone(disks["nvme0n1"]["temp"])
        self.assertEqual(r["measured"], ["data"])

    def test_ohne_host_mountinfo(self):
        """Ohne /host/proc: nur die eingebundenen Ordner, nie die Einhängepunkte des Containers (/config, /host/sys …)."""
        r = a.filesystems(f"{self.dir}/leer", self.sys, self.fs, f"{self.dir}/kein-docker")
        self.assertEqual(r["mounts_from"], "container")
        self.assertEqual([f["label"] for f in r["filesystems"]], ["data"])
        self.assertTrue(all(f["measured"] for f in r["filesystems"]))
        self.assertFalse(any(f["mount"] in ("/config", "/proc", "/") for f in r["filesystems"]))

    def test_http_endpunkte_mit_token(self):
        store = a.Store(":memory:")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(store, lambda: {"cpu": 1.0}, "geheim"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            for path in ("/api/host", "/api/filesystems"):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    urllib.request.urlopen(base + path)
                self.assertEqual(e.exception.code, 401, path)
            with patch.object(a, "HOST_PROC", self.proc), patch.object(a, "HOST_SYS", self.sys), \
                    patch.object(a, "HOST_OS_RELEASE", self.osr), patch.object(a, "HOST_FS", self.fs):
                auth = {"Authorization": "Bearer geheim"}
                h = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/host", headers=auth)))
                self.assertEqual(h["hostname"], "debianvm")
                f = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/filesystems", headers=auth)))
                self.assertIn("/srv", [x["mount"] for x in f["filesystems"]])
                info = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/info", headers=auth)))
                self.assertTrue(info["host_os"])
                self.assertEqual(info["host_fs"], ["data"])
            # Fehler beim Lesen: 500 mit Text, der Agent läuft weiter
            a._HOST_CACHE.clear()
            with patch.object(a, "host_info", side_effect=RuntimeError("kaputt")):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    urllib.request.urlopen(urllib.request.Request(base + "/api/host", headers={"Authorization": "Bearer geheim"}))
                self.assertEqual(e.exception.code, 500)
            self.assertTrue(json.load(urllib.request.urlopen(base + "/api/ping"))["ok"])
        finally:
            srv.shutdown()


class LinuxLastTest(unittest.TestCase):
    """Review 04.11.2026: /api/host und /api/filesystems zwischengespeichert, hängende Mounts blockieren nicht."""

    def test_zwischenspeicher(self):
        a._HOST_CACHE.clear()
        calls = []
        fn = lambda: calls.append(1) or {"n": len(calls)}
        self.assertEqual(a.cached("x", fn, ttl=30), {"n": 1})
        self.assertEqual(a.cached("x", fn, ttl=30), {"n": 1})
        self.assertEqual(len(calls), 1)
        self.assertEqual(a.cached("x", fn, ttl=0), {"n": 2})
        # Andere Host-Pfade (z. B. Test mit anderem Baum): eigener Eintrag
        with patch.object(a, "HOST_FS", "/anders"):
            self.assertEqual(a.cached("x", fn, ttl=30), {"n": 3})
        # Gleichzeitige Anfragen rechnen nur einmal
        a._HOST_CACHE.clear()
        slow_calls = []

        def slow():
            slow_calls.append(1)
            time.sleep(0.3)
            return {"ok": True}
        ts = [threading.Thread(target=lambda: a.cached("y", slow, ttl=30)) for _ in range(5)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(slow_calls), 1)

    def test_haengender_mount(self):
        d = tempfile.mkdtemp()
        os.makedirs(f"{d}/fs/nfs")
        os.makedirs(f"{d}/fs/ok")
        real = os.statvfs
        gate = threading.Event()

        def fake(path):
            if path.endswith("/nfs"):
                gate.wait(5)            # hängt wie ein weggefallener NFS-Mount
            return real(path)
        try:
            with patch.object(a.os, "statvfs", side_effect=fake), patch.object(a, "STATVFS_TIMEOUT", 0.3):
                t0 = time.time()
                r = a.filesystems(f"{d}/leer", f"{d}/leer", f"{d}/fs", f"{d}/kein-docker")
                self.assertLess(time.time() - t0, 2.5)
                by = {f["label"]: f for f in r["filesystems"]}
                self.assertTrue(by["nfs"].get("timeout"))
                self.assertFalse(by["nfs"]["measured"])
                self.assertTrue(by["ok"]["measured"])
                # Zweiter Aufruf, solange der alte Faden hängt: sofort, ohne neuen Faden
                t0 = time.time()
                self.assertEqual(a._statvfs(f"{d}/fs/nfs"), {"timeout": True})
                self.assertLess(time.time() - t0, 0.2)
        finally:
            gate.set()


FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_fixtures")


def fixture(name):
    with open(os.path.join(FIX, name)) as f:
        return f.read()


class Agent115Test(unittest.TestCase):
    """1.15.0: Neustarts, Plattentemperaturen, Netz, SMART, Backups, RAID, Logs, Token-Bremse, Grössenlimit, Gesundheit."""

    def setUp(self):
        self.d = tempfile.mkdtemp()

    # --- Neustarts
    def test_neustarts_erkennen(self):
        st = a.Store(":memory:")
        t0 = 1_760_000_000
        self.assertTrue(st.note_boot(t0, 100, now=t0 + 100))            # erster Start: neu, Vorlaufzeit unbekannt
        self.assertFalse(st.note_boot(t0 + 1, 3700, now=t0 + 3700))     # NTP stellt die Uhr um 1 s: derselbe Start
        self.assertFalse(st.note_boot(t0, 7300, now=t0 + 7300))         # nur der Container neu gestartet
        self.assertTrue(st.note_boot(t0 + 8000, 60, now=t0 + 8060))     # Betriebszeit kleiner → Neustart
        # Agent war während des Neustarts gestoppt und die neue Betriebszeit ist schon grösser: trotzdem erkannt
        self.assertTrue(st.note_boot(t0 + 90000, 9000, now=t0 + 99000))
        b = st.boots(0)
        self.assertEqual([x["boot_time"] for x in b], [t0 + 90000, t0 + 8000, t0])
        self.assertEqual(b[1]["previous_uptime_s"], 7300)
        self.assertEqual(b[0]["previous_uptime_s"], 60)
        self.assertIsNone(b[2]["previous_uptime_s"])
        self.assertEqual({x["planned"] for x in b}, {"unknown"})

    def test_boot_aus_proc_und_endpunkt(self):
        write(f"{self.d}/proc/uptime", "3600.55 7000.00\n")
        write(f"{self.d}/proc/stat", "cpu  1 2 3 4\nbtime 1760000000\n")
        self.assertEqual(a.boot_now(f"{self.d}/proc"), (1760000000, 3600))
        st = a.Store(":memory:")
        self.assertTrue(a.check_boot(st, f"{self.d}/proc", now=1760003600))
        self.assertFalse(a.check_boot(st, f"{self.d}/proc", now=1760003660))
        srv = Server115(st)
        try:
            code, body, _ = srv.get("/api/boots?days=36500")
            self.assertEqual(code, 200)
            self.assertEqual(body["boots"][0]["boot_time"], 1760000000)
            code, info, _ = srv.get("/api/info")
            for k in ("api_level", "features", "last_boot", "boots_7d", "sampling_ok"):
                self.assertIn(k, info)
            self.assertEqual(info["api_level"], 19)
            self.assertIn("boots", info["features"])
            self.assertNotIn("smart", info["features"])
            self.assertNotIn("logs", info["features"])
            self.assertEqual(srv.get("/api/boots?days=x")[0], 400)
        finally:
            srv.close()

    # --- Plattentemperaturen: Aufbewahrung und Verdichtung
    def test_plattentemperaturen_pro_geraet(self):
        sysd = f"{self.d}/sys"
        write(f"{sysd}/block/sda/device/hwmon/hwmon3/temp1_input", "35000")
        write(f"{sysd}/block/sda/device/model", "ST16000NT001")
        write(f"{sysd}/block/nvme0n1/device/hwmon2/temp1_input", "41850")
        write(f"{sysd}/block/sdb/size", "1")           # ohne Temperatur (schläft): kommt aus SMART, falls bekannt
        os.makedirs(f"{sysd}/block/loop0", exist_ok=True)
        smart = {"/dev/sdb": {"device_name": "sdb", "temp": 31, "standby": False}}
        self.assertEqual(a.disk_temps(sysd, smart, proc=f"{self.d}/keine-proc"), {"sda": 35, "nvme0n1": 42, "sdb": 31})
        st = a.Store(":memory:")
        a.record_disk_temps(st, sysd, now=1_760_000_000, proc=f"{self.d}/keine-proc")
        self.assertEqual(st.latest_series("disk:")["sda"]["v"], 35)

    def test_reihen_verdichtet_nach_zwei_tagen(self):
        st = a.Store(":memory:")
        h0 = 1_760_000_000 // 86400 * 86400
        for i in range(40 * 24 * 12):                  # 40 Tage alle 5 Minuten
            t = h0 + i * 300
            st.add_series(t, {"disk:sda": 30 + (i % 12), "disk:sdb": None})
        now = h0 + 40 * 86400
        raw = st.series("disk:", 0, "raw")["sda"]
        self.assertGreaterEqual(raw[0][0], now - 2 * 86400 - 300)      # Rohwerte nur 2 Tage
        self.assertLessEqual(len(raw), 2 * 24 * 12 + 1)
        hourly = st.series("disk:", now - 35 * 86400, "hour")["sda"]
        self.assertGreaterEqual(len(hourly), 35 * 24 - 1)              # ≥ 35 Tage Stundenwerte
        self.assertEqual(hourly[0][1:], [35.5, 41.0])                 # Mittel, Höchstwert
        daily = st.series("disk:", now - 35 * 86400, "day")["sda"]
        self.assertTrue(34 <= len(daily) <= 36, len(daily))
        self.assertNotIn("sdb", st.series("disk:", 0, "raw"))
        r = a.disktemps_reply(st, 35, None, sys_root=self.d, now=now)
        self.assertEqual(r["res"], "day")
        self.assertEqual(r["fields"], ["t", "avg", "max"])
        self.assertLess(len(json.dumps(r)), 5000)                      # Antwort bleibt klein
        self.assertEqual(a.series_res(7, None), "hour")
        self.assertEqual(a.series_res(30, "raw"), "hour")
        self.assertEqual(a.series_res(1, None), "raw")

    # --- Netz
    def test_netz_gateway_und_verlauf(self):
        # Default-Route über 192.168.1.1 (hex little endian 0101A8C0)
        write(f"{self.d}/proc/net/route", "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\n"
                                          "eth0\t0001A8C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\n"
                                          "eth0\t00000000\t0101A8C0\t0003\t0\t0\t0\t00000000\n")
        self.assertEqual(a.default_gateway(f"{self.d}/proc"), "192.168.1.1")
        self.assertEqual(a.parse_target("1.1.1.1:443"), ("1.1.1.1", 443))
        self.assertEqual(a.parse_target("[2606:4700::1111]:53"), ("2606:4700::1111", 53))
        self.assertIsNone(a.parse_target("x:99999"))
        self.assertIsNone(a.parse_target("http://evil"))
        answers = iter([5.0, None, 7.0, None, None, None])
        vals = a.net_round({"gateway": ("192.168.1.1", 53), "internet": ("1.1.1.1", 443)}, probe=lambda h, p: next(answers))
        self.assertEqual(vals["net:gateway:rtt"], 7.0)
        self.assertAlmostEqual(vals["net:gateway:loss"], 33.3)
        self.assertIsNone(vals["net:internet:rtt"])
        self.assertEqual(vals["net:internet:loss"], 100.0)
        st = a.Store(":memory:")
        st.add_series(int(time.time()), vals)
        r = a.net_reply(st, 1, proc_dir=f"{self.d}/proc")
        self.assertEqual(r["series"]["gateway"]["rtt"][0][1], 7.0)
        self.assertEqual(r["latest"]["internet"]["loss"], 100.0)
        self.assertEqual(r["targets"]["gateway"], "192.168.1.1:53")

    def test_tcp_probe_echt(self):
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        try:
            self.assertIsNotNone(a.tcp_probe("127.0.0.1", s.getsockname()[1], 1))
        finally:
            s.close()
        free = socket.socket()
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
        free.close()
        self.assertIsNotNone(a.tcp_probe("127.0.0.1", port, 1))      # abgelehnt (RST) = Antwort

    # --- Synology DSM 7 (ab 1.17.0, Prüfung 10.11.2026): Platten heissen sata1…, sas1…, usb1… statt sda
    def test_synology_plattennamen(self):
        h = FakeHost()
        s = a.Sampler(h.sys, h.proc)
        write(f"{h.proc}/diskstats", "   8       0 sata1 0 0 0 0 0 0 0 0 0 0 0\n   8      16 sata1p1 0 0 0 0 0 0 0 0 0 0 0\n"
                                     "   8      32 sas1 0 0 0 0 0 0 0 0 0 0 0\n   8      48 usb1 0 0 0 0 0 0 0 0 0 0 0\n"
                                     "   8      64 sdb 0 0 0 0 0 0 0 0 0 0 0\n   7       0 loop0 0 0 0 0 0 0 0 0 0 0 0\n")
        s.sample()
        time.sleep(1.1)
        write(f"{h.proc}/diskstats", "   8       0 sata1 0 0 2048 0 0 0 0 0 0 0 0\n   8      16 sata1p1 0 0 2048 0 0 0 0 0 0 0 0\n"
                                     "   8      32 sas1 0 0 1024 0 0 0 0 0 0 0 0\n   8      48 usb1 0 0 512 0 0 0 0 0 0 0 0\n"
                                     "   8      64 sdb 0 0 1024 0 0 0 0 0 0 0 0\n   7       0 loop0 0 0 9999 0 0 0 0 0 0 0 0\n")
        r = s.sample()
        self.assertEqual(set(r["disks"]), {"sata1", "sas1", "usb1", "sdb"})      # Partition sata1p1 und loop0 nicht
        # Temperaturen: drivetemp unter /sys/block/sata1
        write(f"{h.sys}/block/sata1/device/hwmon/hwmon5/temp1_input", "41000")
        write(f"{h.sys}/block/sata1/size", "100")
        self.assertEqual(a.disk_temps(h.sys).get("sata1"), 41.0)
        # SMART: /dev/sata1 ist ein erlaubtes Gerät, Unsinn weiterhin nicht
        self.assertEqual(a.smartctl_args("read", "/dev/sata1", "sat")[-1], "/dev/sata1")
        self.assertIsNotNone(a.smartctl_args("read", "/dev/usb1", None))
        self.assertIsNone(a.smartctl_args("read", "/dev/sata1; reboot", None))
        self.assertIsNone(a.smartctl_args("read", "/dev/sata", None))

    # --- SMART
    def test_smart_befehle_nur_lesen(self):
        self.assertEqual(a.smartctl_args("scan"), ["smartctl", "--scan", "--json=c"])
        self.assertEqual(a.smartctl_args("read", "/dev/sda", "sat"), ["smartctl", "--json=c", "-a", "-n", "standby", "-d", "sat", "/dev/sda"])
        for bad in [("read", "/dev/sda; reboot", None), ("read", "-t long", None), ("read", "/dev/sda", "sat -t long"),
                    ("read", "/etc/shadow", None), ("test", "/dev/sda", None), ("read", "/dev/../etc", None), ("read", 5, None)]:
            self.assertIsNone(a.smartctl_args(*bad), bad)
        for args in (a.smartctl_args("scan"), a.smartctl_args("read", "/dev/nvme0", "nvme")):
            self.assertFalse({"-t", "--test", "-s", "--smart", "-o", "-S", "--set", "-X"} & set(args))

    def test_smart_json_ata_nvme_standby(self):
        devs = a.parse_smart_scan(fixture("smartctl_scan.json"))
        self.assertEqual([d["name"] for d in devs], ["/dev/sda", "/dev/nvme0", "/dev/sdc"])
        self.assertIsNone(devs[2]["type"])
        p = a.parse_smart(fixture("smartctl_ata.json"))
        self.assertEqual((p["model_name"], p["serial_number"], p["power_on_hours"], p["temp"]), ("ST16000NT001-3LV101", "ZRS0TEST", 10712, 36))
        self.assertEqual((p["reallocated"], p["pending"], p["uncorrectable"], p["crc"]), (8, 2, 0, 3))
        self.assertEqual(p["attrs"]["5"]["raw_value"], 8)
        self.assertEqual(p["rotational_speed"], 7200)
        self.assertTrue(p["smart_passed"])
        self.assertFalse(p["standby"])
        n = a.parse_smart(fixture("smartctl_nvme.json"))
        self.assertEqual((n["media_errors"], n["percentage_used"], n["power_on_hours"], n["temp"], n["unsafe_shutdowns"]), (0, 3, 4321, 41, 9))
        self.assertEqual(n["attrs"]["percentage_used"]["raw_value"], 3)
        self.assertEqual(n["device_protocol"], "NVMe")
        self.assertTrue(a.parse_smart(fixture("smartctl_standby.json"))["standby"])
        self.assertIsNone(a.parse_smart("kein json"))
        row = a.smart_day_row(p)
        self.assertEqual({k: row[k] for k in ("realloc", "pending", "uncorr", "crc", "temp_max", "hours")},
                         {"realloc": 8, "pending": 2, "uncorr": 0, "crc": 3, "temp_max": 36, "hours": 10712})

    def test_smart_monitor_tageswerte_und_endpunkte(self):
        class FakeHelper:
            def __init__(self):
                self.calls, self.standby = [], False

            def call(self, op, dev=None, dtype=None):
                self.calls.append((op, dev, dtype))
                if op == "scan":
                    return 0, json.dumps({"devices": [{"name": "/dev/sda", "type": "sat"}]})
                return 0, fixture("smartctl_standby.json" if self.standby else "smartctl_ata.json")
        st = a.Store(":memory:")
        h = FakeHelper()
        mon = a.SmartMonitor(st, h, enabled=True)
        t = int(time.time())
        mon.poll(t)
        h.standby = True
        mon.poll(t + 60)                                  # schlafend: letzter Stand bleibt, kein neuer Tageswert
        cur = mon.current()
        self.assertEqual(cur["disks"][0]["serial_number"], "ZRS0TEST")
        self.assertTrue(cur["disks"][0]["standby"])
        self.assertEqual(h.calls[1], ("read", "/dev/sda", "sat"))
        hist = mon.history(30, now=t + 60)
        self.assertEqual(hist["disks"][0]["serial"], "ZRS0TEST")
        self.assertEqual(len(hist["disks"][0]["rows"]), 1)
        self.assertEqual(hist["disks"][0]["rows"][0]["realloc"], 8)
        # gleicher Tag, höhere Temperatur früher: Höchstwert bleibt
        st.add_smart_day("ZRS0TEST", dict(a.smart_day_row(a.parse_smart(fixture("smartctl_ata.json"))), temp_max=30), t + 120)
        self.assertEqual(st.smart_days(0)["ZRS0TEST"][0]["temp_max"], 36)
        srv = Server115(st, smart=mon)
        try:
            code, body, _ = srv.get("/api/smart")
            self.assertEqual(code, 200)
            self.assertTrue(body["enabled"])
            code, body, _ = srv.get("/api/smart/history?days=7")
            self.assertEqual(body["disks"][0]["rows"][0]["hours"], 10712)
        finally:
            srv.close()
        off = a.SmartMonitor(st, FakeHelper(), enabled=False).current()
        self.assertFalse(off["enabled"])
        self.assertIn("NZBLAB_SMART", off["error"])

    @unittest.skipUnless(hasattr(os, "fork") and os.geteuid() == 0, "nur als root prüfbar")
    def test_smart_helfer_prozess(self):
        h = a.SmartHelper()
        self.assertTrue(h.start())
        try:
            with patch.object(a, "run_smartctl", side_effect=AssertionError("Hauptprozess darf nicht selbst starten")):
                rc, out = h.call("scan")          # läuft im Helfer (smartctl fehlt hier vermutlich: 127)
            self.assertIn(rc, (0, 1, 2, 4, 127))
            self.assertEqual(h.call("read", "/dev/sda; reboot"), (2, ""))
        finally:
            h.sock.close()
            os.waitpid(h.pid, 0)

    # --- Backups
    def _restic(self, path, t):
        for sub in ("data", "keys", "index", "snapshots"):
            os.makedirs(f"{path}/{sub}", exist_ok=True)
        write(f"{path}/config", "x")
        for i, ts in enumerate((t - 86400, t)):
            write(f"{path}/snapshots/{i:064x}", "enc")
            os.utime(f"{path}/snapshots/{i:064x}", (ts, ts))

    def test_backup_repos_erkennen(self):
        t = 1_760_000_000
        share = f"{self.d}/mnt/user"
        self._restic(f"{share}/backups/restic-repo", t)
        borg = f"{share}/backups/borg"
        write(f"{borg}/README", "This is a Borg Backup repository.\nSee https://borgbackup.readthedocs.io/\n")
        write(f"{borg}/config", "[repository]\nversion = 1\n")
        write(f"{borg}/index.42", "x")
        write(f"{borg}/hints.42", "x")
        os.utime(f"{borg}/index.42", (t - 3600, t - 3600))
        os.utime(f"{borg}/hints.42", (t - 7200, t - 7200))
        kopia = f"{share}/data/kopia"
        write(f"{kopia}/kopia.repository.f", "{}")
        write(f"{kopia}/xn0/_abc.f", "x")
        write(f"{kopia}/q12/q12345.f", "x")
        write(f"{kopia}/p00/p00123.f", "x")
        os.utime(f"{kopia}/xn0/_abc.f", (t - 60, t - 60))
        os.utime(f"{kopia}/q12/q12345.f", (t - 600, t - 600))
        os.utime(f"{kopia}/p00/p00123.f", (t + 999, t + 999))   # Datenblöcke zählen nicht
        write(f"{share}/Filme/Film (2020)/film.mkv", "x")
        self.assertEqual(a.detect_repo(f"{share}/backups/restic-repo"), "restic")
        self.assertEqual(a.detect_repo(borg), "borg")
        self.assertEqual(a.detect_repo(kopia), "kopia")
        self.assertIsNone(a.detect_repo(f"{share}/Filme"))
        found = {b["kind"]: b for b in a.scan_backups(auto_roots=[share])}
        self.assertEqual(found["restic"]["last_success"], t)
        self.assertEqual(found["restic"]["snapshots"], 2)
        self.assertEqual(found["borg"]["last_success"], t - 3600)
        self.assertEqual(found["kopia"]["last_success"], t - 60)
        self.assertIsNone(found["restic"]["last_error"])              # ehrlich: unbekannt
        self.assertEqual(found["restic"]["found_by"], "auto")

    def test_backup_log_fehler_nach_erfolg(self):
        """2.114 F4: rsync-Zeiten mit Schrägstrich, ohne Zeit oder in derselben Sekunde: ein gescheiterter letzter Lauf gilt nie als erfolgreich."""
        ok = "sent 1,234 bytes  received 43 bytes  120.00 bytes/sec"
        bad = "rsync error: error in file IO (code 11) at receiver.c(393)"
        cases = {
            "slash": ("2026/12/03 03:10:00 [123] ", "2026/12/04 03:00:05 [456] "),
            "ohne": ("", ""),
            "gleich": ("2026/12/04 03:00:05 [1] ", "2026/12/04 03:00:05 [1] "),
            "halb": ("2026-12-03 03:10:00 ", ""),
        }
        log = f"{self.d}/logs/rsync-reihenfolge.log"
        for name, (first, second) in cases.items():
            write(log, f"{first}{ok}\n{second}{bad}\n")
            i = a.backup_log_info(log)
            self.assertGreater(i["last_error"], i["last_success"], name)
            write(log, f"{first}{bad}\n{second}{ok}\n")
            i = a.backup_log_info(log)
            self.assertLess(i["last_error"], i["last_success"], name)
        write(log, f"2026/12/03 03:10:00 [1] {ok}\n")
        i = a.backup_log_info(log)
        self.assertEqual(time.strftime("%Y-%m-%d %H:%M", time.localtime(i["last_success"])), "2026-12-03 03:10")

    def test_backup_log_und_endpunkt(self):
        log = f"{self.d}/logs/rsync-backup.log"
        write(log, fixture("backup_rsync.log"))
        info = a.backup_log_info(log)
        self.assertEqual(info["kind"], "rsync")
        self.assertEqual(time.strftime("%Y-%m-%d %H:%M", time.localtime(info["last_success"])), "2026-11-06 03:15")
        self.assertEqual(time.strftime("%Y-%m-%d %H:%M", time.localtime(info["last_error"])), "2026-11-05 03:00")
        self.assertIn("rsync error", info["error_text"])
        self.assertNotIn("/mnt/user/data/", info["error_text"])
        bs = a.BackupScanner(explicit=[log, f"{self.d}/fehlt"], auto_roots=[], auto=False)
        bs.refresh()
        srv = Server115(backups=bs)
        try:
            code, body, _ = srv.get("/api/backups")
            self.assertEqual(code, 200)
            kinds = {b["kind"] for b in body["backups"]}
            self.assertEqual(kinds, {"rsync", "unknown"})
            for b in body["backups"]:
                self.assertEqual(set(b) >= {"kind", "name", "last_success", "last_error", "source"}, True)
        finally:
            srv.close()

    # --- RAID
    def test_mdstat_zfs_btrfs(self):
        md = {p["name"]: p for p in a.parse_mdstat(fixture("mdstat_raid.txt"))}
        self.assertTrue(md["md1"]["degraded"])
        self.assertEqual(md["md1"]["level"], "raid5")
        self.assertEqual(md["md1"]["sync"], {"action": "recovery", "percent": 12.6, "finish_min": 284.3})
        self.assertTrue([d for d in md["md1"]["devices"] if d["name"] == "sdd1"][0]["failed"])
        self.assertFalse(md["md0"]["degraded"])
        self.assertEqual((md["md0"]["total"], md["md0"]["active"]), (2, 2))
        self.assertEqual(md["md2"]["sync"]["waiting"], "pending")
        self.assertIn("read-only", md["md2"]["state"])
        self.assertTrue(md["md127"]["degraded"])                     # inaktiv
        self.assertEqual(a.parse_mdstat("mdState=STARTED\nmdResync=0\n")[0]["kind"], "unraid")
        proc = f"{self.d}/proc"
        write(f"{proc}/spl/kstat/zfs/tank/state", "DEGRADED\n")
        write(f"{proc}/spl/kstat/zfs/backup/state", "ONLINE\n")
        pools, src = a.zfs_pools(proc)
        self.assertEqual(src, "kstat")
        self.assertEqual({p["name"]: p["degraded"] for p in pools}, {"tank": True, "backup": False})
        pools, src = a.zfs_pools(f"{self.d}/leer", run=lambda: "rpool\tONLINE\n")
        self.assertEqual((src, pools[0]["name"]), ("zpool", "rpool"))
        sysd = f"{self.d}/sys"
        u = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
        write(f"{sysd}/fs/btrfs/{u}/label", "pool")
        os.makedirs(f"{sysd}/fs/btrfs/{u}/allocation/data/raid1", exist_ok=True)
        os.makedirs(f"{sysd}/fs/btrfs/{u}/allocation/metadata/raid1c3", exist_ok=True)
        os.makedirs(f"{sysd}/fs/btrfs/{u}/devices/sdb", exist_ok=True)
        write(f"{sysd}/fs/btrfs/{u}/devinfo/1/error_stats", "write_errs 0\nread_errs 2\nflush_errs 0\ncorruption_errs 1\ngeneration_errs 0\n")
        write(f"{sysd}/fs/btrfs/{u}/devinfo/1/missing", "0")
        write(f"{sysd}/fs/btrfs/{u}/devinfo/2/missing", "1")
        os.makedirs(f"{sysd}/fs/btrfs/features", exist_ok=True)
        bt = a.btrfs_pools(sysd)
        self.assertEqual(len(bt), 1)
        self.assertEqual(bt[0]["profiles"], {"data": "raid1", "metadata": "raid1c3"})
        self.assertEqual(bt[0]["errors"], 3)
        self.assertTrue(bt[0]["degraded"])
        write(f"{proc}/mdstat", fixture("mdstat_raid.txt"))
        r = a.raid_status(proc, sysd)
        self.assertTrue(r["degraded"])
        self.assertEqual(r["sources"], {"mdadm": True, "zfs": "kstat", "btrfs": True})
        self.assertEqual(len(r["pools"]), 4 + 2 + 1)

    # --- Logs
    def test_logs_gefiltert(self):
        now = int(time.time())
        lines = fixture("syslog_sample.txt").splitlines()
        out = [time.strftime("%b %e %H:%M:%S", time.localtime(now - 3600 + i * 10)) + l[15:] for i, l in enumerate(lines)]
        out.insert(0, time.strftime("%b %e %H:%M:%S", time.localtime(now - 3 * 86400)) + " tower kernel: error: alt")
        write(f"{self.d}/log/syslog", "\n".join(out) + "\n")
        r = a.collect_logs(f"{self.d}/log", hours=24, limit=200, now=now)
        text = json.dumps(r, ensure_ascii=False)
        for secret in ("203.0.113.77", "192.168.1.20", "2001:db8::42", "00:11:22:33:44:55", "hans.muster@example.com", "hunter2",
                       "abcdef1234567890", "Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MGFiY2RlZg", "eyJhbGciOiJIUzI1NiJ9", "geheim123",
                       "maria", "Steuern", "admin", "tower", "bob"):
            self.assertNotIn(secret, text, secret)
        self.assertNotIn("alt", [l["text"] for l in r["lines"]])          # älter als 24 h
        self.assertNotIn("CMD", text)                                    # Routine (keine Fehlerzeile)
        io_err = [l for l in r["lines"] if "I/O error" in l["text"]]
        self.assertEqual(len(io_err), 1)
        self.assertEqual(io_err[0]["n"], 2)                               # gleiche Meldung zusammengefasst
        self.assertEqual(io_err[0]["src"], "kernel")
        self.assertIn("timed out", text)                                 # Warnung mit Zeit «12:34:56» bleibt lesbar
        self.assertEqual(a.collect_logs(f"{self.d}/log", 24, 2, now)["lines"].__len__(), 2)

    def test_mover_log(self):
        now = int(time.time())
        def st(dt):
            return time.strftime("%b %e %H:%M:%S", time.localtime(now - dt))
        # Start ohne Ende: läuft laut Protokoll
        write(f"{self.d}/log/syslog", f"{st(1800)} nas move: mover: started\n{st(1700)} nas move: file: /mnt/cache/a/finished.mkv\n")
        r = a.mover_log(f"{self.d}/log", now)
        self.assertEqual(r["state"], "running")
        self.assertEqual(r["started"], now - 1800)
        self.assertIsNone(r["ended"])
        # Ende-Zeile danach: fertig
        write(f"{self.d}/log/syslog", f"{st(1800)} nas move: mover: started\n{st(600)} nas move: mover: finished\n")
        r = a.mover_log(f"{self.d}/log", now)
        self.assertEqual(r["state"], "finished")
        self.assertEqual(r["ended"], now - 600)
        # Neuer Start nach dem Ende: läuft wieder; «mover: stopped» zählt als Ende
        write(f"{self.d}/log/syslog", f"{st(1800)} nas move: mover: started\n{st(600)} nas move: mover: finished\n{st(300)} nas root: mover: started\n")
        self.assertEqual(a.mover_log(f"{self.d}/log", now)["state"], "running")
        write(f"{self.d}/log/syslog", f"{st(1800)} nas move: mover: started\n{st(60)} nas move: mover: stopped\n")
        self.assertEqual(a.mover_log(f"{self.d}/log", now)["state"], "finished")
        # Gross geschrieben («Move: Mover: started») zählt genauso (Review 2.64)
        write(f"{self.d}/log/syslog", f"{st(900)} nas Move: Mover: started\n")
        self.assertEqual(a.mover_log(f"{self.d}/log", now)["state"], "running")
        # Start älter als 12 Stunden ohne Ende: kein Urteil; keine Zeilen: alles None
        write(f"{self.d}/log/syslog", f"{st(13 * 3600)} nas move: mover: started\n")
        self.assertIsNone(a.mover_log(f"{self.d}/log", now)["state"])
        write(f"{self.d}/log/syslog", f"{st(100)} nas kernel: error: x\n")
        self.assertEqual(a.mover_log(f"{self.d}/log", now), {"state": None, "started": None, "ended": None})
        self.assertIn("mover", a.collect_logs(f"{self.d}/log", 24, 10, now))
        # Gleiche Zeilen in syslog und messages (gleiche Sekunde): das Ende aus syslog bleibt (Audit 1.17.0)
        write(f"{self.d}/log/syslog", f"{st(1800)} nas move: mover: started\n{st(600)} nas move: mover: finished\n")
        write(f"{self.d}/log/messages", f"{st(1800)} nas move: mover: started\n")
        self.assertEqual(a.mover_log(f"{self.d}/log", now)["state"], "finished")
        os.remove(f"{self.d}/log/messages")

    def test_grenzwert_crit_unbrauchbar_dann_max(self):
        h = FakeHost()
        write(f"{h.sys}/class/hwmon/hwmon5/temp1_crit", "0")            # Unsinn: crit 0 °C → max gilt
        self.assertEqual(a.Sampler(h.sys, h.proc).limits()["CPU"], 95.0)
        write(f"{h.sys}/class/hwmon/hwmon5/temp1_max", "255000")        # beide ausserhalb 40–150 °C → kein Wert
        self.assertNotIn("CPU", a.Sampler(h.sys, h.proc).limits())

    def test_redaktion(self):
        r = a.redact_log
        self.assertEqual(r("um 12:34:56 fertig"), "um 12:34:56 fertig")
        self.assertEqual(r("from 10.0.0.5 port 22"), "from <ip> port 22")
        self.assertEqual(r("fe80::1%eth0 up"), "<ip> up")
        self.assertEqual(r("mac aa:bb:cc:dd:ee:ff"), "mac <mac>")
        self.assertEqual(r("MAC=aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:08:00"), "MAC=<mac>")
        self.assertEqual(r("a@b.ch"), "<email>")
        self.assertEqual(r("password: hallo welt"), "password: <redacted> welt")
        self.assertEqual(r("x api_key=\"a b\" y"), "x api_key=<redacted> y")
        self.assertIn("<redacted>", r("Authorization: Bearer abcdefghijkl"))
        # Review 1.16.1: nach «_», JSON-Schlüssel und Basic-Anmeldung samt Wert
        s = a.redact_secrets
        self.assertEqual(s("access_token=abc123&x=1"), "access_token=<redacted>&x=1")
        self.assertEqual(s("client_secret: xyz"), "client_secret: <redacted>")
        self.assertEqual(s('{"apiKey":"abcdef1234"}'), '{"apiKey":<redacted>}')
        self.assertEqual(s("Authorization: Basic dXNlcjpwYXNz"), "Authorization: <redacted>")
        self.assertNotIn("abcdefghijkl", s("Authorization: Bearer abcdefghijkl"))
        self.assertEqual(s("monkey=banana at 10.0.0.5"), "monkey=banana at 10.0.0.5")    # IPs bleiben, kein Treffer in Wörtern
        self.assertEqual(r("/home/maria/x"), "/home/<user>/x")
        self.assertNotIn("Ferien", r("/mnt/user/Fotos/Ferien/1.jpg"))

    def test_logs_endpunkt_nur_freiwillig(self):
        write(f"{self.d}/log/syslog", "")
        srv = Server115(log_dir=f"{self.d}/log")
        try:
            with patch.object(a, "LOGS_ON", False):
                self.assertEqual(srv.get("/api/logs")[0], 403)
            with patch.object(a, "LOGS_ON", True):
                code, body, _ = srv.get("/api/logs?hours=2&max=5")
                self.assertEqual(code, 200)
                self.assertTrue(body["redacted"])
                code, info, _ = srv.get("/api/info")
                self.assertIn("logs", info["features"])
        finally:
            srv.close()

    # --- Sicherheit
    def test_token_bremse(self):
        lim = a.AuthLimiter(max_fail=10, window=60, block=300)
        for i in range(9):
            self.assertFalse(lim.fail("1.2.3.4", now=100 + i))
        self.assertEqual(lim.blocked_for("1.2.3.4", now=110), 0)
        self.assertTrue(lim.fail("1.2.3.4", now=110))
        self.assertGreater(lim.blocked_for("1.2.3.4", now=111), 0)
        self.assertEqual(lim.blocked_for("5.6.7.8", now=111), 0)           # andere Adresse nicht betroffen
        self.assertEqual(lim.blocked_for("1.2.3.4", now=411), 0)           # nach 5 Minuten wieder frei
        lim2 = a.AuthLimiter(max_fail=10, window=60, block=300)
        for i in range(20):                                                 # langsam raten (1 pro 10 s) sperrt nicht
            self.assertFalse(lim2.fail("1.2.3.4", now=i * 10))
        srv = Server115()
        try:
            codes = [srv.get("/api/info", tok="falsch")[0] for _ in range(11)]
            self.assertEqual(codes[:10], [401] * 10)                       # 10 Fehlversuche, danach gesperrt
            self.assertEqual(codes[10], 429)
            self.assertEqual(srv.get("/api/info", tok="falsch")[0], 429)   # falsche Tokens bleiben gesperrt
            code, body, headers = srv.get("/api/info", tok="falsch")
            self.assertTrue(int(headers["Retry-After"]) > 0)
            self.assertEqual(srv.get("/api/info")[0], 200)                 # ab 1.18.0: richtiger Token wird nie gebremst (N5)
            self.assertEqual(srv.get("/api/ping", tok=None)[0], 200)       # Ping bleibt
            self.assertEqual(srv.get("/api/info", tok=None)[0], 429)
        finally:
            srv.close()

    def test_grosse_anfragen_413(self):
        from http.client import HTTPConnection
        srv = Server115(crashes=a.CrashStore(f"{self.d}/crashes"))       # Absturzberichte behalten ihr Limit (128 000)
        try:
            for method, path, n, status in [("POST", "/api/config", 70000, 413), ("POST", "/api/files/refresh", 65537, 413),
                                            ("GET", "/api/info", 100000, 413), ("POST", "/api/crash", 100000, 400)]:
                conn = HTTPConnection("127.0.0.1", srv.port, timeout=3)
                conn.putrequest(method, path)
                conn.putheader("Authorization", "Bearer geheim")
                conn.putheader("Content-Length", str(n))
                conn.endheaders()
                if status == 400:
                    conn.send(b"x" * n)
                r = conn.getresponse()
                self.assertEqual(r.status, status, (method, path, n))
                conn.close()
            conn = HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.putrequest("POST", "/api/config")
            conn.putheader("Transfer-Encoding", "chunked")
            conn.endheaders()
            self.assertEqual(conn.getresponse().status, 411)
            conn.close()
        finally:
            srv.close()

    def test_gesundheit_und_bind(self):
        old = a.SAMPLER_STATE["last"]
        srv = Server115()
        try:
            a.SAMPLER_STATE["last"] = time.time()
            self.assertEqual(srv.get("/api/health", tok=None)[0], 200)
            a.SAMPLER_STATE["last"] = time.time() - 3 * a.INTERVAL - 30
            code, body, _ = srv.get("/api/health", tok=None)
            self.assertEqual(code, 503)
            self.assertFalse(body["ok"])
            self.assertFalse(srv.get("/api/ping", tok=None)[1]["sampling_ok"])
        finally:
            a.SAMPLER_STATE["last"] = old
            srv.close()
        s = a.make_server("127.0.0.1", 0, a.make_handler(a.Store(":memory:"), lambda: {}, "geheim"))
        self.assertEqual(s.server_address[0], "127.0.0.1")
        s.server_close()
        s = a.make_server("kein-ip", 0, a.make_handler(a.Store(":memory:"), lambda: {}, "geheim"))
        self.assertEqual(s.server_address[0], "0.0.0.0")
        s.server_close()

    def test_raid_und_netz_endpunkte(self):
        srv = Server115()
        try:
            code, body, _ = srv.get("/api/raid")
            self.assertEqual(code, 200)
            self.assertIn("pools", body)
            with patch.object(a, "NET_ON", False):
                code, body, _ = srv.get("/api/net?days=3")
                self.assertEqual((code, body["enabled"], body["res"]), (200, False, "hour"))
            code, body, _ = srv.get("/api/disktemps?days=1")
            self.assertEqual((code, body["res"]), (200, "raw"))
        finally:
            srv.close()


FIXTURE_APPDATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_fixtures", "discover", "appdata")
# Alle Geheimnisse in den Beispiel-Konfigs, die nie in einer Antwort oder im Log stehen dürfen (ausser den API-Keys selbst)
NEVER_LEAK = ("FIXTURE-POSTGRES-PASSWORT", "FIXTURE-NZB-KEY", "FIXTURE-SAB-PASSWORT", "FIXTURE-USENET-PASSWORT",
              "FIXTURE-PLEX-TOKEN-TAUTULLI", "FIXTURE-MAIL-PASSWORT", "FIXTURE-JELLYFIN-KEY-IN-SEERR",
              "FIXTURE-PLEX-ONLINE-TOKEN", "FIXTURE-NEXTCLOUD", "fixture-token-nicht-lesen", "192.168.1.2")
FIXTURE_KEYS = ("0000sonarrfixture000000000000aaa", "0000radarrfixture000000000000bbb", "0000prowlarrfixture0000000000ccc",
                "0000sonarr4kfixture0000000000ddd", "0000sabfixture000000000000000eee", "0000tautullifixture00000000ffff",
                "MDAwMG92ZXJzZWVycmZpeHR1cmUwMDA=", "MDAwMGplbGx5c2VlcnJmaXh0dXJlMDA=")


class DiscoverTest(unittest.TestCase):
    """1.16.0: /api/discover findet Dienste in appdata und liest ihre API-Keys (nur lesend, ohne Symlinks, max. Tiefe 3)."""

    def setUp(self):
        import shutil
        self.tmp = tempfile.mkdtemp()
        self.root = os.path.join(self.tmp, "appdata")
        shutil.copytree(FIXTURE_APPDATA, self.root, symlinks=True)
        # Symlinks: ganzer Ordner und einzelne Datei zeigen nach aussen → nie folgen
        outside = os.path.join(self.tmp, "aussen")
        write(f"{outside}/config.xml", "<Config><Port>7878</Port><ApiKey>0000symlinkfixture00000000000777</ApiKey>"
                                       "<InstanceName>Radarr</InstanceName></Config>")
        os.symlink(outside, os.path.join(self.root, "link-radarr"))
        os.makedirs(os.path.join(self.root, "sym-sonarr"))
        os.symlink(f"{outside}/config.xml", os.path.join(self.root, "sym-sonarr", "config.xml"))
        # zu gross (über 1 MB): nicht lesen
        write(f"{self.root}/riesen-radarr/config.xml",
              "<Config><Port>7878</Port><ApiKey>0000riesenfixture000000000000666</ApiKey>" + " " * (1024 * 1024 + 10) + "</Config>")
        # Entity-Trick (Billion Laughs / externe Datei): verweigern
        write(f"{self.root}/entity-sonarr/config.xml",
              '<?xml version="1.0"?><!DOCTYPE c [<!ENTITY x SYSTEM "file:///etc/passwd">]><Config><Port>8989</Port>'
              "<ApiKey>&x;</ApiKey></Config>")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def scan(self, **kw):
        return a.Discover(roots=[self.root], **kw).scan()

    def by(self, res):
        return {(s["service"], s["folder"]): s for s in res["services"]}

    def test_findet_jede_dienstart(self):
        res = self.scan()
        d = self.by(res)
        self.assertEqual(d[("sonarr", "binhex-sonarr")]["apiKey"], "0000sonarrfixture000000000000aaa")
        self.assertEqual((d[("sonarr", "binhex-sonarr")]["port"], d[("sonarr", "binhex-sonarr")]["ssl"],
                          d[("sonarr", "binhex-sonarr")]["urlBase"]), (8989, False, ""))
        r = d[("radarr", "radarr")]                                    # Typ nur über den Ordnernamen, SSL an
        self.assertEqual((r["apiKey"], r["port"], r["ssl"], r["urlBase"], r["httpPort"]),
                         ("0000radarrfixture000000000000bbb", 9899, True, "/radarr", 7878))
        self.assertEqual(d[("prowlarr", "binhex-prowlarr")]["port"], 9696)
        s4 = d[("sonarr", "tv4k")]                                     # beliebiger Ordnername, Typ aus <InstanceName>
        self.assertEqual((s4["apiKey"], s4["port"], s4["urlBase"]), ("0000sonarr4kfixture0000000000ddd", 8990, "/4k"))
        sab = d[("sab", "sabnzbd")]                                    # Datei eine Ebene tiefer (config/)
        self.assertEqual((sab["apiKey"], sab["port"], sab["ssl"], sab["urlBase"]),
                         ("0000sabfixture000000000000000eee", 8080, False, "/sabnzbd"))
        t = d[("tautulli", "tautulli")]
        self.assertEqual((t["apiKey"], t["port"], t["ssl"], t["urlBase"]), ("0000tautullifixture00000000ffff", 8181, True, "/tautulli"))
        o = d[("seerr", "overseerr")]
        self.assertEqual((o["apiKey"], o["port"], o["variant"]), ("MDAwMG92ZXJzZWVycmZpeHR1cmUwMDA=", 5055, "overseerr"))
        self.assertEqual(d[("seerr", "jellyseerr")]["variant"], "jellyseerr")
        p = d[("plex", "plex")]                                        # Plex: nie ein Token, nur «gefunden»
        self.assertEqual((p["apiKey"], p["port"], p["code"]), (None, 32400, "plex_token"))
        j = d[("jellyfin", "jellyfin")]
        self.assertEqual((j["apiKey"], j["port"], j["urlBase"], j["code"]), (None, 8096, "/jf", "jellyfin_key"))
        e = d[("jellyfin", "emby")]
        self.assertEqual((e["apiKey"], e["port"], e["variant"]), (None, 8096, "emby"))
        for s in res["services"]:
            self.assertEqual(set(s) - {"variant", "httpPort"},
                             {"service", "folder", "port", "ssl", "urlBase", "apiKey", "code", "note", "portSource"}, s)
            self.assertNotIn("/", s["folder"])
        self.assertTrue(res["keys"])

    def test_kaputt_fehlend_tief_fremd(self):
        d = self.by(self.scan())
        k = d[("sonarr", "sonarr-kaputt")]                             # kaputte Datei: gefunden, aber ohne Schlüssel
        self.assertEqual((k["apiKey"], k["code"]), (None, "broken"))
        self.assertEqual(d[("sonarr", "entity-sonarr")]["apiKey"], None)   # DOCTYPE/ENTITY wird nicht ausgewertet
        self.assertEqual(d[("radarr", "riesen-radarr")]["code"], "unreadable")
        self.assertIsNone(d[("radarr", "riesen-radarr")]["apiKey"])
        folders = {f for _, f in d}
        for f in ("lidarr", "nextcloud", "nzblab-agent", "tiefer-sonarr"):  # fremde Dienste, eigener Ordner, zu tief
            self.assertNotIn(f, folders)
        self.assertEqual(a.Discover(roots=[os.path.join(self.tmp, "fehlt")]).scan(),
                         {"available": False, "keys": True, "services": [], "partial": False,
                          "at": unittest.mock.ANY, "ports_note": unittest.mock.ANY})

    def test_symlink_wird_nicht_verfolgt(self):
        res = self.scan()
        folders = {s["folder"] for s in res["services"]}
        self.assertNotIn("link-radarr", folders)
        self.assertNotIn("sym-sonarr", folders)
        self.assertNotIn("0000symlinkfixture00000000000777", json.dumps(res))

    def test_keine_anderen_inhalte_oder_pfade(self):
        txt = json.dumps(self.scan())
        for x in NEVER_LEAK:
            self.assertNotIn(x, txt)
        self.assertNotIn(self.tmp, txt)

    def test_auslesen_ausgeschaltet(self):
        with patch.object(a, "DISCOVER_KEYS", False):
            res = self.scan()
        self.assertFalse(res["keys"])
        self.assertGreater(len(res["services"]), 5)
        for s in res["services"]:
            self.assertIsNone(s["apiKey"])
        txt = json.dumps(res)
        for k in FIXTURE_KEYS:
            self.assertNotIn(k, txt)
        self.assertEqual(self.by(res)[("sonarr", "binhex-sonarr")]["code"], "keys_off")
        self.assertIn("ausgeschaltet", self.by(res)[("sonarr", "binhex-sonarr")]["note"])

    def server(self, **kw):
        return Server115(discover=a.Discover(roots=[self.root], **kw))

    def test_endpunkt_token_header_und_log(self):
        import contextlib
        import io
        srv = self.server()
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code, body, _ = srv.get("/api/discover", tok=None)
                self.assertEqual(code, 401)
                self.assertNotIn("services", body)
                code, body, _ = srv.get("/api/discover", tok="falsch")
                self.assertEqual(code, 401)
                code, body, hdr = srv.get("/api/discover")
                self.assertEqual(code, 200)
                self.assertIn("no-store", hdr.get("Cache-Control", ""))
                self.assertIn("0000sonarrfixture000000000000aaa", json.dumps(body))
                # Fehlerfall: Lesen bricht ab → kein Schlüssel und keine Ausnahme im Log oder in der Antwort
                with patch.object(a.Discover, "_folder", side_effect=RuntimeError("0000sonarrfixture000000000000aaa")):
                    code, body, _ = srv.get("/api/discover")
                self.assertEqual(code, 500)
                self.assertNotIn("0000sonarr", json.dumps(body))
                code, info, _ = srv.get("/api/info")
                self.assertIn("discover", info["features"])
                self.assertIn("discover_keys", info["features"])
                self.assertEqual(info["api_level"], 19)
                with patch.object(a, "DISCOVER_KEYS", False):
                    code, info, _ = srv.get("/api/info")
                self.assertIn("discover", info["features"])
                self.assertNotIn("discover_keys", info["features"])
        finally:
            srv.close()
        log = out.getvalue() + err.getvalue()
        for k in FIXTURE_KEYS + NEVER_LEAK:
            self.assertNotIn(k, log)

    def test_keys_null_ohne_schluessel(self):
        """?keys=0 (Zählen für die Startseite): gleiche Funde und Codes, aber nie ein Schlüssel in der Antwort."""
        srv = self.server()
        try:
            code, full, _ = srv.get("/api/discover")
            code2, lean, _ = srv.get("/api/discover?keys=0")
            self.assertEqual((code, code2), (200, 200))
            self.assertTrue(any(s["apiKey"] for s in full["services"]))
            self.assertEqual([(s["service"], s["folder"], s["code"], s["port"]) for s in full["services"]],
                             [(s["service"], s["folder"], s["code"], s["port"]) for s in lean["services"]])
            for s in lean["services"]:
                self.assertIsNone(s["apiKey"])
            txt = json.dumps(lean)
            for k in FIXTURE_KEYS:
                self.assertNotIn(k, txt)
            code, again, _ = srv.get("/api/discover?keys=1")
            self.assertTrue(any(s["apiKey"] for s in again["services"]))
        finally:
            srv.close()

    def test_rate_limit(self):
        srv = self.server(limit=3)
        try:
            codes = [srv.get("/api/discover")[0] for _ in range(3)]
            self.assertEqual(codes, [200, 200, 200])
            code, body, hdr = srv.get("/api/discover")
            self.assertEqual(code, 429)
            self.assertNotIn("services", body)
            self.assertTrue(int(hdr.get("Retry-After")) >= 1)
            self.assertEqual(srv.get("/api/info")[0], 200)              # andere Endpunkte bleiben frei
        finally:
            srv.close()
        lim = a.DiscoverLimiter(max_calls=10, window=60)
        waits = [lim.allow(now=100.0 + i) for i in range(11)]       # 0 = erlaubt, sonst Sekunden bis wieder frei
        self.assertEqual(waits.count(0), 10)
        self.assertGreaterEqual(waits[-1], 1)
        self.assertEqual(lim.allow(now=100.0 + 61), 0)                 # nach einer Minute wieder frei
        self.assertEqual(a.Discover().limiter.max_calls, 10)           # Standard: 10 pro Minute


class Agent1161Test(unittest.TestCase):
    """1.16.1: Korrekturen aus dem Sicherheitsaudit und den Code-Reviews zu 1.16.0 (alles mit erfundenen Testdaten)."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.old = a.CONFIG, os.environ.pop("NZBLAB_AGENT_TOKEN", None)
        a.CONFIG = self.d

    def tearDown(self):
        import shutil
        a.CONFIG = self.old[0]
        os.environ.pop("NZBLAB_AGENT_TOKEN", None)
        if self.old[1] is not None:
            os.environ["NZBLAB_AGENT_TOKEN"] = self.old[1]
        shutil.rmtree(self.d, ignore_errors=True)

    def quiet(self, fn, *args):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            r = fn(*args)
        return r, out.getvalue()

    # --- Token
    def test_token_zu_kurz_oder_unbrauchbar(self):
        for bad in ("nas123", "x" * 31, "mit leerzeichen " + "y" * 30, "tab\there" + "z" * 30):
            os.environ["NZBLAB_AGENT_TOKEN"] = bad
            t, log = self.quiet(a.token)
            self.assertEqual(t, "", bad)
            self.assertIn("NZBLAB_AGENT_TOKEN", a.TOKEN_STATE["error"])
            self.assertEqual(a.TOKEN_STATE["source"], "")
            self.assertIn("FEHLER: Token nicht nutzbar", log)
            self.assertIn("mindestens 32", log)
            self.assertNotIn(bad, log)                                 # nie den Token ins Log
        os.environ["NZBLAB_AGENT_TOKEN"] = "abcdefgh" * 4             # genau 32 (8 verschiedene Zeichen): erlaubt
        self.assertEqual(self.quiet(a.token)[0], "abcdefgh" * 4)
        self.assertEqual(a.TOKEN_STATE["source"], "env")
        self.assertFalse(os.path.exists(f"{self.d}/token.txt"))        # nichts angelegt, auch bei Fehlern nicht

    def test_token_datei_zu_kurz_bleibt_unangetastet(self):
        write(f"{self.d}/token.txt", "kurz123")
        t, log = self.quiet(a.token)
        self.assertEqual(t, "")
        self.assertIn("zu kurz", a.TOKEN_STATE["error"])
        self.assertNotIn("kurz123", log)
        with open(f"{self.d}/token.txt") as f:
            self.assertEqual(f.read(), "kurz123")                      # nie überschrieben
        # Der Server antwortet dann mit 503 und dem Grund
        srv = Server115()
        srv.srv.shutdown()
        srv.srv.server_close()
        h = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(a.Store(":memory:"), lambda: {}, t))
        threading.Thread(target=h.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{h.server_port}/api/info", headers={"Authorization": "Bearer "})
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req)
            self.assertEqual(e.exception.code, 503)
            body = json.loads(e.exception.read())
            self.assertNotIn("token_error_detail", body)
            self.assertNotIn("zu kurz", json.dumps(body))
        finally:
            h.shutdown()
            h.server_close()

    @unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "kein O_NOFOLLOW")
    def test_token_datei_symlink_wird_nicht_gelesen(self):
        write(f"{self.d}/echt.txt", "e" * 40)
        os.symlink(f"{self.d}/echt.txt", f"{self.d}/token.txt")
        t, log = self.quiet(a.token)
        self.assertEqual(t, "")
        self.assertIn("nicht lesbar", a.TOKEN_STATE["error"])
        self.assertTrue(os.path.islink(f"{self.d}/token.txt"))         # nicht ersetzt
        with patch.object(a.os, "open", wraps=os.open) as op:
            os.unlink(f"{self.d}/token.txt")
            write(f"{self.d}/token.txt", "ghijklmn" * 5)
            self.assertEqual(self.quiet(a.token)[0], "ghijklmn" * 5)
        flags = [c.args[1] for c in op.call_args_list if str(c.args[0]).endswith("token.txt")]
        self.assertTrue(flags and all(f & os.O_NOFOLLOW for f in flags))

    # --- Absturzberichte
    def test_absturzbericht_wird_serverseitig_geschwaerzt(self):
        cs = a.CrashStore(f"{self.d}/crashes")
        cs.add({"version": "2.54.0", "kind": "crash", "screen": "https://admin:geheim1@example.com/x?apikey=ABCDEF123456",
                "device": "Pixel password=hunter2",
                "trace": "java.io.IOException: GET https://u:pw@192.168.1.5:8989/api\nAuthorization: Bearer abcdef0123456789xyz\n"
                         "api_key=0000sonarrfixture000000000000aaa\nsecret=" + "Zz9" * 20 + "\n"
                         "at ch.nzblab.app.data.Foo.bar(Foo.kt:12)\nkey " + "A1" * 30})
        c = cs.list(1)[0]
        txt = json.dumps(c)
        for leak in ("geheim1", "ABCDEF123456", "hunter2", "pw@", "abcdef0123456789xyz", "0000sonarrfixture", "Zz9Zz9Zz9", "A1" * 30):
            self.assertNotIn(leak, txt)
        self.assertIn("<redacted>", c["trace"])
        self.assertIn("Foo.kt:12", c["trace"])                          # Fehlersuche bleibt möglich
        self.assertIn("192.168.1.5", c["trace"])                        # IPs und Pfade bleiben (nur Geheimnisse weg)
        self.assertEqual(c["version"], "2.54.0")
        # auch die Datei auf der Platte enthält nichts davon
        for n in os.listdir(cs.dir):
            with open(os.path.join(cs.dir, n)) as f:
                self.assertNotIn("hunter2", f.read())

    # --- Toppreise
    def test_toppreise_titel_linear(self):
        def page(title):
            return ('<meta property="og:url" content="https://www.toppreise.ch/preisvergleich/x-p1"><meta property="og:title" content="'
                    + title + '"><meta property="og:description" content="3 Angebote ab CHF 955.00 (Stand)">')
        good = a.parse_toppreise_product(page("SEAGATE IronWolf Pro, 28 TB (ST28000NT000)   ab CHF 955.00 bei Toppreise.ch"), 28)
        self.assertEqual((good["name"], good["price"]), ("SEAGATE IronWolf Pro, 28 TB (ST28000NT000)", 955.0))
        t0 = time.monotonic()
        self.assertIsNone(a.parse_toppreise_product(page("X" + " " * 1_000_000 + "Y"), 28))
        self.assertIsNone(a.parse_toppreise_product(page(" " * 1_000_000), 28))
        self.assertLess(time.monotonic() - t0, 2.0)
        # ein langer Titel wird auf 500 Zeichen gekappt
        got = a.parse_toppreise_product(page("28 TB " + "N" * 700 + " ab CHF 955.00"), 28)
        self.assertLessEqual(len(got["name"]), 120)

    # --- Discover
    def disc(self, files, **kw):
        import shutil
        root = os.path.join(self.d, "appdata")
        shutil.rmtree(root, ignore_errors=True)
        for rel, content in files.items():
            write(os.path.join(root, rel), content)
        return a.Discover(roots=[root], **kw)

    def test_tautulli_nur_mit_pms_oder_namen(self):
        gen = "[General]\nhttp_port = 8181\nhttp_root = /x\napi_key = 0000lookalike0000000000000aaaa\n"
        d = self.disc({"headphones/config.ini": gen, "lazylibrarian/config.ini": gen, "mylar3/config.ini": gen,
                       "irgendwas/config.ini": gen,
                       "tt/config.ini": gen + "[PMS]\npms_ip = x\n",
                       "tautulli-alt/config.ini": gen,
                       "headphones-mit-pms/config.ini": gen + "[PMS]\n"})
        got = {(s["service"], s["folder"]) for s in d.scan()["services"]}
        self.assertEqual(got, {("tautulli", "tt"), ("tautulli", "tautulli-alt")})
        # Ordnername «headphones» auch mit [PMS]: ausgeschlossen (kein Tautulli-Ordnername)
        self.assertNotIn("headphones-mit-pms", {f for _, f in got})

    def test_partial_nur_bei_abgeschnittenem_dienstordner(self):
        key = "<Config><Port>8989</Port><ApiKey>0000sonarrfixture000000000000aaa</ApiKey><InstanceName>Sonarr</InstanceName></Config>"
        files = {f"nextcloud/data/f{i}.txt": "x" for i in range(30)}
        files.update({f"gross-sonarr/zz{i}.txt": "x" for i in range(30)})
        with patch.object(a, "DISCOVER_MAX_ENTRIES", 10):
            res = self.disc(files).scan()
        self.assertEqual(res["services"], [])
        self.assertTrue(res["partial"])                                 # «gross-sonarr» sieht nach Dienst aus und wurde abgeschnitten
        # Nur ein fremder Ordner (nextcloud) abgeschnitten: kein partial
        with patch.object(a, "DISCOVER_MAX_ENTRIES", 10):
            res = self.disc({f"nextcloud/data/f{i}.txt": "x" for i in range(30)}, cache_s=0).scan()
        self.assertFalse(res["partial"])
        # Gefundener Dienst, Rest des Ordners gross: kein partial
        one = {"sonarr/config.xml": key}
        one.update({f"sonarr/gross/zz{i}": "x" for i in range(200)})
        with patch.object(a, "DISCOVER_MAX_ENTRIES", 50):
            res = self.disc(one).scan()
        self.assertFalse(res["partial"])
        self.assertEqual([s["code"] for s in res["services"]], ["ok"])

    def test_datenbank_ordner_werden_nicht_durchsucht(self):
        files = {"postgres14/PG_VERSION": "14", "postgres14/pgdata/config.xml": "<Config><Port>8989</Port></Config>",
                 "maria/mysql/x": "x", "maria/data/config.xml": "<Config/>",
                 "immich/model-cache/config.xml": "<Config/>"}
        files.update({f"postgres14/base/{i}/f": "x" for i in range(40)})
        with patch.object(a, "DISCOVER_MAX_ENTRIES", 10):
            res = self.disc(files).scan()
        self.assertEqual(res["services"], [])
        self.assertFalse(res["partial"])

    def test_ordner_nicht_lesbar(self):
        d = self.disc({"sonarr/config/config.xml": "<Config/>", "radarr/config.xml": "<Config/>", "tautulli/config.ini": "x",
                       "fremd/config.xml": "<Config/>", "seerr-x/settings.json": "{}", "plex-meta-manager/a": "x"})
        real = os.scandir

        def deny(path="."):
            if os.path.basename(str(path)) in ("sonarr", "tautulli", "seerr-x", "plex-meta-manager", "fremd"):
                raise PermissionError(13, "Permission denied", str(path))
            return real(path)
        with patch.object(a.os, "scandir", deny):
            res = d.scan()
        by = {(s["service"], s["folder"]): s for s in res["services"]}
        for k in (("sonarr", "sonarr"), ("tautulli", "tautulli"), ("seerr", "seerr-x")):
            self.assertEqual(by[k]["code"], "unreadable", k)
            self.assertIsNone(by[k]["apiKey"])
            self.assertIn("PUID=0", by[k]["note"])
        self.assertNotIn("fremd", {f for _, f in by})                   # unbekannter Name: nichts erfunden
        self.assertNotIn("plex-meta-manager", {f for _, f in by})       # Zusatzwerkzeug, kein Plex
        self.assertEqual(by[("radarr", "radarr")]["code"], "broken")    # lesbar, aber ohne Schlüssel
        self.assertNotIn(self.d, json.dumps(res))

    def test_zeitbudget(self):
        files = {f"sonarr{i:02d}/config.xml": "<Config><Port>8989</Port><ApiKey>0000sonarrfixture000000000000aaa</ApiKey></Config>"
                 for i in range(20)}
        tick = {"t": 0.0}

        def clock():
            tick["t"] += 1.0
            return tick["t"]
        res = self.disc(files, budget=8.0, clock=clock).scan()
        self.assertTrue(res["partial"])
        self.assertTrue(0 < len(res["services"]) < 20)
        self.assertEqual(a.DISCOVER_BUDGET_S, 8.0)
        full = self.disc(files, budget=100.0).scan()                    # genug Zeit: vollständig
        self.assertFalse(full["partial"])
        self.assertEqual(len(full["services"]), 20)

    def test_ergebnis_ohne_schluessel_wird_60_s_gemerkt(self):
        d = self.disc({"sonarr/config.xml": "<Config><Port>8989</Port><ApiKey>0000sonarrfixture000000000000aaa</ApiKey></Config>"})
        first = d.scan(with_keys=False)
        write(os.path.join(self.d, "appdata", "radarr", "config.xml"), "<Config><Port>7878</Port><ApiKey>0000radarrfixture000000000000bbb</ApiKey></Config>")
        self.assertEqual(d.scan(with_keys=False)["services"], first["services"])    # aus dem Zwischenspeicher
        self.assertEqual(len(d.scan(with_keys=True)["services"]), 2)               # mit Schlüsseln immer frisch
        self.assertEqual(len(a.Discover(roots=d.explicit).scan(with_keys=False)["services"]), 2)
        self.assertEqual(a.DISCOVER_CACHE_S, 60)

    def test_keys_parameter_und_wirksamer_zustand(self):
        d = self.disc({"sonarr/config.xml": "<Config><Port>8989</Port><ApiKey>0000sonarrfixture000000000000aaa</ApiKey></Config>"})
        srv = Server115(discover=d)
        try:
            for off in ("0", "false", "no", "off", "FALSE", "Nein"):
                code, body, _ = srv.get(f"/api/discover?keys={off}")
                self.assertEqual(code, 200)
                self.assertFalse(body["keys"], off)
                self.assertNotIn("0000sonarr", json.dumps(body))
            code, body, _ = srv.get("/api/discover?keys=1")
            self.assertTrue(body["keys"])
            self.assertIn("0000sonarrfixture000000000000aaa", json.dumps(body))
            code, body, _ = srv.get("/api/discover")
            self.assertTrue(body["keys"])
            with patch.object(a, "DISCOVER_KEYS", False):
                code, body, _ = srv.get("/api/discover")
            self.assertFalse(body["keys"])
        finally:
            srv.close()

    def test_emby_und_altes_jellyfin_port_aus_system_xml(self):
        d = self.disc({"emby/config/system.xml": "<ServerConfiguration><HttpServerPortNumber>8920</HttpServerPortNumber></ServerConfiguration>",
                       "emby2/config/system.xml": "<ServerConfiguration/>",
                       "jellyfin-alt/config/system.xml": "<ServerConfiguration><HttpServerPortNumber>8097</HttpServerPortNumber></ServerConfiguration>"})
        by = {s["folder"]: s for s in d.scan()["services"]}
        self.assertEqual((by["emby"]["port"], by["emby"]["variant"], by["emby"]["portSource"]), (8920, "emby", "config"))
        self.assertEqual((by["emby2"]["port"], by["emby2"]["portSource"]), (8096, "default"))
        self.assertEqual((by["jellyfin-alt"]["port"], by["jellyfin-alt"]["variant"], by["jellyfin-alt"]["code"]),
                         (8097, "jellyfin", "jellyfin_key"))
        self.assertIsNone(by["emby"]["apiKey"])


class Haertung1161Test(unittest.TestCase):
    """1.16.1 Härtung: Sicherheits-Kopfzeilen, CSP mit Skript-Hash, /api/hello-Bremse, einfache Tokens, Cookie-Schwärzung,
    Verbindungsgrenze je Absender (alles lokal mit erfundenen Daten)."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.old = a.CONFIG, os.environ.pop("NZBLAB_AGENT_TOKEN", None)
        a.CONFIG = self.d
        a.AGENT_ID["v"] = None

    def tearDown(self):
        import shutil
        a.CONFIG = self.old[0]
        a.AGENT_ID["v"] = None
        os.environ.pop("NZBLAB_AGENT_TOKEN", None)
        if self.old[1] is not None:
            os.environ["NZBLAB_AGENT_TOKEN"] = self.old[1]
        shutil.rmtree(self.d, ignore_errors=True)
    def test_json_kopfzeilen(self):
        srv = Server115()
        try:
            for path, tok in (("/api/ping", None), ("/api/info", "geheim"), ("/api/now", "falsch")):
                code, _, h = srv.get(path, tok=tok)
                self.assertEqual(h["Cache-Control"], "no-store", path)
                self.assertEqual(h["X-Content-Type-Options"], "nosniff", path)
                self.assertEqual(h["X-Frame-Options"], "DENY", path)
                self.assertEqual(h["Referrer-Policy"], "no-referrer", path)
                self.assertIn("frame-ancestors 'none'", h["Content-Security-Policy"], path)
                self.assertNotIn("Python", h["Server"], path)
                self.assertEqual(h.get_all("Cache-Control"), ["no-store"], path)
            code, _, h = srv.get("/api/discover")                       # eigener no-store: nur einmal gesendet
            self.assertEqual(h.get_all("Cache-Control"), ["no-store"])
        finally:
            srv.close()

    def test_csp_mit_skript_hash_statt_unsafe_inline(self):
        import base64, hashlib, re
        srv = Server115()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/") as r:
                csp, html, xfo = r.headers["Content-Security-Policy"], r.read().decode(), r.headers["X-Frame-Options"]
        finally:
            srv.close()
        self.assertEqual(xfo, "DENY")
        script_src = re.search(r"script-src ([^;]+);", csp).group(1)
        self.assertNotIn("unsafe-inline", script_src)
        scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
        self.assertEqual(len(scripts), 1)
        want = "'sha256-" + base64.b64encode(hashlib.sha256(scripts[0].encode()).digest()).decode() + "'"
        self.assertEqual(script_src.strip(), want)
        self.assertNotRegex(html, r"<[^>]+\son[a-z]+\s*=")              # keine Inline-Handler (würde die CSP blockieren)
        self.assertNotIn("javascript:", html.replace('kein «javascript:»', ""))
        for part in ("default-src 'none'", "connect-src 'self'", "frame-ancestors 'none'", "base-uri 'none'", "form-action 'none'"):
            self.assertIn(part, csp)

    def test_csp_hash_folgt_der_datei_und_crlf(self):
        p = os.path.join(self.d, "w.html")
        write(p, "<p>x</p><script>let a = 1;\r\nlet b = 2;</script>")
        body, csp = a.web_page(p)
        import base64, hashlib
        h = base64.b64encode(hashlib.sha256(b"let a = 1;\nlet b = 2;").digest()).decode()
        self.assertIn(f"'sha256-{h}'", csp)
        write(p, "<p>ohne Skript</p>")
        os.utime(p, ns=(1, 2))                                          # andere Zeit: neu lesen
        body, csp = a.web_page(p)
        self.assertIn("script-src 'none'", csp)
        self.assertIn(b"ohne Skript", body)

    def test_hello_bremse(self):
        srv = Server115(hello_limiter=a.HelloLimiter(max_calls=3))
        try:
            codes = [srv.get("/api/hello?nonce=" + "0" * 32, tok=None)[0] for _ in range(4)]
            self.assertEqual(codes, [200, 200, 200, 429])
            code, body, h = srv.get("/api/hello?nonce=" + "0" * 32, tok=None)
            self.assertEqual(code, 429)
            self.assertGreaterEqual(int(h["Retry-After"]), 1)
            self.assertNotIn("proof", body)
        finally:
            srv.close()
        lim = a.HelloLimiter(max_calls=2, window=60)
        self.assertEqual([lim.allow("x", now=0), lim.allow("x", now=1), lim.allow("y", now=1)], [0, 0, 0])
        self.assertGreater(lim.allow("x", now=2), 0)
        self.assertEqual(lim.allow("x", now=61), 0)                     # nach einer Minute wieder frei
        # Review 1.16.1: bei sehr vielen Absendern höchstens einmal pro Sekunde aufräumen (nicht bei jeder Anfrage)
        lim = a.HelloLimiter(max_calls=2, window=60)
        lim.calls = {f"ip{i}": [100.0] for i in range(5001)}
        lim.allow("neu", now=100.5)
        self.assertEqual(lim._pruned, 100.5)
        lim.calls["alt"] = [0.0]                                        # abgelaufen, aber erst nach einer Sekunde weg
        lim.allow("neu2", now=101.0)
        self.assertIn("alt", lim.calls)
        lim.allow("neu3", now=101.6)
        self.assertNotIn("alt", lim.calls)

    def test_sicherheits_kopfzeilen_auch_bei_send_error(self):
        srv = Server115()
        try:
            for method in ("HEAD", "PUT"):
                req = urllib.request.Request(f"http://127.0.0.1:{srv.port}/api/ping", method=method)
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(req, timeout=5)
                h = cm.exception.headers
                self.assertEqual(cm.exception.code, 501)
                self.assertEqual(h["Cache-Control"], "no-store")
                self.assertEqual(h["X-Content-Type-Options"], "nosniff")
                self.assertEqual(h["X-Frame-Options"], "DENY")
                self.assertIn("default-src 'none'", h["Content-Security-Policy"])
                self.assertEqual(h["Server"], "NASlab-Agent")
                cm.exception.close()
            # Browser-Seite: eigene CSP und Cache-Control, keine doppelten Kopfzeilen
            with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/", timeout=5) as r:
                self.assertEqual(len(r.headers.get_all("Content-Security-Policy")), 1)
                self.assertEqual(r.headers.get_all("Cache-Control"), ["no-cache"])
                self.assertIn("script-src 'sha256-", r.headers["Content-Security-Policy"])
        finally:
            srv.close()

    def test_einfacher_token_abgelehnt(self):
        import contextlib, io
        for bad in ("ab" * 16, "1234" * 8, "a" * 40):
            os.environ["NZBLAB_AGENT_TOKEN"] = bad
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(a.token(), "", bad)
            self.assertIn("zu einfach", a.TOKEN_STATE["error"])
            self.assertNotIn(bad, out.getvalue())
        os.environ.pop("NZBLAB_AGENT_TOKEN")
        write(f"{self.d}/token.txt", "xy" * 20)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(a.token(), "")
        self.assertIn("zu einfach", a.TOKEN_STATE["error"])
        with open(f"{self.d}/token.txt") as f:
            self.assertEqual(f.read(), "xy" * 20)                       # nie überschrieben
        # Erzeugte Standard-Tokens bestehen die Prüfung immer
        for _ in range(200):
            self.assertIsNone(a._token_weak(a.secrets.token_urlsafe(24)))

    def test_verbindungsgrenze_je_absender(self):
        import socket
        with patch.object(a, "MAX_CONN_PER_IP", 3):
            s = a.make_server("127.0.0.1", 0, a.make_handler(a.Store(":memory:"), lambda: {}, "geheim"))
            threading.Thread(target=s.serve_forever, daemon=True).start()
            port = s.server_address[1]
            held = []
            try:
                for _ in range(3):                                      # drei halbe Anfragen halten je einen Faden
                    c = socket.create_connection(("127.0.0.1", port), timeout=5)
                    c.sendall(b"GET /api/ping HTTP/1.1\r\n")
                    held.append(c)
                time.sleep(0.3)
                extra = socket.create_connection(("127.0.0.1", port), timeout=5)
                extra.sendall(b"GET /api/ping HTTP/1.0\r\n\r\n")
                self.assertEqual(extra.recv(100), b"")                  # sofort geschlossen
                extra.close()
                held.pop().close()
                time.sleep(0.3)
                ok = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=5))
                self.assertTrue(ok["ok"])
            finally:
                for c in held:
                    c.close()
                s.shutdown()
                s.server_close()


class AuditLauf2Test(unittest.TestCase):
    """1.16.1 Befunde aus Audit Lauf 2 (needs_validation, vorsorglich behoben): Sammler und Absturzberichte."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.old = a.CONFIG, os.environ.pop("NZBLAB_AGENT_TOKEN", None)
        a.CONFIG = self.d
        a.AGENT_ID["v"] = None

    def tearDown(self):
        import shutil
        a.CONFIG = self.old[0]
        a.AGENT_ID["v"] = None
        os.environ.pop("NZBLAB_AGENT_TOKEN", None)
        if self.old[1] is not None:
            os.environ["NZBLAB_AGENT_TOKEN"] = self.old[1]
        shutil.rmtree(self.d, ignore_errors=True)
    def test_cookie_zeile_ganz_geschwaerzt(self):
        out = a.redact_secrets("Cookie: sid=AAAA; csrftoken=BBBB; theme=dark\nnaechste Zeile")
        self.assertNotIn("AAAA", out)
        self.assertNotIn("BBBB", out)
        self.assertIn("naechste Zeile", out)
        self.assertNotIn("CCCC", a.redact_secrets("set-cookie: x=CCCC; Path=/"))
        self.assertNotIn("DDDD", a.redact_log("Cookie: a=DDDD; b=EEEE"))

    def test_absturzbericht_alle_felder_geschwaerzt_und_kurz(self):
        st = a.CrashStore(os.path.join(self.d, "crashes"))
        st.add({"trace": "boom", "kind": "crash token=GEHEIM123", "version": "v" * 5000, "android": "Bearer abcdefghijkl",
                "time": "2026-11-08", "device": "Cookie: sid=XYZ; b=QQQ"})
        r = st.list(1)[0]
        dump = json.dumps(r)
        for secret in ("GEHEIM123", "abcdefghijkl", "XYZ", "QQQ"):
            self.assertNotIn(secret, dump)
        self.assertEqual(len(r["version"]), 200)
        self.assertEqual(r["trace"], "boom")

    def test_readme_in_freigabe_begrenzt_und_kaputtes_utf8(self):
        d = os.path.join(self.d, "share", "backup")
        os.makedirs(d)
        with open(os.path.join(d, "README"), "wb") as f:
            f.write(b"\xff\xfe" * 10 + b"x" * 100)
        self.assertIsNone(a.detect_repo(d))                              # kein UnicodeDecodeError mehr
        with open(os.path.join(d, "README"), "wb") as f:
            f.write(b"This is a Borg Backup repository.\n")
            f.truncate(256 * 1024 * 1024)                               # dünn besetzt, 256 MiB
        with patch.object(a, "read", side_effect=AssertionError("ganze Datei gelesen")):
            self.assertEqual(a.detect_repo(d), "borg")
        bad = os.path.join(self.d, "kaputt.txt")
        with open(bad, "wb") as f:
            f.write(b"\xff\xff")
        self.assertEqual(a.read(bad, "std"), "std")

    def test_email_regel_linear(self):
        t0 = time.monotonic()
        a.redact_log("error " + "a" * 200000)
        a.redact_log("error " + "a." * 100000)
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertEqual(a.redact_log("mail an max.muster@example.com ging"), "mail an <email> ging")

    def test_lan_flut_neuer_macs_begrenzt(self):
        lan = a.LanScan(os.path.join(self.d, "dev.db"), lambda *x: None)
        msgs = []
        lan.notify = lambda t, x: msgs.append(t)
        rounds = iter([{"aa:00:00:00:00:01": "192.168.1.2"}] * 2 +
                      [{f"02:00:00:00:{i // 256:02x}:{i % 256:02x}": f"192.168.1.{i % 250 + 2}" for i in range(300)}] * 2)
        with patch.object(lan, "available", return_value=True), patch.object(lan, "arp", side_effect=lambda: next(rounds)), \
                patch.object(a.time, "sleep"), patch.object(lan, "lookup", return_value=""), patch.object(a.socket, "socket"):
            lan.scan()                                                  # erster Durchgang: ein Gerät, keine Meldung
            lan.scan()                                                  # 300 gefälschte MACs
        self.assertEqual(len(lan.devices()), 1 + lan.MAX_NEW)
        self.assertEqual(msgs.count("Neues Gerät im Heimnetz"), lan.MAX_ALERTS)
        self.assertEqual(msgs.count("Viele neue Geräte im Heimnetz"), 1)

    def test_lan_erster_durchgang_ohne_grenze_von_64(self):
        # Review 1.16.1: Netz mit 100 Geräten. Der erste Durchgang merkt sich alle, der zweite meldet nichts als «neu»
        lan = a.LanScan(os.path.join(self.d, "dev2.db"), lambda *x: None)
        msgs = []
        lan.notify = lambda t, x: msgs.append(t)
        net = {f"02:00:00:00:00:{i:02x}": f"192.168.1.{i + 2}" for i in range(100)}
        rounds = iter([net] * 4)
        with patch.object(lan, "available", return_value=True), patch.object(lan, "arp", side_effect=lambda: next(rounds)), \
                patch.object(a.time, "sleep"), patch.object(lan, "lookup", return_value=""), patch.object(a.socket, "socket"):
            lan.scan()
            lan.scan()
        self.assertEqual(len(lan.devices()), 100)
        self.assertEqual(msgs, [])



class AuditRestteileTest(unittest.TestCase):
    """1.16.1 Audit Restteile: WireGuard, Duplikate, Auslöser ohne Sperre, Preis-Abrufe (Weiterleitungen, Grösse, Links)."""
    PRIV = "cPrIvAtEkEyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    PSK = "pReShArEdAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    PUB1 = "HaNdYpUbLiCAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="

    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d, ignore_errors=True)

    def server(self, **kw):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(a.Store(":memory:"), lambda: {}, "geheim", **kw))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    @staticmethod
    def post(base, path, token="geheim"):
        req = urllib.request.Request(base + path, data=b"", method="POST",
                                     headers={"Authorization": f"Bearer {token}"} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    # --- WireGuard

    def test_wg_kommentar_mit_schluessel_wird_kein_name(self):
        dump = "\t".join(["wg0", self.PUB1, self.PSK, "(none)", "10.8.0.2/32", "0", "0", "0", "off"]) + "\n"
        write(f"{self.d}/wg0.conf", f"[Interface]\nPrivateKey={self.PRIV}\n[Peer]\n#PresharedKey={self.PSK}\n"
                                    f"PublicKey={self.PUB1}\n")
        write(f"{self.d}/wg1.conf", f"#alt {self.PRIV}\n[Peer]\nPublicKey={self.PUB1}\n")
        write(f"{self.d}/wg0.cfg", f'PUBLIC:1="{self.PUB1}"\nNAME:1="{self.PRIV}"\nPRIVATE:1="{self.PRIV}"\n')
        r = a.wireguard_status(run=lambda: (0, dump), conf_dir=self.d, now=1)
        text = json.dumps(r)
        for secret in (self.PRIV, self.PSK, self.PRIV[:20], self.PSK[:20]):
            self.assertNotIn(secret, text)
        self.assertIsNone(r["interfaces"][0]["peers"][0]["name"])

    def test_wg_gewoehnliche_namen_bleiben(self):
        # Review 1.16.1: «privat…» oder «Upskill» sind keine Schlüssel; nur «Private Key», «Preshared», «PSK», Base64-Folgen
        for name in ("Mein privater Laptop", "Private Handy", "Upskill-PC", "Handy Anna"):
            self.assertEqual(a._wg_label(name), name, name)
        for name in ("PrivateKey = x", "private_key", "PSK Handy", f"alt {self.PRIV}"):
            self.assertIsNone(a._wg_label(name), name)

    def test_wg_konfiguration_begrenzt_gelesen(self):
        with open(f"{self.d}/gross.conf", "wb") as f:
            f.write(b"[Peer]\n#Handy\nPublicKey=" + self.PUB1.encode() + b"\n")
            f.truncate(64 * 1024 * 1024)                                   # dünn besetzt, 64 MiB
        self.assertEqual(len(a._wg_read(f"{self.d}/gross.conf")), a.WG_CONF_MAX)
        self.assertEqual(a.wg_names(self.d), {self.PUB1: "Handy"})

    def test_wg_fehler_ohne_ausgabe_im_text(self):
        class Boom(str):
            def splitlines(self):
                raise ValueError(f"kaputt {a_priv}")
        a_priv = self.PRIV
        r = a.wireguard_status(run=lambda: (0, Boom("x")), conf_dir=self.d)
        self.assertEqual((r["available"], r["reason"]), (False, "error"))
        self.assertNotIn(self.PRIV, json.dumps(r))

    # --- Duplikate

    def test_pruefsumme_folgt_keinem_symlink_und_keiner_pipe(self):
        root = os.path.join(self.d, "root")
        os.makedirs(root)
        secret = os.path.join(self.d, "token.txt")
        write(secret, "GEHEIM" * 10)
        write(os.path.join(root, "echt.bin"), "GEHEIM" * 10)
        os.symlink(secret, os.path.join(root, "link.bin"))
        with self.assertRaises(OSError):
            a.partial_hash(os.path.join(root, "link.bin"), 60, root)
        with self.assertRaises(OSError):
            a.partial_hash(secret, 60, root)                              # ausserhalb der Freigaben
        os.mkfifo(os.path.join(root, "pipe.bin"))
        t0 = time.monotonic()
        with self.assertRaises(OSError):
            a.partial_hash(os.path.join(root, "pipe.bin"), 60, root)      # vorher: open() hing für immer
        self.assertLess(time.monotonic() - t0, 2)
        self.assertTrue(a.partial_hash(os.path.join(root, "echt.bin"), 60, root))
        # Über den Index: Symlink und Pipe gelten als nicht lesbar («!»), keine Gruppe mit der echten Datei
        ix = a.FileIndex(os.path.join(self.d, "i.db"), root=root, exclude=set())
        ix.build()
        with ix.lock:
            rows = ix.db.execute("SELECT p, size, mtime FROM files WHERE dir=0").fetchall()
        self.assertEqual({r[0] for r in rows}, {"echt.bin", "link.bin", "pipe.bin"})
        ix._hash_run(rows)
        with ix.lock:
            hs = dict(ix.db.execute("SELECT p, h FROM hashes").fetchall())
        self.assertEqual((hs["link.bin"], hs["pipe.bin"]), ("!", "!"))
        self.assertNotEqual(hs["echt.bin"], "!")
        self.assertIsNone(ix.hash_error)

    # --- Auslöser

    def test_speedtest_nur_einmal_gleichzeitig(self):
        base = self.server()
        started, release = threading.Event(), threading.Event()

        def slow():
            started.set()
            release.wait(5)
            return {"t": 1, "ping_ms": 1, "down_mbit": 1.0, "up_mbit": 1.0}
        res = {}
        with patch.object(a, "speedtest", side_effect=slow):
            t = threading.Thread(target=lambda: res.update(first=self.post(base, "/api/speedtest")))
            t.start()
            self.assertTrue(started.wait(5))
            code, body = self.post(base, "/api/speedtest")
            release.set()
            t.join(10)
        self.assertEqual(code, 409)
        self.assertIn("läuft schon", body["error"])
        self.assertEqual(res["first"][0], 200)
        self.assertEqual(self.post(base, "/api/speedtest", token=None)[0], 401)
        self.assertFalse(a.SPEED_LOCK.locked())

    def test_index_und_geraetesuche_nie_doppelt(self):
        root = os.path.join(self.d, "root")
        os.makedirs(root)
        ix = a.FileIndex(os.path.join(self.d, "i.db"), root=root, exclude=set())
        calls, gate = [], threading.Event()
        with patch.object(ix, "_build", side_effect=lambda: (calls.append(1), gate.wait(5))):
            ts = [threading.Thread(target=ix.build) for _ in range(5)]
            for t in ts:
                t.start()
            time.sleep(0.2)
            gate.set()
            for t in ts:
                t.join(5)
        self.assertEqual(len(calls), 1)
        lan = a.LanScan(os.path.join(self.d, "dev.db"), lambda *x: None)
        scans, gate2 = [], threading.Event()
        with patch.object(lan, "available", return_value=True), \
                patch.object(lan, "_scan", side_effect=lambda: (scans.append(1), gate2.wait(5))):
            ts = [threading.Thread(target=lan.scan) for _ in range(5)]
            for t in ts:
                t.start()
            time.sleep(0.2)
            gate2.set()
            for t in ts:
                t.join(5)
        self.assertEqual(len(scans), 1)
        # HTTP: läuft schon → 202 mit started=false (die App zeigt weiter «Suche gestartet»)
        lan.running = True
        ix.state["running"] = True
        base = self.server(index=ix, lan=lan)
        self.assertEqual(self.post(base, "/api/devices/scan"), (202, {"started": False, "running": True}))
        self.assertEqual(self.post(base, "/api/files/refresh"), (202, {"started": False, "running": True}))
        self.assertEqual(self.post(base, "/api/files/refresh", token="falsch")[0], 401)

    # --- Preise

    def test_nur_oeffentliche_https_adressen(self):
        pub = lambda h: ["93.184.216.34"]                                   # noqa: E731
        self.assertTrue(a.public_https_url("https://www.toppreise.ch/x", resolve=pub))
        self.assertFalse(a.public_https_url("http://www.toppreise.ch/x", resolve=pub))
        self.assertFalse(a.public_https_url("https://" + "user:pw" + "@" + "www.toppreise.ch/x", resolve=pub))
        for ip in ("192.168.1.1", "127.0.0.1", "10.0.0.5", "169.254.169.254", "100.64.0.1", "::1", "fe80::1", "::ffff:192.168.1.1", "0.0.0.0",
                   "64:ff9b::c0a8:101", "64:ff9b::7f00:1"):                     # NAT64 mit privater IPv4 (Review)
            self.assertFalse(a.public_host("x", resolve=lambda h, ip=ip: [ip]), ip)
        self.assertFalse(a.public_host("x", resolve=lambda h: ["93.184.216.34", "192.168.1.2"]))   # eine private reicht
        self.assertTrue(a.public_host("x", resolve=lambda h: ["64:ff9b::5db8:d822"]))           # NAT64 auf öffentliche IPv4
        self.assertFalse(a.public_host("x", resolve=lambda h: (_ for _ in ()).throw(OSError("dns"))))  # DNS-Fehler: zu
        self.assertFalse(a.public_host("localhost"))
        with self.assertRaises(urllib.error.URLError):
            a.http_get("http://127.0.0.1:1/robots.txt")
        with self.assertRaises(urllib.error.URLError):
            a._PublicRedirect().redirect_request(urllib.request.Request("https://www.toppreise.ch/"), None, 302, "Found", {},
                                                 "http://192.168.1.1/admin")

    def test_weiterleitung_ins_heimnetz_blockiert(self):
        from http.server import BaseHTTPRequestHandler
        hits = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *x):
                pass

            def do_GET(self):
                hits.append(self.path)
                if self.path == "/start":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/intern")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"intern")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/start"
            with patch.object(a, "public_https_url", side_effect=lambda u, resolve=None: u.endswith("/start")):
                with self.assertRaises(urllib.error.URLError):
                    a.http_get(url)
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(hits, ["/start"])

    def test_seite_begrenzt_und_mit_frist(self):
        import io
        self.assertEqual(len(a._read_capped(io.BytesIO(b"x" * 5_000_000), 4_000_000, time.monotonic() + 10)), 4_000_000)

        class Slow:
            def read(self, n):
                return b"x"
        with self.assertRaises(TimeoutError):
            a._read_capped(Slow(), 4_000_000, time.monotonic() - 1)

    def test_links_aus_fremden_seiten_nur_https(self):
        self.assertEqual(a.safe_link("javascript:alert(1)", "https://f"), "https://f")
        self.assertEqual(a.safe_link("intent://x#Intent;end", "https://f"), "https://f")
        self.assertEqual(a.safe_link("https://geizhals.de/a.html", "https://f"), "https://geizhals.de/a.html")
        html = ('<article class="galleryview__item"><a class="galleryview__name-link" title="WD Red Plus 8TB" '
                'href="javascript:alert(1)">x</a><span class="galleryview__price-link">€ 200,00</span></article>')
        self.assertEqual(a.parse_geizhals(html, 8)[0]["link"], "https://geizhals.de")
        page = ('<meta property="og:url" content="javascript:/preisvergleich/x">'
                '<meta property="og:title" content="Seagate IronWolf 8 TB ab CHF 200.00 bei Toppreise.ch">')
        self.assertIsNone(a.parse_toppreise_product(page, 8))


class Agent118Test(unittest.TestCase):
    """1.18.0 (Audit 12.11.): M1 chown nur im eigenen /config, M2 Syslog in «Heute», M3 Heimnetz-Suche aus, N2, N5."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.old = a.CONFIG, os.environ.get("PUID"), os.environ.get("PGID")
        a.CONFIG = self.d
        os.environ["PUID"], os.environ["PGID"] = "65534", "65534"

    def tearDown(self):
        import shutil
        a.CONFIG = self.old[0]
        for k, v in zip(("PUID", "PGID"), self.old[1:]):
            if v is not None:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)
        a.PRIV_STATE["root_reason"] = ""
        shutil.rmtree(self.d, ignore_errors=True)

    def _drop(self):
        """drop_privileges ohne echten Benutzerwechsel (Rückgabe, Besitzer der Dateien prüft der Test)."""
        with patch.object(a.os, "setgroups"), patch.object(a.os, "setgid"), patch.object(a.os, "setuid"):
            return a.drop_privileges()

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "nur als root prüfbar")
    def test_m1_fremde_dateien_bleiben_unberuehrt(self):
        write(f"{self.d}/postgres/data/PG_VERSION", "16")
        write(f"{self.d}/plex/Preferences.xml", "x")
        write(f"{self.d}/token.txt", "t")
        write(f"{self.d}/crashes/1.json", "{}")
        os.chmod(self.d, 0o777)
        for p in (f"{self.d}/postgres", f"{self.d}/postgres/data", f"{self.d}/postgres/data/PG_VERSION", f"{self.d}/plex",
                  f"{self.d}/plex/Preferences.xml"):
            os.lchown(p, 999, 999)
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            who = self._drop()
        self.assertEqual(who, (65534, 65534))
        for p in ("postgres", "postgres/data", "postgres/data/PG_VERSION", "plex", "plex/Preferences.xml"):
            self.assertEqual(os.lstat(f"{self.d}/{p}").st_uid, 999, p)          # fremde Dateien unverändert
        for p in ("token.txt", "crashes", "crashes/1.json"):
            self.assertEqual(os.lstat(f"{self.d}/{p}").st_uid, 65534, p)        # eigene gehören dem Agenten
        self.assertIn("WARNUNG", out.getvalue())
        self.assertFalse(os.path.exists(f"{self.d}/{a.CONFIG_MARKER}"))         # fremder Ordner wird nicht als «eigen» markiert

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "nur als root prüfbar")
    def test_m1_eigener_und_leerer_ordner_wird_uebernommen(self):
        write(f"{self.d}/token.txt", "t")
        write(f"{self.d}/history.db-wal", "x")
        write(f"{self.d}/prices-CH.json", "{}")
        self.assertEqual(a.config_is_own(self.d), (True, []))
        self.assertEqual(self._drop(), (65534, 65534))
        for p in ("token.txt", "history.db-wal", "prices-CH.json", a.CONFIG_MARKER):
            self.assertEqual(os.lstat(f"{self.d}/{p}").st_uid, 65534, p)
        # Nach-Audit: die Markierung allein macht den Ordner nicht «eigen»; liegen später fremde Namen darin, gilt er als fremd
        write(f"{self.d}/unterordner/x", "x")
        self.assertEqual(a.config_is_own(self.d), (False, ["unterordner"]))
        empty = tempfile.mkdtemp()
        self.assertEqual(a.config_is_own(empty), (True, []))
        os.rmdir(empty)

    def test_nachaudit_markierung_nicht_faelschbar(self):
        # /config war beim ersten Start leer (z. B. ganzes appdata) und bekam die Markierung; später fremde Container-Daten
        write(f"{self.d}/{a.CONFIG_MARKER}", "x")
        write(f"{self.d}/postgres/data/PG_VERSION", "16")
        self.assertEqual(a.config_is_own(self.d), (False, ["postgres"]))

    def test_nachaudit_sshd_benutzer_geschwaerzt(self):
        for line, name in (("Failed password for bob from 10.0.0.5 port 22 ssh2", "bob"),
                           ("Accepted publickey for alice from 10.0.0.5 port 22", "alice"),
                           ("Failed password for invalid user mallory from 10.0.0.5", "mallory")):
            out = a.redact_log(line)
            self.assertNotIn(name, out, out)
            self.assertNotIn("10.0.0.5", out)

    def test_m2_vm_befund_benutzer_in_pam_zeilen(self):
        r = a.redact_log
        for line, name in (("PAM: authentication failure for bob from 10.1.2.3", "bob"),
                           ("pam_unix(sshd:auth): authentication failure; logname=carl uid=0 euid=0 tty=ssh ruser=dora rhost=host.example.org", "carl"),
                           ("pam_unix(sshd:auth): authentication failure; logname= uid=0 tty=ssh ruser=dora rhost=10.1.2.3 user=bob", "dora"),
                           ("Failed password for bob from 10.1.2.3 port 22 ssh2", "bob"),
                           ("Accepted password for bob from 10.1.2.3 port 22 ssh2", "bob"),
                           ("pam_unix(sudo:session): session opened for user bob(uid=1000) by (uid=0)", "bob"),
                           ("Failed password for invalid user bob from 10.1.2.3", "bob"),
                           ("Invalid user bob from 10.1.2.3 port 5", "bob"),
                           ("error: maximum authentication attempts exceeded for bob from 10.1.2.3", "bob")):
            out = r(line)
            self.assertNotIn(name, out, out)
            self.assertNotIn("10.1.2.3", out)
            self.assertNotIn("example.org", out)
        # Überschwärzung: «failed» ist kein Benutzer
        self.assertEqual(r("login failed for user=bob"), "login failed for user=<user>")
        self.assertEqual(r("login failed"), "login failed")
        self.assertEqual(r("user not found"), "user not found")
        # Gegenbeispiele: gewöhnlicher Text bleibt
        self.assertEqual(r("Reading for the first time from disk"), "Reading for the first time from disk")
        self.assertEqual(r("Connection closed for nothing from the end"), "Connection closed for nothing from the end")
        self.assertEqual(r("authentication failure; logname= uid=0"), "authentication failure; logname= uid=<user>")

    def test_ntfy_nur_kritisch_standard(self):
        sent, events = [], []
        with patch.object(a, "ntfy", lambda t, x, tags="warning", priority="high": sent.append((t, priority)) or True), \
             patch.object(a, "EVENT_SINK", lambda k, l, t, x: events.append(t)):
            with patch.object(a, "NTFY_ALL", False):
                a.alerter("array", "err", critical=True)("Festplatte ausgefallen", "x")
                a.alerter("lan", "warn")("Neues Gerät im Heimnetz", "x")
                a.alerter("prices", "info")("Platte günstig: 4 TB", "x")
                a.alerter("array", "err", critical=True)("Array läuft wieder", "x", calm=True)
                self.assertEqual([t for t, _ in sent], ["Festplatte ausgefallen"])
            self.assertEqual(len(events), 4)            # «Heute» bekommt alles
            sent.clear()
            with patch.object(a, "NTFY_ALL", True):
                a.alerter("lan", "warn")("Neues Gerät im Heimnetz", "x")
                a.alerter("array", "err", critical=True)("Array läuft wieder", "x", calm=True)
                self.assertEqual(sent, [("Neues Gerät im Heimnetz", "high"), ("Array läuft wieder", "low")])

    def test_alertgate_24h_schlimmer_entwarnung(self):
        g = a.AlertGate()
        self.assertTrue(g.allow("k", 1, now=1000))
        self.assertFalse(g.allow("k", 1, now=1000 + 3600))
        self.assertTrue(g.allow("k", 2, now=1000 + 7200))          # schlimmer
        self.assertFalse(g.allow("k", 2, now=1000 + 86000))
        self.assertTrue(g.allow("k", 2, now=1000 + 7200 + 86401))    # nach 24 Std.
        self.assertTrue(g.clear("k"))
        self.assertFalse(g.clear("k"))
        self.assertTrue(g.allow("k", 1, now=1000 + 7200 + 86402))    # Entwarnung hob die Sperre auf

    def test_arraywatch_24h_und_entwarnung(self):
        import tempfile
        sent = []
        with tempfile.TemporaryDirectory() as proc:
            w = a.ArrayWatch(lambda t, x, calm=False: sent.append(("ruhig " if calm else "") + t), proc=proc)
            def md(state="STARTED", status="DISK_OK", errors=0):
                wfile(os.path.join(proc, "mdstat"), "w", 
                    f"mdState={state}\nmdResync=0\ndiskName.1=md1p1\nrdevName.1=sdc\nrdevStatus.1={status}\nrdevNumErrors.1={errors}\n")
            md(); w.check()
            md(errors=2); w.check()
            md(errors=2); w.check()
            self.assertEqual(sent, ["Neue Plattenfehler"])
            md(errors=5); w.check()                                  # schlimmer: nochmals
            self.assertEqual(len(sent), 2)
            md(status="DISK_DSBL", errors=5); w.check()
            md(status="DISK_OK", errors=5); w.check()                # Entwarnung (ruhig)
            md(status="DISK_DSBL", errors=5); w.check()              # Sperre aufgehoben: wieder melden
            self.assertEqual(sent, ["Neue Plattenfehler", "Neue Plattenfehler", "Festplatte ausgefallen",
                                    "ruhig Festplatte wieder in Ordnung", "Festplatte ausgefallen"])

    def test_hitze_entwarnung_und_24h(self):
        store, got = a.Store(":memory:"), []
        w = a.Watcher(store, lambda t, x, calm=False: got.append(("ruhig " if calm else "") + t))
        t = 1_760_000_000
        def feed(temp, n):
            nonlocal t
            for _ in range(n):
                t += 30
                w.feed({"t": t, "cpu": 20.0, "temps": {"CPU": temp}, "disks": {}, "top": []})
        feed(97.0, 20)
        feed(60.0, 2)                                   # abgekühlt: ruhige Entwarnung, Sperre weg
        feed(97.0, 20)                                  # wieder heiss: neue Meldung
        self.assertEqual(got, ["NAS zu heiss", "ruhig NAS wieder normal", "NAS zu heiss"])

    def test_d2_hitze_zeit_beginnt_neu_wenn_unter_schwelle(self):
        store, got = a.Store(":memory:"), []
        w = a.Watcher(store, lambda t, x, calm=False: got.append(t))
        t = 1_760_000_000
        def feed(temp, n):
            nonlocal t
            for _ in range(n):
                t += 30
                w.feed({"t": t, "cpu": 20.0, "temps": {"CPU": temp}, "disks": {}, "top": []})
        feed(97.0, 2)                                   # 1 Minute heiss
        feed(a.HEAT_ALERT - 5, 2)                       # knapp darunter (noch keine Entwarnung): Zeit beginnt neu
        feed(97.0, 2 * a.HEAT_MINUTES - 2)              # fast die ganze Zeit wieder heiss, aber nicht lang genug am Stück
        self.assertEqual(got, [])
        feed(97.0, 4)
        self.assertEqual(got, ["NAS zu heiss"])

    def test_d1_ryzen_tdie_statt_tctl(self):
        h = FakeHost()
        write(f"{h.sys}/class/hwmon/hwmon7/name", "k10temp")
        write(f"{h.sys}/class/hwmon/hwmon7/temp1_label", "Tctl")
        write(f"{h.sys}/class/hwmon/hwmon7/temp1_input", "85000")
        write(f"{h.sys}/class/hwmon/hwmon7/temp2_label", "Tdie")
        write(f"{h.sys}/class/hwmon/hwmon7/temp2_input", "65000")
        os.remove(f"{h.sys}/class/hwmon/hwmon5/temp1_input")
        os.remove(f"{h.sys}/class/hwmon/hwmon5/temp2_input")
        self.assertEqual(a.Sampler(h.sys, h.proc).temps()["CPU"], 65.0)
        # N3: Tdie ohne gültigen Wert (leer/Unsinn): Tctl bleibt
        write(f"{h.sys}/class/hwmon/hwmon7/temp2_input", "x")
        self_cpu = a.Sampler(h.sys, h.proc).temps()["CPU"]
        self.assertEqual(self_cpu, 85.0)
        # nur Tctl (Ryzen 7000): Tctl zählt
        write(f"{h.sys}/class/hwmon/hwmon7/temp2_label", "Tccd1")
        self.assertEqual(a.Sampler(h.sys, h.proc).temps()["CPU"], 85.0)

    def test_m1_erkennung_fremd(self):
        write(f"{self.d}/token.txt", "t")
        write(f"{self.d}/mariadb/db.opt", "x")
        own, foreign = a.config_is_own(self.d)
        self.assertFalse(own)
        self.assertEqual(foreign, ["mariadb"])

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "nur als root prüfbar")
    def test_n2_root_weiter_mit_warnung_in_info(self):
        write(f"{self.d}/token.txt", "t")
        os.chmod(self.d, 0o700)                                         # root-eigen, Benutzer 65534 kommt nicht hin
        write(f"{self.d}/andere/datei", "x")
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            with patch.object(a.os, "lchown"):                          # chown schlägt fehl (z. B. NFS root_squash)
                self.assertIsNone(self._drop())
        w = a.privilege_warnings()
        self.assertEqual([x["code"] for x in w], ["running_as_root"])
        self.assertIn("root", w[0]["de"])
        a.PRIV_STATE["root_reason"] = ""
        self.assertEqual(a.privilege_warnings(), [])

    def test_m2_heute_ohne_logs_keine_syslog_zeilen(self):
        os.makedirs(f"{self.d}/log")
        stamp = time.strftime("%b %d %H:%M:%S", time.localtime(time.time() - 30))
        with open(f"{self.d}/log/syslog", "w") as f:
            f.write(f"{stamp} nas sshd[12]: error: Failed login for invalid user admin from 192.168.1.55 port 22 mac aa:bb:cc:dd:ee:ff "
                    "email bob@example.com\n")
            f.write(f"{stamp} nas kernel: error: cannot open /mnt/user/private/Steuern-2026.pdf\n")
        t = a.Today(a.Store(":memory:"), files_root=f"{self.d}/s", notify_dir=f"{self.d}/n", log_dir=f"{self.d}/log", docker_dir=f"{self.d}/d")
        with patch.object(a, "LOGS_ON", False):
            r = t.collect(24)
            self.assertEqual([e for e in r["items"] if e["kind"] == "syslog"], [])
            self.assertFalse(r["sources"]["syslog"])
        with patch.object(a, "LOGS_ON", True):
            items = [e for e in t.collect(24)["items"] if e["kind"] == "syslog"]
        self.assertEqual(len(items), 2)
        blob = json.dumps(items)
        for secret in ("192.168.1.55", "aa:bb:cc:dd:ee:ff", "bob@example.com", "admin", "Steuern-2026"):
            self.assertNotIn(secret, blob, secret)

    def test_m3_heimnetz_standard_aus(self):
        self.assertFalse(a.LAN_ON)                                      # Standard: aus
        lan = a.LanScan(os.path.join(self.d, "dev.db"), lambda *x: None)
        with patch.object(lan, "arp_path", return_value="/proc/net/arp"):
            self.assertFalse(lan.available())
            self.assertEqual(lan.reason(), "off")
            with patch.object(a.socket, "socket") as so:
                lan.scan()
                so.assert_not_called()                                  # kein einziges UDP-Paket
            with patch.object(a, "LAN_ON", True):
                self.assertTrue(lan.available())
                self.assertEqual(lan.reason(), "")
        srv = Server115(lan=lan)
        try:
            code, info, _ = srv.get("/api/info")
            self.assertEqual((code, info["lan"], info["lan_enabled"]), (200, False, False))
            self.assertIs(info["ntfy_all"], False)                      # ab 1.18.0, Standard aus
            self.assertNotIn("lan", info["features"])
            code, dev, _ = srv.get("/api/devices")
            self.assertEqual((code, dev["available"], dev["reason"], dev["enabled"], dev["devices"]), (200, False, "off", False, []))
            req = urllib.request.Request(f"http://127.0.0.1:{srv.port}/api/devices/scan", data=b"", method="POST",
                                         headers={"Authorization": "Bearer geheim"})
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertEqual((r.status, json.load(r)["started"]), (202, False))
        finally:
            srv.close()

    def test_n5_richtiger_token_trotz_bremse(self):
        srv = Server115()
        try:
            for _ in range(a.AUTH_FAILS + 1):
                srv.get("/api/info", tok="falsch")
            self.assertEqual(srv.get("/api/info", tok="falsch")[0], 429)
            self.assertEqual(srv.get("/api/info")[0], 200)
        finally:
            srv.close()



class Agent119Test(unittest.TestCase):
    """1.19.0: Host-Prüfung ping/health, knappe Token-Fehler, Bremse je /64, ntfy ohne Namen, stacked_member."""

    def test_g1_ping_health_host_header(self):
        srv = Server115()
        try:
            for path in ("/api/ping", "/api/health"):
                self.assertEqual(srv.get(path, tok=None, headers={"Host": "evil.example"})[0], 403, path)
                self.assertEqual(srv.get(path, tok=None, headers={"Host": "evil.example:8099"})[0], 403, path)
                self.assertEqual(srv.get(path, tok=None, headers={"Host": "192.168.1.5:8099"})[0], 200, path)
                self.assertEqual(srv.get(path, tok=None, headers={"Host": "tower:8099"})[0], 200, path)
            self.assertEqual(srv.get("/api/ping", tok="geheim", headers={"Host": "evil.example"})[0], 403)
            code, body, _ = srv.get("/api/ping", tok=None)
            self.assertEqual((code, body["ok"], body["api_level"], "version" in body), (200, True, a.API_LEVEL, False))
            self.assertIn("config_persistent", body)                      # die App braucht das ohne Token
            code, body, _ = srv.get("/api/ping", tok="geheim")
            self.assertEqual(body["version"], a.VERSION)
            code, body, _ = srv.get("/api/ping", tok="falsch")            # falscher Token: wie ohne Token
            self.assertEqual((code, "version" in body), (200, False))
        finally:
            srv.close()

    def test_g2_token_fehler_knapp(self):
        d = tempfile.mkdtemp()
        old = a.CONFIG
        a.CONFIG = d
        try:
            with open(f"{d}/token.txt", "w") as f:
                f.write("kurz")
            import contextlib
            import io
            out = io.StringIO()
            with contextlib.redirect_stdout(out), patch.dict(os.environ, {"NZBLAB_AGENT_TOKEN": ""}):
                self.assertEqual(a.token(), "")
            self.assertEqual(a.TOKEN_STATE["code"], "short")
            self.assertIn(d, out.getvalue())                                # ausführlich nur im Log
            h = a.make_handler(a.Store(":memory:"), lambda: {}, "")
            # Anfrage von aussen (nicht Loopback): nur der Code
            fake = type("F", (), {"client_address": ("192.168.1.9", 1)})()
            sent = []
            h.refuse(type("S", (), {"client_address": ("192.168.1.9", 1), "_limited": 0,
                                    "reply": lambda self, c, o, hd=None: sent.append((c, o))})())
            h.refuse(type("S", (), {"client_address": ("127.0.0.1", 1), "_limited": 0,
                                    "reply": lambda self, c, o, hd=None: sent.append((c, o))})())
            (c1, o1), (c2, o2) = sent
            self.assertEqual((c1, o1["token_error"]), (503, "short"))
            txt = json.dumps(o1)
            self.assertNotIn(d, txt)
            self.assertNotIn("Zeichen", txt)
            self.assertNotIn("token.txt", txt)
            self.assertNotIn("token_error_detail", o2)                       # ab 1.19.0 auch von 127.0.0.1 nur der Code
            self.assertNotIn("Zeichen", json.dumps(o2))
        finally:
            a.CONFIG = old
            a.TOKEN_STATE.update(error="", source="", code="")
            import shutil
            shutil.rmtree(d, ignore_errors=True)

    def test_g3_ipv6_je_64(self):
        self.assertEqual(a.rate_key("2001:db8:1:2::1"), a.rate_key("2001:db8:1:2:ffff::9"))
        self.assertNotEqual(a.rate_key("2001:db8:1:2::1"), a.rate_key("2001:db8:1:3::1"))
        self.assertEqual(a.rate_key("::ffff:1.2.3.4"), "1.2.3.4")
        lim = a.AuthLimiter(max_fail=10, window=60, block=300)
        ips = [f"2001:db8:1:2::{i:x}" for i in range(1, 65)]
        for i in range(1000):
            lim.fail(ips[i % 64], now=100 + i * 0.01)
        self.assertGreater(lim.blocked_for(ips[0], now=111), 0)           # ein /64 = ein Absender
        self.assertGreater(lim.blocked_for("2001:db8:1:2::abcd", now=111), 0)
        self.assertEqual(lim.blocked_for("2001:db8:1:3::1", now=111), 0)  # anderes /64 frei

    def test_g3_richtiger_token_geht_immer_durch(self):
        lim = a.AuthLimiter(max_fail=10, window=60, block=300)
        srv = Server115(limiter=lim)
        try:
            for i in range(1000):
                lim.fail(f"2001:db8:1:2::{i % 64 + 1:x}", now=time.monotonic())
            self.assertGreater(lim.blocked_for("127.0.0.1"), -1)
            lim.fail("127.0.0.1"); [lim.fail("127.0.0.1") for _ in range(12)]
            self.assertGreater(lim.blocked_for("127.0.0.1"), 0)
            self.assertEqual(srv.get("/api/info", tok="falsch")[0], 429)
            self.assertEqual(srv.get("/api/info")[0], 200)                 # richtiger Token nie gebremst
        finally:
            srv.close()

    def test_eigener_token_warnt_im_log(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.dict(os.environ, {"NZBLAB_AGENT_TOKEN": "aB3dE5gH7jK9mN2pQ4sT6vW8yZ1cF0hL"}):
            self.assertEqual(a.token(), "aB3dE5gH7jK9mN2pQ4sT6vW8yZ1cF0hL")
        self.assertIn("zufälliger Token ist sicherer", out.getvalue())
        a.TOKEN_STATE.update(error="", source="", code="")

    def test_g1_vpn_namen_und_nzblab_hosts(self):
        self.assertTrue(a.local_host_header("nas.tail1234.ts.net:8099"))
        self.assertFalse(a.local_host_header("evil.example"))
        with patch.object(a, "EXTRA_HOSTS", ("nas.example.org", ".vpn.example.net")):
            self.assertTrue(a.local_host_header("nas.example.org:8099"))
            self.assertTrue(a.local_host_header("x.vpn.example.net"))
            self.assertFalse(a.local_host_header("evil.example"))
            self.assertFalse(a.local_host_header("evil.nas.example.org"))
            self.assertFalse(a.local_host_header("vpn.example.net.evil.example"))
        srv = Server115()
        try:
            self.assertEqual(srv.get("/api/ping", tok=None, headers={"Host": "nas.tail1234.ts.net"})[0], 200)
            self.assertEqual(srv.get("/api/ping", tok=None, headers={"Host": "evil.example"})[0], 403)
        finally:
            srv.close()

    def test_g3_hello_limiter_ipv6_64(self):
        lim = a.HelloLimiter(max_calls=2, window=60)
        self.assertEqual(lim.allow("2001:db8::1", now=1), 0)
        self.assertEqual(lim.allow("2001:db8::2", now=1), 0)
        self.assertGreater(lim.allow("2001:db8::3", now=1), 0)

    def test_g4_ntfy_ohne_namen_an_fremde_server(self):
        for url, ok in (("https://ntfy.sh/abcdefgh12", False), ("https://ntfy.example.com/abcdefgh12", False),
                        ("https://192.168.1.20/abcdefgh12", True), ("https://ntfy.lan/abcdefgh12", True), ("https://ntfy/abcdefgh12", True)):
            with patch.object(a, "ntfy_url", lambda url=url: url), patch.object(a, "NTFY_ALL", False), patch.object(a, "NTFY_NAMES", False):
                self.assertIs(a.ntfy_names_allowed(), ok, url)
        with patch.object(a, "ntfy_url", lambda: "https://ntfy.example.com/abcdefgh12"), patch.object(a, "NTFY_NAMES", True):
            self.assertTrue(a.ntfy_names_allowed())
        for url, names in (("https://ntfy.sh/abcdefgh12", False), ("https://192.168.1.20/abcdefgh12", True)):
            msgs = []
            w = a.Watcher(a.Store(":memory:"), lambda t, x, calm=False: msgs.append(x))
            with patch.object(a, "ntfy_url", lambda url=url: url), patch.object(a, "NTFY_ALL", False), patch.object(a, "NTFY_NAMES", False):
                for t in (0, 400):
                    w.feed({"t": 1000 + t, "cpu": 90.0, "temps": {"CPU": 99.0}, "disks": {}, "top": [("plex", 80.0), ("radarr", 5.0)]})
            self.assertEqual(len(msgs), 1)
            self.assertIn("99 °C", msgs[0])
            self.assertEqual("plex" in msgs[0], names, url)

    def test_g4_ntfy_env_wird_geprueft(self):
        import contextlib
        import io
        a._NTFY_WARNED.discard("env")
        with patch.object(a, "settings", lambda: {}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), patch.object(a, "NTFY_URL", "https://ntfy.sh/kurz"):
                self.assertEqual(a.ntfy_url(), "")                         # Thema zu kurz: ntfy aus
            self.assertIn("WARNUNG", out.getvalue())
            self.assertNotIn("kurz", out.getvalue().replace("zu kurz", ""))  # Adresse nicht im Log
            with patch.object(a, "NTFY_URL", "http://ntfy.sh/abcdefgh12"):
                self.assertEqual(a.ntfy_url(), "")                         # nur https
            with patch.object(a, "NTFY_URL", "https://ntfy.sh/abcdefgh12"):
                self.assertEqual(a.ntfy_url(), "https://ntfy.sh/abcdefgh12")

    def test_stacked_member_nur_exists(self):
        d = tempfile.mkdtemp()
        os.makedirs(f"{d}/class/net/eth0")
        os.symlink("/nonexistent-target", f"{d}/class/net/eth0/master")   # toter Link zählt nicht
        os.makedirs(f"{d}/class/net/eth1/master")
        stub = type("N", (), {"sys": d})()
        self.assertFalse(a.Sampler.stacked_member(stub, "eth0"))        # toter Link: kein Mitglied
        self.assertTrue(a.Sampler.stacked_member(stub, "eth1"))
        import shutil
        shutil.rmtree(d, ignore_errors=True)


class Agent120Test(unittest.TestCase):
    """1.20.0: HTTPS mit eigenem Zertifikat, Schlüssel nur über TLS und im Fenster, Token erneuern, NZBLAB_HTTP=0."""

    @classmethod
    def setUpClass(cls):
        import shutil
        import ssl
        if not shutil.which("openssl"):
            raise unittest.SkipTest("openssl fehlt")
        cls.ssl = ssl

    def setUp(self):
        self.cfg = tempfile.mkdtemp()
        self.patches = [patch.object(a, "CONFIG", self.cfg), patch.object(a, "KEYS_REQUIRE_TLS", True),
                        patch.object(a, "KEYS", a.KeysWindow()), patch.object(a, "TOKEN_STATE", {"error": "", "source": "file", "code": ""}),
                        patch.object(a, "TLS_STATE", {"enabled": False, "fingerprint": "", "source": "", "error": ""})]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])
        self.servers = []
        self.addCleanup(lambda: [(s.shutdown(), s.server_close()) for s in self.servers])

    def start(self, http=True, tok="geheim" * 6, root=None, **kw):
        ctx = a.setup_tls()
        self.assertIsNotNone(ctx)
        disc = a.Discover(roots=[root] if root else [])
        srv = a.make_server("127.0.0.1", 0, a.make_handler(a.Store(":memory:"), lambda: {}, tok, discover=disc, **kw), tls=ctx, http=http)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.servers.append(srv)
        return srv.server_port

    def call(self, port, path, scheme="https", method="POST", tok="geheim" * 6, headers=None):
        h = dict(headers or {})
        if tok:
            h["Authorization"] = f"Bearer {tok}"
        req = urllib.request.Request(f"{scheme}://127.0.0.1:{port}{path}", headers=h, method=method, data=b"" if method == "POST" else None)
        ctx = self.ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, self.ssl.CERT_NONE
        try:
            with urllib.request.urlopen(req, timeout=10, context=ctx if scheme == "https" else None) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def fixture_root(self):
        root = tempfile.mkdtemp()
        write(f"{root}/binhex-sonarr/config.xml", "<Config><Port>8989</Port><ApiKey>0000sonarrfixture000000000000aaa</ApiKey></Config>")
        return root

    # --- Zertifikat
    def test_zertifikat_erzeugt_und_wiederverwendet(self):
        with patch.dict(os.environ, {"NZBLAB_TLS_SAN": "nas.example,192.0.2.7"}):
            ctx = a.setup_tls()
        self.assertIsNotNone(ctx)
        fp1 = a.TLS_STATE["fingerprint"]
        self.assertRegex(fp1, r"^([0-9A-F]{2}:){31}[0-9A-F]{2}$")
        self.assertEqual(a.TLS_STATE["source"], "auto")
        key = f"{self.cfg}/tls/agent-key.pem"
        self.assertEqual(os.stat(key).st_mode & 0o777, 0o600)
        txt = a._openssl(["x509", "-in", f"{self.cfg}/tls/agent-cert.pem", "-noout", "-text"]).stdout.decode()
        for want in ("DNS:localhost", "DNS:nas.example", "IP Address:192.0.2.7", "IP Address:127.0.0.1", "prime256v1"):
            self.assertIn(want, txt)
        a.setup_tls()                                           # zweiter Start: dasselbe Zertifikat
        self.assertEqual(a.TLS_STATE["fingerprint"], fp1)
        self.assertEqual(fp1, a.cert_fingerprint(f"{self.cfg}/tls/agent-cert.pem"))

    def test_eigenes_zertifikat_wird_genommen(self):
        os.makedirs(f"{self.cfg}/tls")
        r = a._openssl(["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "5", "-subj", "/CN=eigen",
                        "-keyout", f"{self.cfg}/tls/key.pem", "-out", f"{self.cfg}/tls/cert.pem"])
        self.assertEqual(r.returncode, 0)
        self.assertIsNotNone(a.setup_tls())
        self.assertEqual(a.TLS_STATE["source"], "user")
        self.assertFalse(os.path.exists(f"{self.cfg}/tls/agent-cert.pem"))     # nichts Eigenes erzeugt
        self.assertEqual(a.TLS_STATE["fingerprint"], a.cert_fingerprint(f"{self.cfg}/tls/cert.pem"))

    def test_ohne_openssl_kein_tls_aber_kein_absturz(self):
        with patch.object(a, "_openssl", side_effect=FileNotFoundError("openssl")):
            self.assertIsNone(a.setup_tls())
        self.assertFalse(a.TLS_STATE["enabled"])
        self.assertIn("openssl", a.TLS_STATE["error"])

    def test_tls_endpunkt_und_health(self):
        port = self.start()
        for scheme in ("https", "http"):
            code, body = self.call(port, "/api/tls", scheme, "GET", tok=None)
            self.assertEqual((code, body["tls"], body["fingerprint"], body["http"]), (200, True, a.TLS_STATE["fingerprint"], True))
            self.assertEqual(body["secure"], scheme == "https")
        code, body = self.call(port, "/api/health", "https", "GET", tok=None)
        self.assertEqual((code, body["fingerprint"]), (200, a.TLS_STATE["fingerprint"]))
        code, body = self.call(port, "/api/tls", "https", "GET", tok=None, headers={"Host": "boese.example"})
        self.assertEqual(code, 403)                                            # DNS-Rebinding-Schutz wie bei /api/health

    def test_hello_tls_beweis_bindet_ausgeliefertes_zertifikat(self):
        import hashlib, hmac, socket
        tok = "geheim" * 6
        port = self.start(tok=tok)
        nonce = "0123456789abcdef" * 2
        ctx = self.ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, self.ssl.CERT_NONE
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw, ctx.wrap_socket(raw) as s:
            der = s.getpeercert(binary_form=True)
        seen = ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())   # Fingerabdruck, den die App sieht
        self.assertEqual(seen, a.TLS_STATE["fingerprint"])
        code, body = self.call(port, "/api/hello?nonce=" + nonce, "https", "GET", tok=None)
        want = hmac.new(tok.encode(), ("nzblab-tls:" + nonce + "|" + seen).encode(), hashlib.sha256).hexdigest()
        self.assertEqual((code, body["tls_proof"]), (200, want))
        self.assertNotEqual(body["tls_proof"], body["proof"])
        code, body = self.call(port, "/api/hello?nonce=" + nonce, "http", "GET", tok=None)
        self.assertEqual(code, 200)
        self.assertNotIn("tls_proof", body)                                    # über Klartext nie (nichts zu binden)

    # --- Klartext an/aus
    def test_http_aus_nur_noch_https(self):
        port = self.start(http=False)
        self.assertEqual(self.call(port, "/api/tls", "https", "GET", tok=None)[0], 200)
        import socket
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.sendall(b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            data = s.recv(500)
        self.assertIn(b"403", data)
        self.assertIn(b"HTTPS", data)
        with self.assertRaises(urllib.error.URLError):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5)

    def test_http_und_https_auf_demselben_port(self):
        port = self.start()
        self.assertEqual(self.call(port, "/api/health", "http", "GET", tok=None)[0], 200)
        self.assertEqual(self.call(port, "/api/health", "https", "GET", tok=None)[0], 200)

    def test_ohne_tls_http_pflicht(self):
        with self.assertRaises(ValueError):
            a.make_server("127.0.0.1", 0, a.make_handler(a.Store(":memory:"), lambda: {}, "x"), tls=None, http=False)

    # --- Schlüssel
    def test_keys_ueber_http_nie(self):
        port = self.start(root=self.fixture_root())
        for q in ("/api/discover?keys=1", "/api/discover"):
            code, body = self.call(port, q, "http", "GET")
            self.assertEqual((code, body["error"]), (403, "keys_need_tls"))
            self.assertNotIn("0000sonarr", json.dumps(body))
        code, body = self.call(port, "/api/discover?keys=0", "http", "GET")        # ohne Schlüssel bleibt offen
        self.assertEqual(code, 200)
        self.assertNotIn("0000sonarr", json.dumps(body))

    def test_keys_im_fenster_und_danach_gesperrt(self):
        now = [1000.0]
        a.KEYS.clock = lambda: now[0]
        a.KEYS.restart()
        port = self.start(root=self.fixture_root())
        code, body = self.call(port, "/api/discover?keys=1", "https", "GET")
        self.assertEqual(code, 200)
        self.assertIn("0000sonarrfixture000000000000aaa", json.dumps(body))
        now[0] += 29 * 60
        self.assertEqual(self.call(port, "/api/discover?keys=1", "https", "GET")[0], 200)
        now[0] += 2 * 60
        code, body = self.call(port, "/api/discover?keys=1", "https", "GET")
        self.assertEqual((code, body["error"]), (403, "keys_locked"))
        self.assertIn("Neustart öffnet", body["hint"])     # ab 1.20.2: nach der ersten Ausgabe kein Rat «neu starten» mehr
        self.assertNotIn("Container neu starten", body["hint"])
        self.assertIn("keys-unlock", body["hint"])
        self.assertNotIn("0000sonarr", json.dumps(body))
        self.assertEqual(self.call(port, "/api/discover?keys=0", "https", "GET")[0], 200)
        code, body = self.call(port, "/api/keys/status", "https", "GET")
        self.assertEqual((code, body["open"], body["mode"]), (200, False, "window"))

    def test_token_allein_entsperrt_nicht_datei_schon(self):
        now = [1000.0]
        a.KEYS.clock = lambda: now[0]
        a.KEYS.restart()
        port = self.start(root=self.fixture_root())
        now[0] += 31 * 60
        self.assertEqual(self.call(port, "/api/discover?keys=1", "https", "GET")[0], 403)
        self.assertEqual(self.call(port, "/api/keys/unlock", "https", "POST")[0], 404)     # es gibt keinen Entsperr-Aufruf
        self.assertEqual(self.call(port, "/api/discover?keys=1&unlock=1", "https", "GET")[0], 403)
        write(f"{self.cfg}/keys-unlock", "")
        self.assertEqual(self.call(port, "/api/discover?keys=1", "https", "GET")[0], 200)
        self.assertFalse(os.path.exists(f"{self.cfg}/keys-unlock"))                        # Datei wurde gelöscht
        now[0] += 9 * 60
        self.assertEqual(self.call(port, "/api/discover?keys=1", "https", "GET")[0], 200)
        now[0] += 2 * 60                                                                   # 10 Minuten um
        self.assertEqual(self.call(port, "/api/discover?keys=1", "https", "GET")[0], 403)

    def test_unlock_datei_als_ordner_oder_link_zaehlt_nicht(self):
        now = [1000.0]
        a.KEYS.clock = lambda: now[0]
        a.KEYS.restart()
        now[0] += 31 * 60
        os.mkdir(f"{self.cfg}/keys-unlock")
        self.assertEqual(a.KEYS.seconds_left(), 0)

    def test_discover_keys_modi(self):
        now = [1000.0]
        a.KEYS.clock = lambda: now[0]
        a.KEYS.restart()
        now[0] += 31 * 60
        root = self.fixture_root()
        with patch.object(a, "KEYS_ALWAYS", True):
            port = self.start(root=root)
            code, body = self.call(port, "/api/discover?keys=1", "https", "GET")
            self.assertEqual(code, 200)                                                    # always = ohne Fenster
            self.assertEqual(self.call(port, "/api/discover?keys=1", "http", "GET")[0], 403)   # aber nie über HTTP
        with patch.object(a, "DISCOVER_KEYS", False):
            code, body = self.call(port, "/api/discover?keys=1", "https", "GET")
            self.assertEqual((code, body["keys"]), (200, False))

    # --- Token erneuern
    def test_token_erneuern(self):
        write(f"{self.cfg}/token.txt", "geheim" * 6)
        port = self.start()
        old = "geheim" * 6
        code, body = self.call(port, "/api/token/rotate", tok=old)
        self.assertEqual(code, 200)
        new = body["token"]
        self.assertGreaterEqual(len(new), 43)
        self.assertNotEqual(new, old)
        with open(f"{self.cfg}/token.txt") as f:
            self.assertEqual(f.read(), new)
        self.assertEqual(os.stat(f"{self.cfg}/token.txt").st_mode & 0o777, 0o600)
        self.assertEqual(self.call(port, "/api/info", method="GET", tok=old)[0], 401)       # alter Token sofort ungültig
        self.assertEqual(self.call(port, "/api/info", method="GET", tok=new)[0], 200)
        self.assertEqual(self.call(port, "/api/token/rotate", tok=old)[0], 401)

    def test_token_erneuern_nur_ueber_tls_und_mit_token(self):
        port = self.start()
        self.assertEqual(self.call(port, "/api/token/rotate", "http")[0], 403)
        self.assertEqual(self.call(port, "/api/token/rotate", "https", tok=None)[0], 401)
        self.assertEqual(self.call(port, "/api/token/rotate", "https", tok="falsch")[0], 401)
        self.assertFalse(os.path.exists(f"{self.cfg}/token.txt"))

    def test_token_aus_variable_gibt_409(self):
        a.TOKEN_STATE["source"] = "env"
        port = self.start()
        code, body = self.call(port, "/api/token/rotate")
        self.assertEqual((code, body["error"]), (409, "token_fixed"))
        self.assertIn("fest eingetragen", body["hint"])
        self.assertEqual(self.call(port, "/api/info", method="GET")[0], 200)                 # Token unverändert

    def test_token_erneuern_bremse_und_schreibfehler(self):
        write(f"{self.cfg}/token.txt", "geheim" * 6)
        port = self.start()
        with patch.object(a, "write_new_token", side_effect=OSError("ro")):
            code, body = self.call(port, "/api/token/rotate")
            self.assertEqual((code, body["error"]), (500, "token_write_failed"))
        self.assertEqual(self.call(port, "/api/info", method="GET")[0], 200)                 # alter Token gilt weiter
        codes = [self.call(port, "/api/token/rotate", tok=None)[0] for _ in range(3)]
        self.assertEqual(codes, [401, 401, 401])
        with patch.object(a, "write_new_token", return_value="x" * 43):
            codes = [self.call(port, "/api/token/rotate", tok=("x" * 43 if i else "geheim" * 6))[0] for i in range(7)]
        self.assertIn(429, codes)                                                           # höchstens 5 pro Minute

    # --- Audit-Fixes 1.20
    def test_token_erneuern_nur_im_schluessel_fenster(self):
        write(f"{self.cfg}/token.txt", "geheim" * 6)
        now = [1000.0]
        a.KEYS.clock = lambda: now[0]
        a.KEYS.restart()
        port = self.start()
        now[0] += 31 * 60
        code, body = self.call(port, "/api/token/rotate")
        self.assertEqual((code, body["error"]), (403, "keys_locked"))
        self.assertIn("keys-unlock", body["hint"])
        self.assertEqual(self.call(port, "/api/info", method="GET")[0], 200)                 # Token unverändert
        write(f"{self.cfg}/keys-unlock", "")
        self.assertEqual(self.call(port, "/api/token/rotate")[0], 200)

    def test_token_erneuern_wird_geloggt_ohne_token(self):
        import io
        from contextlib import redirect_stdout
        write(f"{self.cfg}/token.txt", "geheim" * 6)
        port = self.start()
        buf = io.StringIO()
        with redirect_stdout(buf):
            code, body = self.call(port, "/api/token/rotate")
        self.assertEqual(code, 200)
        out = buf.getvalue()
        self.assertIn("Token erneuert von 127.0.0.1", out)
        self.assertNotIn(body["token"], out)
        self.assertNotIn("geheim" * 6, out)

    def test_schluessel_ausgabe_wird_geloggt(self):
        import io
        from contextlib import redirect_stdout
        port = self.start(root=self.fixture_root())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(self.call(port, "/api/discover?keys=1", "https", "GET")[0], 200)
        self.assertIn("Dienst-Schlüssel ausgegeben an 127.0.0.1: 1 Dienste", buf.getvalue())
        self.assertNotIn("0000sonarr", buf.getvalue())

    def test_forwarded_proto_http_verbietet_schluessel_und_rotate(self):
        write(f"{self.cfg}/token.txt", "geheim" * 6)
        port = self.start(root=self.fixture_root())
        for v in ("http", "HTTP", " Http "):
            code, body = self.call(port, "/api/discover?keys=1", "https", "GET", headers={"X-Forwarded-Proto": v})
            self.assertEqual((code, body["error"]), (403, "keys_need_tls"))
            self.assertEqual(self.call(port, "/api/token/rotate", headers={"X-Forwarded-Proto": v})[0], 403)
        self.assertEqual(self.call(port, "/api/discover?keys=1", "https", "GET", headers={"X-Forwarded-Proto": "https"})[0], 200)
        # nie zum Erlauben: über Klartext bleibt es verboten, auch mit «https»
        self.assertEqual(self.call(port, "/api/discover?keys=1", "http", "GET", headers={"X-Forwarded-Proto": "https"})[0], 403)

    def test_klartext_antwort_laenge_stimmt_und_anfrage_wird_gelesen(self):
        head, body = a.PLAIN_REFUSED.split(b"\r\n\r\n", 1)
        self.assertIn(b"Content-Length: " + str(len(body)).encode(), head)
        port = self.start(http=False)
        import socket
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.sendall(b"POST /api/x HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 3000\r\n\r\n" + b"x" * 3000)
            data = b""
            while True:
                c = s.recv(4096)
                if not c:
                    break
                data += c
        self.assertTrue(data.startswith(b"HTTP/1.1 403"))
        self.assertEqual(data.split(b"\r\n\r\n", 1)[1], body)

    def test_tls_san_ueberspringt_zonen_und_link_lokal(self):
        with patch.dict(os.environ, {"NZBLAB_TLS_SAN": "fe80::1%eth0,fe80::2,nas.example,192.0.2.7"}), \
                patch.object(a, "_lan_ips", return_value=[]):
            dns, ips = a.tls_names()
        self.assertIn("nas.example", dns)
        self.assertIn("192.0.2.7", ips)
        self.assertFalse([x for x in ips + dns if x.startswith("fe80") or "%" in x])
        with patch.dict(os.environ, {"NZBLAB_TLS_SAN": "fe80::1%eth0,fe80::2"}):
            self.assertIsNotNone(a.setup_tls())                                              # HTTPS bleibt an
        self.assertTrue(a.TLS_STATE["enabled"])

    def test_kaputtes_eigenes_zertifikat_faellt_auf_automatisches_zurueck(self):
        os.makedirs(f"{self.cfg}/tls")
        write(f"{self.cfg}/tls/cert.pem", "kein zertifikat")
        write(f"{self.cfg}/tls/key.pem", "kein schluessel")
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            ctx = a.setup_tls()
        self.assertIsNotNone(ctx)
        self.assertEqual(a.TLS_STATE["source"], "auto")
        self.assertIn("WARNUNG", buf.getvalue())
        self.assertTrue(os.path.exists(f"{self.cfg}/tls/agent-cert.pem"))

    def test_tls_aus_warnt_laut(self):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with patch.object(a, "_openssl", side_effect=FileNotFoundError("openssl")), redirect_stdout(buf):
            self.assertIsNone(a.setup_tls())
        self.assertIn("TLS ist AUS", buf.getvalue())

    def test_token_temp_datei_blockiert_eigentum_nicht(self):
        self.assertTrue(a.OWN_CONFIG_ENTRY.fullmatch("token.txt.new"))
        self.assertTrue(a.OWN_CONFIG_ENTRY.fullmatch("token.txt"))
        self.assertFalse(a.OWN_CONFIG_ENTRY.fullmatch("token.txt.bak"))

    def test_healthcheck_ignoriert_proxy_und_nimmt_2_sekunden(self):
        port = self.start()
        seen = []
        orig = urllib.request.build_opener

        def spy(*h):
            op = orig(*h)
            real = op.open
            op.open = lambda url, timeout=None, **k: (seen.append(timeout), real(url, timeout=timeout, **k))[1]
            return op
        with patch.dict(os.environ, {"https_proxy": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9"}), \
                patch.object(urllib.request, "build_opener", spy), patch.object(a, "PORT", port), patch.object(a, "BIND", "127.0.0.1"):
            self.assertEqual(a.healthcheck(), 0)
        self.assertEqual(seen[0], 2)

    def test_info_zeigt_tls_und_fenster(self):
        port = self.start()
        code, body = self.call(port, "/api/info", "https", "GET")
        self.assertEqual((body["tls"], body["fingerprint"], body["secure"], body["keys"]["mode"]), (True, a.TLS_STATE["fingerprint"], True, "window"))
        self.assertTrue(body["keys"]["open"])
        self.assertTrue({"tls", "token_rotate", "keys_window"} <= set(body["features"]))
        self.assertFalse(self.call(port, "/api/info", "http", "GET")[1]["secure"])

    def test_fenster_beim_start_nur_bis_zur_ersten_ausgabe(self):
        now = [1000.0]
        a.KEYS.clock = lambda: now[0]
        a.KEYS.restart()
        self.assertGreater(a.KEYS.seconds_left(), 0)           # noch nie Schlüssel ausgegeben: Fenster offen
        port = self.start(root=self.fixture_root())
        self.assertEqual(self.call(port, "/api/discover?keys=1", "https", "GET")[0], 200)
        self.assertTrue(os.path.isfile(f"{self.cfg}/keys-issued"))
        a.KEYS.restart()                                        # «nächtlicher Neustart»
        self.assertEqual(a.KEYS.seconds_left(), 0)
        self.assertEqual(self.call(port, "/api/discover?keys=1", "https", "GET")[0], 403)
        write(f"{self.cfg}/keys-unlock", "")                    # die Datei geht weiter
        self.assertEqual(self.call(port, "/api/discover?keys=1", "https", "GET")[0], 200)

    def test_update_einer_bestehenden_installation_gibt_ein_letztes_fenster(self):
        now = [1000.0]
        a.KEYS.clock = lambda: now[0]
        a.startup_keys_window(had_token=True)                   # Update: Token gab es schon, noch nie Schlüssel geholt
        self.assertGreater(a.KEYS.seconds_left(), 0)            # dieses Fenster ist offen (einmalig)
        self.assertTrue(os.path.isfile(f"{self.cfg}/keys-issued"))
        a.startup_keys_window(had_token=True)                   # nächster (nächtlicher) Neustart
        self.assertEqual(a.KEYS.seconds_left(), 0)

    def test_neu_installation_bleibt_offen_bis_zur_ersten_ausgabe(self):
        a.startup_keys_window(had_token=False)
        self.assertFalse(os.path.exists(f"{self.cfg}/keys-issued"))
        a.startup_keys_window(had_token=False)
        self.assertGreater(a.KEYS.seconds_left(), 0)

    def test_bestehende_installation_erkennen_auch_mit_env_token(self):
        self.assertFalse(a.existing_install())
        write(f"{self.cfg}/history.db", "")
        self.assertTrue(a.existing_install())          # Token per Umgebung, aber Verlauf da: Update
        os.unlink(f"{self.cfg}/history.db")
        write(f"{self.cfg}/settings.json", "{}")
        self.assertTrue(a.existing_install())
        os.unlink(f"{self.cfg}/settings.json")
        write(f"{self.cfg}/token.txt", "x")
        self.assertTrue(a.existing_install())

    def test_alter_marker_aus_1_20_0_zaehlt_und_wird_uebernommen(self):
        os.makedirs(f"{self.cfg}/tls", exist_ok=True)
        write(f"{self.cfg}/tls/keys-issued", "")
        self.assertTrue(a.keys_issued())
        self.assertTrue(os.path.isfile(f"{self.cfg}/keys-issued"))
        a.KEYS.restart()
        self.assertEqual(a.KEYS.seconds_left(), 0)

    def test_marker_schreibfehler_wird_gemeldet(self):
        import io, contextlib
        buf = io.StringIO()
        with patch.object(a, "CONFIG", f"{self.cfg}/gibts-nicht"), contextlib.redirect_stdout(buf):
            self.assertFalse(a.mark_keys_issued())
        self.assertIn("WARNUNG", buf.getvalue())
        self.assertIn("WARNING", buf.getvalue())

    def test_zaehlen_ohne_schluessel_setzt_keinen_marker(self):
        port = self.start(root=self.fixture_root())
        self.assertEqual(self.call(port, "/api/discover?keys=0", "https", "GET")[0], 200)
        self.assertFalse(os.path.exists(f"{self.cfg}/keys-issued"))

    def test_tls_merkmale_nur_wenn_https_laeuft(self):
        self.start()
        self.assertTrue({"tls", "tls_bind"} <= set(a.agent_features(None, None, None)))
        a.TLS_STATE.update(enabled=False, error="kaputt")
        feats = a.agent_features(None, None, None)
        self.assertFalse({"tls", "tls_bind"} & set(feats))
        self.assertIn("token_rotate", feats)

    def test_healthcheck_befehl(self):
        port = self.start()
        with patch.object(a, "PORT", port), patch.object(a, "BIND", "127.0.0.1"):
            self.assertEqual(a.healthcheck(), 0)
        with patch.object(a, "PORT", 1), patch.object(a, "BIND", "127.0.0.1"):
            self.assertEqual(a.healthcheck(), 1)


    def test_tls_handshake_mit_gesamtfrist(self):
        """1.20.4: ein tröpfelnder TLS-Handshake hält keinen Platz länger als HEADER_DEADLINE."""
        import socket as sk
        port = self.start()
        old = a.HEADER_DEADLINE
        a.HEADER_DEADLINE = 1.0
        try:
            c = sk.create_connection(("127.0.0.1", port), timeout=8)
            t0 = time.monotonic()
            dropped = False
            c.sendall(b"\x16\x03")                # Handshake begonnen, dann nichts mehr (Server wartet auf den Rest)
            try:
                dropped = c.recv(100) == b""
            except OSError:
                dropped = True
            self.assertTrue(dropped)
            self.assertLess(time.monotonic() - t0, 5)
            c.close()
        finally:
            a.HEADER_DEADLINE = old

class Agent1202Test(unittest.TestCase):
    """1.20.2: Schlüssel-Marker und Hinweis, feste 500-Texte, Zahlenfelder, drivetemp, Verlauf, Heimnetz, zvols, Preise, Index, Hostname."""

    setUpClass = classmethod(Agent120Test.setUpClass.__func__)
    setUp = Agent120Test.setUp
    start = Agent120Test.start
    call = Agent120Test.call
    fixture_root = Agent120Test.fixture_root

    def post_json(self, port, path, body):
        req = urllib.request.Request(f"https://127.0.0.1:{port}{path}", data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": "Bearer " + "geheim" * 6, "Content-Type": "application/json"})
        ctx = self.ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, self.ssl.CERT_NONE
        try:
            with urllib.request.urlopen(req, timeout=10, context=ctx) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    # --- Schlüssel (G2, G3, G4)
    def test_marker_nicht_bei_leerer_suche(self):
        port = self.start(root=tempfile.mkdtemp())          # keine Dienste
        a.KEYS.restart()
        code, body = self.call(port, "/api/discover?keys=1", "https", "GET")
        self.assertEqual((code, body["services"]), (200, []))
        self.assertFalse(a.keys_issued())

    def test_marker_bei_echter_ausgabe_und_hinweis_passt(self):
        a.KEYS.restart()
        self.assertIn("Container neu starten", a.keys_hint())
        port = self.start(root=self.fixture_root())
        self.assertEqual(self.call(port, "/api/discover?keys=1", "https", "GET")[0], 200)
        self.assertTrue(a.keys_issued())
        self.assertNotIn("Container neu starten", a.keys_hint())
        self.assertIn("keys-unlock", a.keys_hint())
        self.assertTrue(a.keys_state()["issued"])

    def test_marker_alt_bei_neustart_kein_fenster(self):
        a.mark_keys_issued()
        a.KEYS.restart()
        self.assertEqual(a.KEYS.seconds_left(), 0)

    # --- feste 500-Texte (G11)
    def test_interner_fehler_ohne_einzelheiten(self):
        port = self.start()
        with patch.object(a, "host_info", side_effect=RuntimeError("geheimer Pfad /mnt/user/appdata/x token=abcdef")):
            code, body = self.call(port, "/api/host", "https", "GET")
        self.assertEqual(code, 500)
        self.assertEqual(body["error"], a.INTERNAL_ERROR)
        self.assertNotIn("geheimer", json.dumps(body))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            a.log_internal_error("/api/host", RuntimeError("Fehler token=abcdefghijkl123456"))
        self.assertIn("Fehler in /api/host", out.getvalue())
        self.assertNotIn("abcdefghijkl123456", out.getvalue())

    # --- Zahlenfelder (G6)
    def test_leere_zahlenfelder(self):
        with patch.dict(os.environ, {"X_LEER": "", "X_MUELL": "abc", "X_OK": " 7 ", "X_F": "2.5"}):
            self.assertEqual(a.env_num("X_LEER", 30), 30)
            self.assertEqual(a.env_num("X_MUELL", 30), 30)
            self.assertEqual(a.env_num("X_OK", 30), 7)
            self.assertEqual(a.env_num("X_F", 1, float), 2.5)
            self.assertEqual(a.env_num("X_FEHLT", "5", float), 5.0)

    # --- /api/config strenger (G10)
    def test_config_typen(self):
        port = self.start()
        ids = a.PRICE_SERIES[0]
        tb = ids["sizes"][0]
        self.assertEqual(self.post_json(port, "/api/config", {"price_watch": [{"series": [ids["id"]], "tb": tb}]})[0], 400)
        self.assertEqual(self.post_json(port, "/api/config", {"price_watch": [{"series": ids["id"], "tb": True}]})[0], 400)
        self.assertEqual(self.post_json(port, "/api/config", {"price_country": "CH", "price_country_if_unset": "ja"})[0], 400)

    # --- ntfy: höchstens eine Weiterleitung auf denselben Host (G14, ab 1.20.3)
    def test_ntfy_weiterleitung_nur_gleicher_host_und_einmal(self):
        import http.server
        hits = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                hits.append((self.path, self.rfile.read(n), self.headers.get("Title")))
                target = {"/a": "/b", "/c": "/d", "/d": "/e", "/h": "http://localhost:%d/x" % srv.server_port}.get(self.path)
                if target:
                    self.send_response(307)
                    self.send_header("Location", target)
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()

            def log_message(self, *x):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.assertTrue(any(isinstance(h, a._NtfyRedirect) for h in a.NTFY_OPENER.handlers))
        base = f"http://127.0.0.1:{srv.server_port}"
        import io, contextlib
        for path, ok in (("/a", True), ("/c", False), ("/h", False)):
            hits.clear()
            buf = io.StringIO()
            with patch.object(a, "ntfy_url", lambda path=path: base + path), contextlib.redirect_stdout(buf):
                self.assertEqual(a.ntfy("T", "text"), ok, path)
            if ok:
                self.assertEqual([h[0] for h in hits], ["/a", "/b"])
                self.assertEqual(hits[1][1:], (b"text", "T"))        # Inhalt und Titel kommen an
            else:
                self.assertEqual(len(hits), 2 if path == "/c" else 1)   # /c: eine Weiterleitung gefolgt, die zweite abgelehnt
            self.assertNotIn(path.strip("/") + "/", buf.getvalue())
            self.assertNotIn(str(srv.server_port), buf.getvalue())     # nie eine Adresse im Log
            if not ok:
                self.assertIn("Weiterleitung abgelehnt", buf.getvalue())

    def test_ntfy_weiterleitung_regeln(self):
        r = a._NtfyRedirect._reason
        self.assertEqual(r("http://nas:8080/t", "https://nas/t", 0), "")             # http -> https, gleicher Host
        self.assertEqual(r("https://nas/t", "https://nas/t2", 0), "")                # gleiches Schema, gleicher Host
        self.assertEqual(r("http://nas/t", "http://nas/t2", 0), "")
        self.assertEqual(r("http://nas/t", "https://nas:8443/t", 0), "anderer Port")
        self.assertEqual(r("http://nas:80/t", "http://nas/t2", 0), "")               # Standardport gleich
        self.assertEqual(r("https://nas:443/t", "https://nas/t2", 0), "")
        self.assertEqual(r("http://nas/t", "http://nas:80/t2", 0), "")
        self.assertEqual(r("https://nas/t", "https://nas:8443/t", 0), "anderer Port")
        self.assertEqual(r("http://nas/t", "http://nas:8080/t", 0), "anderer Port")
        self.assertEqual(r("http://nas:8080/t", "https://nas:443/t", 0), "")          # Proxy-Umleitung auf https
        self.assertEqual(r("https://nas/t", "http://nas/t", 0), "Rückstufung auf http")
        self.assertEqual(r("https://nas/t", "https://evil.example/t", 0), "anderer Host")
        self.assertEqual(r("https://nas/t", "https://nas.evil.example/t", 0), "anderer Host")
        self.assertEqual(r("https://nas/t", "https://u:p@nas/t", 0), "ungültiges Ziel")
        self.assertEqual(r("https://nas/t", "file:///etc/passwd", 0), "ungültiges Ziel")
        self.assertEqual(r("https://nas/t", "https://nas/t2", 1), "zweite Weiterleitung")

    def test_ntfy_303_wird_nicht_erneut_gesendet(self):
        h = a._NtfyRedirect()
        req = urllib.request.Request("http://nas/t", data=b"x", method="POST")
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertIsNone(h.redirect_request(req, None, 303, "See Other", {}, "http://nas/t2"))
            self.assertIsNotNone(h.redirect_request(req, None, 307, "Temporary", {}, "http://nas/t2"))
        self.assertIn("Weiterleitung abgelehnt (303", buf.getvalue())
        self.assertNotIn("nas", buf.getvalue())

    # --- drivetemp (A27)
    def test_drivetemp_nicht_in_temps_und_limits(self):
        sysd = f"{self.cfg}/sys"
        write(f"{sysd}/class/hwmon/hwmon1/name", "drivetemp")
        write(f"{sysd}/class/hwmon/hwmon1/temp1_input", "35000")
        write(f"{sysd}/class/hwmon/hwmon1/temp1_crit", "70000")
        write(f"{sysd}/class/hwmon/hwmon2/name", "coretemp")
        write(f"{sysd}/class/hwmon/hwmon2/temp1_input", "50000")
        write(f"{sysd}/class/hwmon/hwmon2/temp1_label", "Package id 0")
        write(f"{sysd}/class/hwmon/hwmon2/temp1_crit", "100000")
        sm = a.Sampler(sys_dir=sysd)
        self.assertEqual(sm.temps(), {"CPU": 50.0})
        self.assertEqual(sm.limits(), {"CPU": 100.0})

    def test_plattentemperatur_nur_bei_zugriffen(self):
        sysd = f"{self.cfg}/sys2"
        write(f"{sysd}/block/sda/device/hwmon/hwmon3/temp1_input", "35000")
        write(f"{sysd}/block/nvme0n1/device/hwmon2/temp1_input", "41000")
        proc = f"{self.cfg}/proc2"
        line = lambda n, r: f"   8       0 {n} {r} 0 100 0 5 0 10 0 0 0 0\n"
        write(f"{proc}/diskstats", line("sda", 10) + line("nvme0n1", 10))
        with patch.dict(a._DISK_IO_SEEN, clear=True), patch.dict(a._LAST_DISK_TEMP, clear=True):
            self.assertEqual(a.disk_temps(sysd, proc=proc), {"sda": 35, "nvme0n1": 41})     # erster Durchgang: lesen
            self.assertEqual(a.disk_temps(sysd, proc=proc), {"nvme0n1": 41})                  # nichts bewegt sich: sda schläft evtl., nicht lesen
            write(f"{proc}/diskstats", line("sda", 11) + line("nvme0n1", 10))
            self.assertEqual(a.disk_temps(sysd, proc=proc), {"sda": 35, "nvme0n1": 41})
            self.assertEqual(a.disk_temp_cached(sysd, "sda"), 35)
            now = time.time()
            self.assertEqual(a.disk_temp_cached(sysd, "sda", now + 29 * 60), 35)         # jünger als 30 Minuten: gilt
            self.assertIsNone(a.disk_temp_cached(sysd, "sda", now + 31 * 60))            # älter: keine Zahl, kein Lesen
            self.assertEqual(a.disk_temp_cached(sysd, "nvme0n1", now + 99 * 3600), 41)   # NVMe immer frisch

    def test_plattentemperatur_erster_aufruf_liest_und_merkt_sich_die_zeit(self):
        sysd = f"{self.cfg}/sys3"
        write(f"{sysd}/block/sdb/device/hwmon/hwmon3/temp1_input", "40000")
        with patch.dict(a._LAST_DISK_TEMP, clear=True):
            self.assertEqual(a.disk_temp_cached(sysd, "sdb", 1000.0), 40)
            self.assertEqual(a._LAST_DISK_TEMP[(sysd, "sdb")], (40, 1000.0))
            os.unlink(f"{sysd}/block/sdb/device/hwmon/hwmon3/temp1_input")
            self.assertEqual(a.disk_temp_cached(sysd, "sdb", 1000.0 + 600), 40)          # aus dem Merker
            self.assertIsNone(a.disk_temp_cached(sysd, "sdb", 1000.0 + 1801))

    # --- Verlauf (A11)
    def test_verlauf_ueber_48h_verdichtet(self):
        st = a.Store(":memory:")
        t0 = 1_760_000_000 // 600 * 600
        for i in range(40):         # 20 Minuten alle 30 s
            st.add({"t": t0 + i * 30, "cpu": 10.0 + (i % 2) * 10, "cores": [1, 3], "temps": {"CPU": 50.0 + i % 2}, "fans": {}, "gpu": {},
                    "mem": {"total": 100, "used": 50, "percent": 50.0}, "disks": {"sda": 100.0}, "top": [["x", 1.0]],
                    "net": {"eth0": {"rx": 10, "tx": 20}}, "mover": i == 3, "disk_rw": {"sda": [1.0, 2.0]}, "limits": {"CPU": 100.0}})
        rows = st.raw_condensed(0)
        self.assertEqual(len(rows), 2)
        self.assertEqual(set(rows[0]), set(st.raw(0)[0]))        # gleiche Felder
        self.assertEqual(rows[0]["cpu"], 15.0)
        self.assertEqual(rows[0]["cores"], [1, 3])
        self.assertEqual(rows[0]["net"]["eth0"], {"rx": 10, "tx": 20})
        self.assertEqual(rows[0]["mem"]["total"], 100)
        self.assertTrue(rows[0]["mover"])
        self.assertFalse(rows[1]["mover"])

    def test_verlauf_endpunkt(self):
        st = a.Store(":memory:")
        now = int(time.time())
        for i in range(60):
            st.add({"t": now - 100 * 3600 + i * 30, "cpu": 5.0, "cores": [], "temps": {}, "fans": {}, "gpu": {}, "mem": {}, "disks": {}, "top": [], "net": {}})
            st.add({"t": now - 3600 + i * 30, "cpu": 5.0, "cores": [], "temps": {}, "fans": {}, "gpu": {}, "mem": {}, "disks": {}, "top": [], "net": {}})
        ctx = a.setup_tls()
        srv = a.make_server("127.0.0.1", 0, a.make_handler(st, lambda: {}, "geheim" * 6, discover=a.Discover(roots=[])), tls=ctx, http=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.servers.append(srv)
        code, r = self.call(srv.server_port, "/api/history?hours=24", "https", "GET")
        self.assertEqual((code, r["res"], len(r["rows"]), r.get("bucket_s")), (200, "raw", 60, None))
        code, r = self.call(srv.server_port, "/api/history?hours=120", "https", "GET")
        self.assertEqual((code, r["res"], r["bucket_s"]), (200, "raw", 600))
        self.assertLess(len(r["rows"]), 120)

    # --- Heimnetz (A12, A13)
    def test_heimnetz_schnittstellen_und_private_netze(self):
        for n in ("eth0", "br0", "enp3s0", "eno1", "ovs_eth0", "bond0", "wlan0"):
            self.assertTrue(a.LanScan.iface_ok(n), n)
        for n in ("docker0", "veth12ab", "br-1234abcd", "lo", "virbr0", "wg0", "tun0", ""):
            self.assertFalse(a.LanScan.iface_ok(n), n)
        for ip in ("192.168.1.5", "10.0.0.2", "172.16.4.4", "172.31.255.1"):
            self.assertTrue(a.LanScan.private_v4(ip), ip)
        for ip in ("8.8.8.8", "203.0.113.5", "169.254.1.1", "127.0.0.1", "172.32.0.1", "100.64.0.1", "fd00::1", "kein"):
            self.assertFalse(a.LanScan.private_v4(ip), ip)
        arp = f"{self.cfg}/arp"
        write(arp, "IP address       HW type     Flags       HW address            Mask     Device\n"
                   "192.168.1.5      0x1         0x2         aa:bb:cc:00:00:01     *        enp3s0\n"
                   "203.0.113.1      0x1         0x2         aa:bb:cc:00:00:02     *        eth0\n"
                   "172.17.0.2       0x1         0x2         aa:bb:cc:00:00:03     *        docker0\n")
        lan = a.LanScan(os.path.join(self.cfg, "d.db"), lambda *x: None)
        with patch.object(lan, "arp_path", return_value=arp):
            self.assertEqual(lan.arp(), {"aa:bb:cc:00:00:01": "192.168.1.5"})

    # --- zvols (A14), Wecker (A28)
    def test_zvols_keine_platten(self):
        sysd = f"{self.cfg}/sys3"
        for dev in ("sda", "zd0", "zd16"):
            write(f"{sysd}/block/{dev}/size", str(2 * 10**12 // 512))
            write(f"{sysd}/block/{dev}/queue/rotational", "1")
        self.assertEqual([d["dev"] for d in a.local_disks(sysd)], ["sda"])
        self.assertEqual([d["dev"] for d in a.host_disks(sysd)], ["sda"])

    def test_wecker_nur_drehende_platten(self):
        sysd = f"{self.cfg}/sys4"
        write(f"{sysd}/block/sda/queue/rotational", "1")
        write(f"{sysd}/block/sdb/queue/rotational", "0")
        write(f"{sysd}/block/sdc/queue/rotational", "1")
        write(f"{sysd}/block/sdc/removable", "1")
        write(f"{sysd}/block/sata1/queue/rotational", "1")
        with patch.object(a, "HOST_SYS", sysd):
            w = a.Watcher(a.Store(":memory:"), lambda *x, **k: None)
            self.assertEqual([w.spinning(d) for d in ("sda", "sdb", "sdc", "sata1")], [True, False, False, True])

    # --- Preise (A31, A33)
    def test_kleine_platten_in_gb(self):
        self.assertEqual(a.tb_term(0.5), "500GB")
        self.assertEqual(a.tb_term(2), "2TB")
        self.assertTrue(a._size_ok("Samsung 870 EVO 500GB SATA", 0.5))
        self.assertTrue(a._size_ok("Samsung 870 EVO 500 GB", 0.5))
        self.assertFalse(a._size_ok("Samsung 870 EVO 1500GB", 0.5))
        self.assertTrue(a._size_ok("WD Red 4 TB", 4))
        self.assertIn("500GB", a.price_search_url({"id": "toppreise"}, 0.5, "ssd"))

    def test_nur_neue_schluessel_holen(self):
        targets = [{"key": "k1", "label": "a", "tb": 4, "kind": "hdd"}, {"key": "k2", "label": "b", "tb": 8, "kind": "hdd"}]
        asked = []
        src = {"label": "Testquelle", "id": "toppreise", "currency": "CHF"}

        def fake_search(sources, t, *args, **kw):
            asked.append(t["key"])
            return src, "none", "", [], "http://x"
        with patch.object(a, "price_targets", return_value=targets), patch.object(a, "_search", fake_search), \
                patch.object(a, "source_allowed", return_value=True):
            a.fetch_own_prices("CH", pause=0, only_keys={"k2"})
        self.assertEqual(asked, ["k2"])

    # --- Index (A30), Cache (A29)
    def test_index_behaelt_alten_bei_leerem_lauf(self):
        root = tempfile.mkdtemp()
        os.makedirs(f"{root}/Media")
        for i in range(120):
            write(f"{root}/Media/f{i}.mkv", "x")
        ix = a.FileIndex(os.path.join(self.cfg, "idx.db"), root=root, exclude=set())
        ix.build()
        self.assertEqual(ix.status()["files"], 120)
        shutil_rm = __import__("shutil").rmtree
        shutil_rm(f"{root}/Media")
        ix.build()
        self.assertTrue(ix.status()["error"])
        self.assertEqual(len(ix.search("f1")), len(ix.search("f1")))
        self.assertTrue(ix.search("f10"))                  # alter Index bleibt durchsuchbar

    def _index_mit(self, n_old):
        root = tempfile.mkdtemp()
        os.makedirs(f"{root}/Media")
        for i in range(n_old):
            write(f"{root}/Media/f{i}.mkv", "x")
        ix = a.FileIndex(os.path.join(tempfile.mkdtemp(), "idx.db"), root=root, exclude=set())
        ix.build()
        return root, ix

    def _schrumpfe(self, root, n):
        for f in os.listdir(f"{root}/Media"):
            os.unlink(f"{root}/Media/{f}")
        for i in range(n):
            write(f"{root}/Media/g{i}.mkv", "x")

    def test_index_kleiner_lauf_gilt_erst_beim_dritten_gleichen(self):
        root, ix = self._index_mit(200)
        self._schrumpfe(root, 10)
        ix.build()
        self.assertTrue(ix.status()["error"]); self.assertEqual(ix.status()["files"], 200)
        ix.build()                                          # 2. gleichartig kleiner Lauf: alter Index bleibt
        self.assertTrue(ix.status()["error"]); self.assertTrue(ix.search("f10"))
        ix.build()                                          # 3.: gilt
        self.assertFalse(ix.status()["error"]); self.assertEqual(ix.status()["files"], 10)
        self.assertTrue(ix.search("g1")); self.assertFalse(ix.search("f10"))

    def test_index_kleiner_lauf_zaehler_faengt_neu_an_bei_abweichung_oder_normalem_lauf(self):
        root, ix = self._index_mit(200)
        self._schrumpfe(root, 10); ix.build(); ix.build()   # Zaehler 2
        self._schrumpfe(root, 15); ix.build()               # weicht um mehr als 10 % ab: Zaehler wieder 1
        self.assertTrue(ix.status()["error"]); self.assertEqual(ix.status()["files"], 200)
        self._schrumpfe(root, 150); ix.build()              # normaler Lauf (nicht unter 10 %): gilt sofort, Zaehler weg
        self.assertFalse(ix.status()["error"]); self.assertEqual(ix.status()["files"], 150)
        self._schrumpfe(root, 5); ix.build()                # wieder 1. kleiner Lauf nach neuem Index
        self.assertTrue(ix.status()["error"]); self.assertEqual(ix.status()["files"], 150)

    def test_index_lauf_mit_null_dateien_ersetzt_nie_und_zaehlt_nicht(self):
        root, ix = self._index_mit(200)
        self._schrumpfe(root, 0)
        for _ in range(3):                                  # drei leere Läufe in Folge: alter Index bleibt
            ix.build()
            self.assertTrue(ix.status()["error"]); self.assertEqual(ix.status()["files"], 200)
            self.assertTrue(ix.search("f10"))
        self._schrumpfe(root, 10); ix.build()               # erster kleiner Lauf mit Dateien: Folge fängt bei 1 an
        self.assertTrue(ix.status()["error"]); self.assertEqual(ix.status()["files"], 200)

    def test_cache_freigaben_im_hintergrund(self):
        root = tempfile.mkdtemp()
        write(f"{root}/share1/a.bin", "x" * 10)
        cs = a.CacheShares(roots=[root], ttl=300, budget=30)
        r = cs.get_async(wait=5)
        self.assertEqual([x["name"] for x in r["shares"]], ["share1"])
        self.assertFalse(r["measuring"])
        cs2 = a.CacheShares(roots=[root])
        with patch.object(cs2, "compute", side_effect=lambda: (time.sleep(1), {"shares": [], "at": 0})[1]):
            r2 = cs2.get_async(wait=0)
        self.assertTrue(r2["measuring"])
        self.assertEqual(r2["shares"], [])

    # --- Name des NAS (G15), Drehzahl
    def test_hostname_aus_datei(self):
        f = f"{self.cfg}/hostname"
        write(f, "mein-nas\n")
        with patch.object(a, "HOST_HOSTNAME_FILE", f):
            self.assertEqual(a.nas_hostname(), "mein-nas")
        write(f, "böse name; rm\n")
        with patch.object(a, "HOST_HOSTNAME_FILE", f):
            self.assertEqual(a.nas_hostname(), a.socket.gethostname())
        with patch.object(a, "HOST_HOSTNAME_FILE", f + ".fehlt"):
            self.assertEqual(a.nas_hostname(), a.socket.gethostname())

    def test_drehzahl_null_bleibt_null_fehlt_bleibt_none(self):
        base = {"device": {"name": "/dev/sdx"}, "model_name": "M", "smart_status": {"passed": True}}
        self.assertIsNone(a.parse_smart(json.dumps(base), "/dev/sdx")["rotational_speed"])
        self.assertEqual(a.parse_smart(json.dumps(dict(base, rotation_rate=0)), "/dev/sdx")["rotational_speed"], 0)
        self.assertEqual(a.parse_smart(json.dumps(dict(base, rotation_rate=7200)), "/dev/sdx")["rotational_speed"], 7200)

    # --- SABnzbd-Verlauf auch unter apps/ und docker/ (A32)
    def test_sab_verlauf_auf_truenas_und_synology(self):
        for sub in ("apps", "docker"):
            root = tempfile.mkdtemp()
            write(f"{root}/{sub}/sabnzbd/admin/history1.db", "x")
            t = a.Today(a.Store(":memory:"), files_root=root)
            self.assertTrue((t.sab_db() or "").endswith("history1.db"), sub)


class Agent1207Test(unittest.TestCase):
    """1.20.7 (Tester): ein eben ergänzter Pfad zum SABnzbd-Verlauf wirkt nach 5 Min., nicht erst nach 1 Std."""

    def test_nicht_gefunden_sucht_nach_5_min_nochmals(self):
        root = tempfile.mkdtemp()
        os.makedirs(f"{root}/appdata/sabnzbd/admin")      # SABnzbd ist da, der Verlauf (noch) nicht
        t = a.Today(a.Store(":memory:"), files_root=root)
        self.assertIsNone(t.sab_db())
        self.assertTrue(t._sab[2], "SABnzbd gesehen")
        write(f"{root}/appdata/sabnzbd/admin/history1.db", "x")
        self.assertIsNone(t.sab_db())                      # sofort danach: noch gemerkt (nicht bei jeder Abfrage suchen)
        t._sab = (time.time() - 301, None, True)           # 5 Min. später
        self.assertTrue((t.sab_db() or "").endswith("history1.db"))

    def test_ohne_sabnzbd_erst_nach_einer_stunde(self):
        root = tempfile.mkdtemp()
        t = a.Today(a.Store(":memory:"), files_root=root)
        self.assertIsNone(t.sab_db())
        self.assertFalse(t._sab[2])
        write(f"{root}/appdata/sabnzbd/admin/history1.db", "x")
        t._sab = (time.time() - 301, None, False)          # 5 Min. später: ohne SABnzbd noch nicht suchen (Platten schlafen lassen)
        self.assertIsNone(t.sab_db())
        t._sab = (time.time() - 3601, None, False)
        self.assertTrue((t.sab_db() or "").endswith("history1.db"))

    def test_gefunden_bleibt_eine_stunde(self):
        root = tempfile.mkdtemp()
        write(f"{root}/appdata/sabnzbd/admin/history1.db", "x")
        t = a.Today(a.Store(":memory:"), files_root=root)
        p = t.sab_db()
        t._sab = (time.time() - 1800, p, True)
        self.assertEqual(t.sab_db(), p)


class Agent1203Test(unittest.TestCase):
    """1.20.3 (Audit run-3): SMART-Typen nur lesend, Preisdatei bereinigt."""

    def test_smart_typen_nur_lesend(self):
        for ok in ("auto", "ata", "scsi", "nvme", "sat", "sat,12", "sat,16", "sat,auto", "usbjmicron", "usbjmicron,x,0", "usbcypress",
                   "usbprolific", "usbsunplus", "usbasm1352r,1", "megaraid,3", "cciss,1", "areca,2", "areca,2/3", "3ware,0",
                   "aacraid,0,0,1", "hpt,1/2", "hpt,1/2/3", "sssraid,0,1", "sntjmicron", "sntrealtek", "nvme,0x1",
                   "sat+megaraid,3", "sat,12+megaraid,3,1", "sat+cciss,1", "sat+areca,2", "sat+3ware,0", "marvell", "sat+marvell"):
            self.assertIsNotNone(a.smartctl_args("read", "/dev/sda", ok), ok)
        for bad in ("jmb39x", "jmb39x,0", "jmb39x,0,force", "jms56x,0,force", "jms56x", "intelliprop,0", "sat,force", "scsi,force",
                    "megaraid,3,force", "usbjmicron,force", "test", "", "-d", "sat+jmb39x", "sat+jms56x,0", "sat+intelliprop,0", "sat+megaraid,3,force",
                    "sat+force", "sat+", "sat+sat", "sat+test", "marvell,force", "marvell;x", "sat+megaraid", "sat;x", "SAT", "usbjmb39x", "x" * 40):
            self.assertIsNone(a.smartctl_args("read", "/dev/sda", bad), bad)

    def _prices(self, obj, country=""):
        d = tempfile.mkdtemp()
        write(f"{d}/prices.json", json.dumps(obj))
        old = a.PRICES_FILE, a.CONFIG
        a.PRICES_FILE, a.CONFIG = f"{d}/prices.json", d
        try:
            if country:
                a.save_settings({"price_country": country})
            return a.price_summary()
        finally:
            a.PRICES_FILE, a.CONFIG = old

    def test_preisdatei_links_nur_https(self):
        q = {"hdd8": {"label": "8 TB", "tb": 8, "history": [], "best": {"name": "X", "chf": 100.0, "link": "javascript:alert(1)"},
                      "models_now": [{"model": "m", "chf": 90.0, "link": "http://evil.example/x"}]}}
        d = a.sanitize_tool_prices({"updated": time.time(), "queries": q})
        self.assertEqual(d["queries"]["hdd8"]["best"]["link"], "")
        self.assertEqual(d["queries"]["hdd8"]["models_now"][0]["link"], "")
        q["hdd8"]["best"]["link"] = "https://shop.example/ok"
        d = a.sanitize_tool_prices({"updated": time.time(), "queries": q})
        self.assertEqual(d["queries"]["hdd8"]["best"]["link"], "https://shop.example/ok")

    def test_preisdatei_updated_nie_in_der_zukunft(self):
        now = time.time()
        self.assertEqual(a.sanitize_tool_prices({"updated": now + 10 * 86400, "queries": {}}, now)["updated"], 0)
        self.assertLessEqual(a.sanitize_tool_prices({"updated": now + 60, "queries": {}}, now)["updated"], now)
        self.assertEqual(a.sanitize_tool_prices({"updated": "x", "queries": {}}, now)["updated"], 0)

    def test_preisdatei_frische_fuer_jedes_land_und_kaputtes_wird_ignoriert(self):
        d = tempfile.mkdtemp()
        write(f"{d}/prices.json", json.dumps({"updated": 9999999999, "queries": {"hdd8": {"label": "8", "tb": 8, "history": [], "best": {"name": "X", "chf": 1.0}}}}))
        old = a.PRICES_FILE
        a.PRICES_FILE = f"{d}/prices.json"
        try:
            self.assertIsNone(a.tool_prices_fresh())          # weit in der Zukunft: ungültig
            write(f"{d}/prices.json", json.dumps({"updated": 1, "queries": {}}))
            self.assertIsNone(a.tool_prices_fresh())          # alt
            for bad in ([1, 2], {"queries": []}, {"updated": time.time(), "queries": {"a": 5, "b": {"history": "x", "best": 7, "models_now": 3}}}):
                write(f"{d}/prices.json", json.dumps(bad))
                a.tool_prices_fresh()                         # wirft nicht
            write(f"{d}/prices.json", json.dumps({"updated": time.time(), "queries": {"b": {"history": [{"d": 1, "chf": "x"}, {"d": "2026-01-01", "chf": 5}], "best": {"chf": "x"}}}}))
            q = a.tool_prices_fresh()["queries"]["b"]
            self.assertEqual(q["history"], [{"d": "2026-01-01", "chf": 5}]); self.assertNotIn("best", q)
        finally:
            a.PRICES_FILE = old

    def test_preisdatei_alter_36_stunden(self):
        d = tempfile.mkdtemp()
        old = a.PRICES_FILE
        a.PRICES_FILE = f"{d}/prices.json"
        try:
            write(f"{d}/prices.json", json.dumps({"updated": time.time() - 3 * 86400, "queries": {}}))
            self.assertIsNone(a.tool_prices_fresh())          # 3 Tage: zu alt
            write(f"{d}/prices.json", json.dumps({"updated": time.time() - 3600, "queries": {}}))
            self.assertIsNotNone(a.tool_prices_fresh())
            write(f"{d}/prices.json", json.dumps({"updated": time.time() - 40 * 3600, "queries": {}}))
            self.assertIsNone(a.tool_prices_fresh())          # 40 Std.: zu alt
        finally:
            a.PRICES_FILE = old

    def test_clean_links_verwirft_zu_tiefe_verschachtelung(self):
        deep = cur = {}
        for _ in range(12):
            cur["x"] = {}
            cur = cur["x"]
        cur["link"] = "http://evil.example/x"
        out = a._clean_links({"best": deep, "ok": 1, "l": [1, deep, {"link": "http://e.example"}]})
        n, depth = out["best"], 0
        while isinstance(n, dict) and "x" in n:
            n, depth = n["x"], depth + 1
        self.assertEqual(n, {})                                # tiefster Schlüssel «x» fehlt im Eltern-Objekt, kein None
        self.assertNotIn("null", json.dumps(out))
        self.assertLess(depth, 12)
        self.assertEqual(out["ok"], 1)
        self.assertEqual(out["l"][0], 1); self.assertEqual(out["l"][2], {"link": ""})
        self.assertNotIn("evil.example", json.dumps(out))


class Agent1204Test(unittest.TestCase):
    """1.20.4 (Audit run-4 N4): Verbindungsplätze je Absender, Kopfzeilen-Frist, Preisdatei nur aus festem Ort."""

    def _srv(self):
        s = a.make_server("127.0.0.1", 0, a.make_handler(a.Store(":memory:"), lambda: {}, "geheim"))
        self.addCleanup(s.server_close)
        return s

    def test_kopfzeilen_frist_gesamt_nicht_je_byte(self):
        import socket as sk
        s = self._srv()
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.shutdown)
        old = a.HEADER_DEADLINE
        a.HEADER_DEADLINE = 1.0
        try:
            c = sk.create_connection(("127.0.0.1", s.server_address[1]), timeout=8)
            t0 = time.monotonic()
            dropped = False
            try:
                for ch in b"GET /health HTTP/1.1\r\nX-A: ":
                    c.sendall(bytes([ch]))
                    time.sleep(0.2)          # jedes Byte schneller als der Lese-Timeout, zusammen länger als die Frist
                for _ in range(40):
                    c.sendall(b"a"); time.sleep(0.2)
            except OSError:
                dropped = True
            if not dropped:
                dropped = c.recv(100) == b""
            self.assertTrue(dropped)
            self.assertLess(time.monotonic() - t0, 5)
            c.close()
            # normale Anfrage geht weiter durch
            code = urllib.request.urlopen(f"http://127.0.0.1:{s.server_address[1]}/api/ping", timeout=5).status
            self.assertEqual(code, 200)
        finally:
            a.HEADER_DEADLINE = old

    def test_plaetze_je_ipv6_64_gezaehlt(self):
        s = self._srv()
        old = a.MAX_CONN_PER_IP
        a.MAX_CONN_PER_IP = 4
        try:
            # je Adresse höchstens 4, je /64 höchstens 16 (Heimnetz teilt sich ein /64)
            for i in range(4):
                self.assertTrue(s._admit("2001:db8:1:2::1"))
            self.assertFalse(s._admit("2001:db8:1:2::1"))
            for i in range(12):
                self.assertTrue(s._admit(f"2001:db8:1:2::{i + 2}"))      # andere Geräte im selben /64
            self.assertFalse(s._admit("2001:db8:1:2:ffff::9"))          # /64 voll
            self.assertTrue(s._admit("2001:db8:1:3::1"))               # anderes /64
            self.assertEqual(s._conns["2001:db8:1:2::/64"], 16)
            s._release("2001:db8:1:2::1")
            self.assertEqual(s._conns["2001:db8:1:2::/64"], 15)
            self.assertEqual(s._conns["2001:db8:1:2::1"], 3)
            self.assertTrue(s._admit("2001:db8:1:2::77"))
            # IPv4: nur je Adresse
            self.assertEqual(a.conn_keys("192.168.1.5"), ["192.168.1.5"]); self.assertEqual(a.conn_keys("::ffff:192.168.1.5"), ["192.168.1.5"])
        finally:
            a.MAX_CONN_PER_IP = old

    def test_acht_plaetze_fuer_loopback(self):
        s = self._srv()
        old = a.MAX_CONN, a.MAX_CONN_PER_IP
        a.MAX_CONN, a.MAX_CONN_PER_IP = 16, 1000
        try:
            n = 0
            while s._admit(f"10.{n // 250}.{n % 250}.1"):
                n += 1
            self.assertEqual(n, 16 - a.LOOPBACK_RESERVE)
            self.assertFalse(s._admit("10.9.9.9"))
            for _ in range(8):
                self.assertTrue(s._admit("127.0.0.1"))
            self.assertFalse(s._admit("127.0.0.1"))            # alles voll
            self.assertEqual(a.conn_keys("127.0.0.1"), ["127.0.0.1"]); self.assertEqual(a.conn_keys("::1"), ["::1"])
            s._release("127.0.0.1")
            self.assertTrue(s._admit("::1"))
            self.assertTrue(a.loopback_ip("::ffff:127.0.0.1")); self.assertFalse(a.loopback_ip("192.168.1.2"))
        finally:
            a.MAX_CONN, a.MAX_CONN_PER_IP = old

    def test_preisdatei_fester_ort_ohne_freigaben_suche(self):
        d, cfg = tempfile.mkdtemp(), tempfile.mkdtemp()
        os.makedirs(f"{d}/s/nzblab-prices"); write(f"{d}/s/nzblab-prices/prices.json", "{}")
        old = (a.PRICES_FILE, a.FILES_ROOT, a.CONFIG, dict(a._PRICES_FOUND), os.environ.pop("NZBLAB_PRICES_SCAN_SHARES", None))
        try:
            a.PRICES_FILE, a.FILES_ROOT, a.CONFIG = "", d, cfg
            a._PRICES_FOUND.update(path="", checked=None)
            self.assertEqual(a.prices_path(now=1000), f"{cfg}/prices.json")        # Standard: keine Suche in Freigaben
            a.save_settings({"prices_scan_shares": 1})
            self.assertEqual(a.prices_path(now=1000), f"{d}/s/nzblab-prices/prices.json")
            a.save_settings({"prices_scan_shares": 0})
            a._PRICES_FOUND.update(path="", checked=None)
            self.assertEqual(a.prices_path(now=1000), f"{cfg}/prices.json")
            a.PRICES_FILE = "/x/prices.json"
            self.assertEqual(a.prices_path(), "/x/prices.json")
        finally:
            a.PRICES_FILE, a.FILES_ROOT, a.CONFIG = old[:3]
            a._PRICES_FOUND.clear(); a._PRICES_FOUND.update(old[3])
            if old[4] is not None:
                os.environ["NZBLAB_PRICES_SCAN_SHARES"] = old[4]

    def test_preisdatei_suchadressen_nur_https(self):
        q = {"hdd8": {"label": "8 TB", "tb": 8, "history": [], "search_url": "javascript:alert(1)", "alt_search_url": "http://evil.example/x",
                      "browser_url": "intent://x", "best": {"name": "X", "chf": 1.0, "link": "https://ok.example/a"}},
             "hdd4": {"label": "4", "tb": 4, "history": [], "search_url": "https://shop.example/s?q=1", "alt_search_url": 5}}
        d = a.sanitize_tool_prices({"updated": time.time(), "queries": q})["queries"]
        self.assertEqual((d["hdd8"]["search_url"], d["hdd8"]["alt_search_url"], d["hdd8"]["browser_url"]), ("", "", ""))
        self.assertEqual(d["hdd8"]["best"]["link"], "https://ok.example/a")
        self.assertEqual((d["hdd4"]["search_url"], d["hdd4"]["alt_search_url"]), ("https://shop.example/s?q=1", ""))


class Gesamtpruefung1aTest(unittest.TestCase):
    """Agent-Fehler aus der Gesamtprüfung (G1–G11)."""

    # G3: Messfaden stirbt nicht, auch wenn die erste Messung wirft
    def test_g3_erste_messung_wirft_faden_laeuft_weiter(self):
        added = threading.Event()

        class Smp:
            n = 0

            def sample(self):
                Smp.n += 1
                if Smp.n == 1:
                    raise OSError("hwmon verschwunden")
                return {"t": int(time.time()), "cpu": 1.0}

        class St:
            def add(self, s):
                added.set()

            def roll_hour(self, h):
                pass

        class Wa:
            def feed(self, s):
                pass

        stop = threading.Event()
        with patch.object(a, "INTERVAL", 0.01), patch.object(a, "load_container_names"), contextlib.redirect_stdout(io.StringIO()):
            th = threading.Thread(target=a.run_sampler, args=(St(), Smp(), Wa(), stop), daemon=True)
            th.start()
            self.assertTrue(added.wait(5))
            stop.set()
            th.join(5)
        self.assertFalse(th.is_alive())

    # G4: /api/now misst nie zweimal gleichzeitig
    def test_g4_live_now_mit_sperre(self):
        state = {"in": 0, "max": 0, "calls": 0}

        class Smp:
            def sample(self):
                state["in"] += 1
                state["max"] = max(state["max"], state["in"])
                state["calls"] += 1
                time.sleep(0.15)
                state["in"] -= 1
                return {"n": state["calls"]}

        live = a.LiveNow(Smp())
        res = []
        ts = [threading.Thread(target=lambda: res.append(live.get())) for _ in range(6)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(state["max"], 1)
        self.assertEqual(state["calls"], 1)
        self.assertTrue(all(r == {"n": 1} for r in res))

    # G2: Uhr springt zurück: Raten und Zwischenspeicher bleiben richtig
    def test_g2_netzrate_ohne_wanduhr(self):
        with tempfile.TemporaryDirectory() as d:
            proc, sysd = os.path.join(d, "proc"), os.path.join(d, "sys")
            os.makedirs(os.path.join(proc, "1/net")); os.makedirs(sysd)

            def dev(rx, tx):
                wfile(os.path.join(proc, "1/net/dev"), "w", "h1\nh2\n    lo: 5 0 0 0 0 0 0 0 5 0 0 0 0 0 0 0\n"
                      f"  eth0: {rx} 0 0 0 0 0 0 0 {tx} 0 0 0 0 0 0 0\n")
            smp = a.Sampler(sysd, proc)
            dev(1000, 500)
            with patch.object(a.time, "time", return_value=1_800_000_000.0), patch.object(a.time, "monotonic", return_value=100.0):
                smp.sample()
            dev(3000, 1500)
            with patch.object(a.time, "time", return_value=1_700_000_000.0), patch.object(a.time, "monotonic", return_value=102.0):
                s = smp.sample()
            self.assertEqual(s["net"]["eth0"], {"rx": 1000, "tx": 500})      # 2000 Bytes in 2 s, nicht in 0,001 s
            self.assertEqual(s["t"], 1_700_000_000)                           # Zeitstempel bleibt Wanduhr

    def test_g2_zwischenspeicher_ohne_wanduhr(self):
        a._HOST_CACHE.clear()
        calls = []

        def fn():
            calls.append(1)
            return {"n": len(calls)}
        with patch.object(a.time, "time", return_value=2_000_000_000.0):
            a.cached("g2", fn, ttl=30)
        with patch.object(a.time, "time", return_value=1_000_000_000.0):      # Uhr eine Weile zurück
            a.cached("g2", fn, ttl=30)
        self.assertEqual(len(calls), 1)
        a._HOST_CACHE.clear()

    # G1: Logzeiten ohne/mit falscher Zeitzone
    def test_g1_iso_mit_zone(self):
        self.assertEqual(a._log_time("2026-11-24T10:30:00.123+01:00 nas kernel: x", None), calendar_ts(2026, 11, 24, 9, 30, 0))
        self.assertEqual(a._log_time("2026-11-24T10:30:00Z nas x", None), calendar_ts(2026, 11, 24, 10, 30, 0))
        self.assertEqual(a._log_time("2026-11-24T10:30:00-0530 nas x", None), calendar_ts(2026, 11, 24, 16, 0, 0))

    def _g1_logs(self, shift_h):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        now = int(time.time())
        ts = time.strftime("%b %e %H:%M:%S", time.gmtime(now - 600 + shift_h * 3600))
        ts2 = time.strftime("%b %e %H:%M:%S", time.gmtime(now - 700 + shift_h * 3600))
        write(f"{d}/log/syslog", f"{ts2} nas move: mover: started\n{ts} nas kernel: blk_update_request: I/O error, dev sda, sector 1\n")
        return d, now

    def test_g1_hostzeitzone_wird_benutzt(self):
        import datetime
        d, now = self._g1_logs(2)
        with patch.object(a, "_host_tz", return_value=datetime.timezone(datetime.timedelta(hours=2))):
            r = a.collect_logs(f"{d}/log", hours=24, limit=50, now=now)
            m = a.mover_log(f"{d}/log", now)
        self.assertTrue(any("I/O error" in l["text"] for l in r["lines"]))
        self.assertEqual(m["state"], "running")
        self.assertEqual(m["started"], now - 700)

    def test_g1_ohne_zone_frische_zeilen_gehen_nicht_verloren(self):
        d, now = self._g1_logs(1)                      # NAS in UTC+1, Container in UTC ohne Hostzone: Zeilen liegen «in der Zukunft»
        old = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        try:
            with patch.object(a, "_zone_known", return_value=False):
                r = a.collect_logs(f"{d}/log", hours=24, limit=50, now=now)
                m = a.mover_log(f"{d}/log", now)
                self.assertIsNone(a._log_future_ok(now + 20 * 3600, now))   # wirklich unbrauchbare Zukunft bleibt draussen
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()
        self.assertTrue(any("I/O error" in l["text"] for l in r["lines"]))
        self.assertEqual(m["state"], "running")

    def test_g1_zweiter_mover_lauf_ist_running(self):
        # Zone unbekannt, NAS UTC+1: Lauf 1 09:40-09:50, Lauf 2 seit 10:10, jetzt 10:30 (Container-Uhr), Zeilen stehen 1 h vor
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        now = calendar.timegm((2026, 6, 10, 10, 30, 0))
        def ts(h, m):
            return time.strftime("%b %e %H:%M:%S", (2026, 6, 10, h + 1, m, 0, 0, 0, -1))
        write(f"{d}/log/syslog", f"{ts(9,40)} nas move: mover: started\n{ts(9,50)} nas move: mover: finished\n{ts(10,10)} nas move: mover: started\n")
        old = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        try:
            with patch.object(a, "_zone_known", return_value=False):
                m = a.mover_log(f"{d}/log", now)
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()
        self.assertEqual(m["state"], "running")
        self.assertIsNone(m["ended"])

    def test_g1_bekannte_zone_vorjahreszeile_ist_kein_frischer_fehler(self):
        now = 1_800_000_000
        with patch.object(a, "_zone_known", return_value=True):
            self.assertIsNone(a._log_future_ok(now + 10 * 3600, now))       # Vorjahreszeile «10 h in der Zukunft»
            self.assertEqual(a._log_future_ok(now - 5, now), now - 5)
        with patch.object(a, "_zone_known", return_value=False):
            self.assertEqual(a._log_future_ok(now + 10 * 3600, now, clip=False), now + 10 * 3600)

    # G5: SMART-Helfer übersteht Zeitüberschreitung; beendeter Helfer wird abgeholt
    def test_g5_timeout_behaelt_helfer_und_verwirft_spaete_antwort(self):
        parent, child = socket.socketpair()
        self.addCleanup(parent.close)
        self.addCleanup(child.close)
        ev = threading.Event()

        def peer():
            f = child.makefile("rwb")
            f.readline()
            ev.wait(5)
            f.write(json.dumps({"rc": 0, "out": "alt"}).encode() + b"\n"); f.flush()
            f.readline()
            f.write(json.dumps({"rc": 0, "out": "neu"}).encode() + b"\n"); f.flush()
        th = threading.Thread(target=peer, daemon=True)
        th.start()
        h = a.SmartHelper()
        h.sock = parent
        with patch.object(a, "SMART_TIMEOUT", -9.9), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(h.call("scan"), (126, ""))
        self.assertIsNotNone(h.sock)
        self.assertFalse(h.lost)
        ev.set()
        with patch.object(a, "SMART_TIMEOUT", 5), patch.object(a, "run_smartctl", side_effect=AssertionError("kein eigenes smartctl")):
            self.assertEqual(h.call("scan"), (0, "neu"))
        th.join(5)

    def test_g5_scan_timeout_eigener_text(self):
        h = a.SmartHelper()
        h.call = lambda op, dev=None, dtype=None: (126, "")
        h.timed_out = True
        mon = a.SmartMonitor(a.Store(":memory:"), h, enabled=True)
        mon.poll()
        self.assertIn("antwortet nicht", mon.error)
        self.assertNotIn("devices", mon.error)

    @unittest.skipUnless(hasattr(os, "fork"), "nur mit fork prüfbar")
    def test_g5_lose_beendet_lebenden_helfer(self):
        parent, child = socket.socketpair()
        pid = os.fork()
        if pid == 0:
            time.sleep(30)
            os._exit(0)
        child.close()
        h = a.SmartHelper()
        h.sock, h.pid = parent, pid
        t0 = time.monotonic()
        h._lose()
        self.assertLess(time.monotonic() - t0, 1.5)
        with self.assertRaises(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)

    @unittest.skipUnless(hasattr(os, "fork"), "nur mit fork prüfbar")
    def test_g5_beendeter_helfer_wird_abgeholt(self):
        parent, child = socket.socketpair()
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        child.close()
        h = a.SmartHelper()
        h.sock, h.pid = parent, pid
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(h.call("scan"), (126, ""))
        self.assertTrue(h.lost)
        self.assertIsNone(h.sock)
        with self.assertRaises(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)                # schon abgeholt: kein Zombie
        with patch.object(a, "run_smartctl", side_effect=AssertionError("ohne Rechte nicht starten")):
            self.assertEqual(h.call("scan"), (126, ""))
        mon = a.SmartMonitor(a.Store(":memory:"), h, enabled=True)
        mon.poll()
        self.assertIn("SMART-Helfer beendet", mon.current()["error"])

    # G7: Zukunftszeit löscht keinen Verlauf
    def test_g7_zukunftszeit_loescht_nichts(self):
        st = a.Store(":memory:")
        now = int(time.time())
        for i in range(3):
            st.add({"t": now - i * 86400, "cpu": 1.0})
            st.add_series(now - i * 86400, {"disk:sda": 30 + i})
        st.add_event("heat", "warn", "t", "x", t=now - 80 * 86400)
        far = now + 400 * 86400
        st.add({"t": far, "cpu": 2.0})
        st.add_series(far, {"disk:sda": 99})
        st.add_event("heat", "warn", "t2", "y", t=far)
        self.assertEqual(len(st.raw(0)), 4)
        self.assertEqual(st.db.execute("SELECT COUNT(*) FROM series").fetchone()[0], 3)       # Roh: 2 Tage Aufbewahrung gegen das letzte echte Datum
        self.assertEqual(st.db.execute("SELECT COUNT(*) FROM series_h").fetchone()[0], 4)
        self.assertEqual(len(st.events(0)), 2)
        # normales Aufräumen funktioniert weiter
        st2 = a.Store(":memory:")
        st2.add({"t": now - 20 * 86400, "cpu": 1.0})
        st2.add({"t": now, "cpu": 1.0})
        st2.add({"t": now + 10, "cpu": 1.0})            # nach einer langen Lücke räumt schon die nächste Messung auf
        self.assertEqual(len(st2.raw(0)), 2)

    # G10
    def test_g10_ipv4_gemappt(self):
        self.assertTrue(a.from_private_net("::ffff:192.168.1.2"))
        self.assertTrue(a.from_private_net("::ffff:10.0.0.7"))
        self.assertTrue(a.from_private_net("::ffff:172.17.0.1"))
        self.assertFalse(a.from_private_net("::ffff:172.17.0.2"))
        self.assertFalse(a.from_private_net("::ffff:8.8.8.8"))
        self.assertFalse(a.from_private_net("2001:db8::1"))

    # G11
    def test_g11_dup_fehler_schliesst_socket(self):
        srv = a.make_server("127.0.0.1", 0, a.make_handler(a.Store(":memory:"), lambda: {}, "geheim"), tls=object())
        self.addCleanup(srv.server_close)
        req = unittest.mock.MagicMock()
        req.dup.side_effect = OSError(24, "Too many open files")
        with patch.object(srv, "shutdown_request") as sd:
            srv.process_request_thread(req, ("127.0.0.1", 5555))
        sd.assert_called_once_with(req)


class Agent1205Test(unittest.TestCase):
    """1.20.5 (Tester-Feedback Unraid): «Heute» zählt wie die App (HeuteEinordnung), Quellen mit Grund, messages-Rückfall,
    leerer Container-Ordner, Datei mit dem Namen des NAS."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def today(self, **kw):
        args = dict(files_root=f"{self.d}/s", notify_dir=f"{self.d}/n", log_dir=f"{self.d}/log", docker_dir=f"{self.d}/docker")
        args.update(kw)
        return a.Today(a.Store(":memory:"), **args)

    def notify(self, sub, name, ts, importance, subject):
        write(f"{self.d}/n/{sub}/{name}.notify", f'timestamp={ts}\nsubject="{subject}"\nimportance="{importance}"\n')

    # Dieselben Fälle wie HeuteEinordnung.stufe in der App (Kotlin): Stufe err = Fehler; warn = Warnung, ausser neues Gerät im
    # Heimnetz und gelesene Unraid-Meldung (Hinweis); alles andere Info (auch «Platte angelaufen»)
    PARITY = [
        ({"kind": "docker", "level": "err"}, "error"),
        ({"kind": "download", "level": "err"}, "error"),
        ({"kind": "unraid", "level": "err", "unread": False}, "error"),
        ({"kind": "unraid", "level": "warn", "unread": True}, "warning"),
        ({"kind": "unraid", "level": "warn", "unread": False}, "notice"),
        ({"kind": "unraid", "level": "warn"}, "notice"),
        ({"kind": "lan", "level": "warn"}, "notice"),
        ({"kind": "syslog", "level": "warn"}, "warning"),
        ({"kind": "heat", "level": "warn"}, "warning"),
        ({"kind": "disk", "level": "info", "title": "Platte disk1 angelaufen"}, "info"),
        ({"kind": "download", "level": "info"}, "info"),
        ({"kind": "unraid", "level": "info", "unread": True}, "info"),
    ]

    def test_einordnung_wie_app(self):
        for e, want in self.PARITY:
            self.assertEqual(a.Today.grade(e), want, e)

    def test_einordnung_gleich_in_web_html(self):
        """Die Browser-Seite rechnet mit derselben Regel (node, falls vorhanden; sonst nur Textprüfung)."""
        with open(os.path.join(os.path.dirname(os.path.abspath(a.__file__)), "web.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertNotIn("Quellen nicht verbunden", html)
        self.assertNotIn("Quelle nicht verbunden", html)
        self.assertIn("«Log excerpts» auf 1", html)
        self.assertIn('e.kind === "lan" || (e.kind === "unraid" && !e.unread)', html)
        node = shutil.which("node")
        if not node:
            return
        start = html.index("function grade(e)")
        js = html[start:html.index("const isProblem", start)]
        js += "const cases = " + json.dumps([e for e, _ in self.PARITY]) + ";\nconsole.log(JSON.stringify(cases.map(grade)));\n"
        import subprocess
        out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [w for _, w in self.PARITY])

    def test_tester_szenario_unraid(self):
        """Wie im Bildschirmfoto: viele Unraid-Warnungen (teils gelesen), ein neues Gerät, angelaufene Platte, ein Alarm;
        Log-Pfad eingebunden, aber Schalter NZBLAB_LOGS aus; kein SABnzbd; Container-Ordner leer (falsche Hostseite)."""
        now = int(time.time())
        for i in range(20):
            self.notify("unread", f"w{i}", now - 100 - i, "warning", f"Warnung {i}")
        for i in range(15):
            self.notify("archive", f"r{i}", now - 200 - i, "warning", f"Gelesen {i}")
        for i in range(36):
            self.notify("unread", f"i{i}", now - 300 - i, "normal", f"Info {i}")
        self.notify("unread", "alarm", now - 50, "alert", "Array-Alarm")
        store = a.Store(":memory:")
        store.add_event("lan", "warn", "Neues Gerät im Heimnetz", "Gerät")
        store.add_wake(now - 30, "disk1", {"quiet_min": 40, "top": []})
        os.makedirs(f"{self.d}/docker")
        write(f"{self.d}/log/syslog", time.strftime("%b %d %H:%M:%S", time.localtime(now - 10)) + " nas kernel: I/O error\n")
        t = a.Today(store, files_root=f"{self.d}/s", notify_dir=f"{self.d}/n", log_dir=f"{self.d}/log", docker_dir=f"{self.d}/docker")
        with patch.object(a, "LOGS_ON", False):
            r = t.collect(24)
        s = r["summary"]
        self.assertEqual(s["errors"], 1)
        self.assertEqual(s["warnings"], 20)                  # vorher 36: gelesene Meldungen und neues Gerät zählten mit
        self.assertEqual(s["notices"], 16)
        self.assertEqual(s["failed"], 0)
        self.assertEqual(s["problems"], 21)
        self.assertEqual(s["unread"], 57)
        # Probleme-Zahl = Liste unter «Probleme» (wie die App: Fehler + Warnungen in der Liste)
        self.assertEqual(sum(1 for e in r["items"] if a.Today.grade(e) in ("error", "warning")), s["problems"])
        wake = [e for e in r["items"] if e["kind"] == "disk"]
        self.assertEqual((len(wake), wake[0]["level"]), (1, "info"))
        self.assertEqual([e for e in r["items"] if e["kind"] == "syslog"], [])
        rs = r["source_reasons"]
        self.assertEqual(rs["syslog"], "off")
        self.assertEqual(rs["downloads"], "unused")
        self.assertEqual(rs["docker"], "empty")
        self.assertIs(rs["unraid"], True)
        # «sources» bleibt reines Ja/Nein mit denselben Schlüsseln wie bisher (ältere Apps)
        self.assertEqual(r["sources"], {"unraid": True, "downloads": False, "docker": False, "syslog": False})
        self.assertTrue(all(isinstance(v, bool) for v in r["sources"].values()))

    def test_systemprotokoll_gruende(self):
        t = self.today()
        with patch.object(a, "LOGS_ON", False):
            self.assertEqual(t.syslog_state(), "off")
        with patch.object(a, "LOGS_ON", True):
            self.assertEqual(t.syslog_state(), "no_path")
            os.makedirs(f"{self.d}/log")
            self.assertEqual(t.syslog_state(), "no_file")
            write(f"{self.d}/log/kern.log", "x\n")
            self.assertEqual(t.syslog_state(), "no_file")
            write(f"{self.d}/log/messages", "x\n")
            self.assertIs(t.syslog_state(), True)
            self.assertTrue(t.sources()["syslog"])

    def test_systemprotokoll_nur_root_lesbar(self):
        """VM-Test 1.20.5: Synology (PUID 1026) und TrueNAS (PUID 8099) dürfen messages/syslog nicht lesen. Grund «unreadable»,
        «sources» bleibt true wie bis 1.20.4 (ältere Apps sagen sonst «Schalter/Pfad ergänzen»). Abgeschaltet bleibt «off»."""
        t = self.today()
        write(f"{self.d}/log/messages", "geheimer Inhalt\n")
        real_open = open

        def no_read(path, *x, **k):
            if str(path).endswith(("/log/messages", "/log/syslog")):
                raise PermissionError(13, "Permission denied")
            return real_open(path, *x, **k)
        with patch.object(a, "LOGS_ON", True), patch("builtins.open", no_read):
            self.assertEqual(t.syslog_state(), "unreadable")
            st = t.source_states()
            self.assertEqual(st["syslog"], "unreadable")
            self.assertIs(t.sources(st)["syslog"], True)
            r = t.collect(24)
            self.assertEqual(r["source_reasons"]["syslog"], "unreadable")
            self.assertIs(r["sources"]["syslog"], True)
            self.assertNotIn("geheimer Inhalt", json.dumps(r))
            self.assertEqual([e for e in r["items"] if e["kind"] == "syslog"], [])
        with patch.object(a, "LOGS_ON", False), patch("builtins.open", no_read):
            self.assertEqual(t.syslog_state(), "off")
            self.assertIs(t.sources()["syslog"], False)
        # syslog unlesbar, obwohl messages lesbar wäre: zählt die gewählte Datei (syslog hat Vorrang)
        write(f"{self.d}/log/syslog", "x\n")
        with patch.object(a, "LOGS_ON", True), patch("builtins.open", no_read):
            self.assertEqual(t.syslog_state(), "unreadable")
        with patch.object(a, "LOGS_ON", True):
            self.assertIs(t.syslog_state(), True)

    def test_web_html_kennt_systemprotokoll_unlesbar(self):
        html = _read_text(os.path.join(os.path.dirname(os.path.abspath(a.__file__)), "web.html"))
        self.assertIn("unreadable: \"Systemprotokoll (freiwillig): Die Datei darf nur root lesen.", html)
        self.assertIn("PUID=0 gibt dem Container mehr Rechte, der Agent liest aber weiterhin nur.", html)

    def test_messages_rueckfall_geschwaerzt(self):
        now = int(time.time())
        iso = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 60))
        bsd = time.strftime("%b %d %H:%M:%S", time.localtime(now - 90))
        write(f"{self.d}/log/messages",
              f"{iso} DS920 kernel: [123.4] ata1: failed command READ from 192.168.1.77 mail bob@example.com\n"
              f"{bsd} DS920 synoscgi_SYNO.Core[42]: error: cannot open /volume1/x token=abcdef123456\n"
              f"{iso} DS920 kernel: alles gut\n")
        t = self.today()
        with patch.object(a, "LOGS_ON", False):
            self.assertEqual([e for e in t.collect(24)["items"] if e["kind"] == "syslog"], [])
        with patch.object(a, "LOGS_ON", True):
            r = t.collect(24)
        items = [e for e in r["items"] if e["kind"] == "syslog"]
        self.assertEqual(len(items), 2, items)
        self.assertEqual({e["title"] for e in items}, {"Systemprotokoll: kernel", "Systemprotokoll: synoscgi_SYNO.Core"})
        blob = json.dumps(items)
        for secret in ("192.168.1.77", "bob@example.com", "abcdef123456", "DS920"):
            self.assertNotIn(secret, blob, secret)
        self.assertTrue(all(len(e["text"]) <= 310 for e in items))
        self.assertIs(r["source_reasons"]["syslog"], True)
        # syslog hat Vorrang vor messages
        write(f"{self.d}/log/syslog", time.strftime("%b %d %H:%M:%S", time.localtime(now - 5)) + " nas emhttpd: error: Unraid\n")
        with patch.object(a, "LOGS_ON", True):
            titles = {e["title"] for e in t.collect(24)["items"] if e["kind"] == "syslog"}
        self.assertEqual(titles, {"Systemprotokoll: emhttpd"})

    def test_container_ordner_gruende(self):
        t = self.today()
        self.assertEqual(t.docker_state(), "no_path")
        os.makedirs(f"{self.d}/docker")
        self.assertEqual(t.docker_state(), "empty")                  # Docker hat bei falscher Hostseite einen leeren Ordner angelegt
        os.makedirs(f"{self.d}/docker/zufall")
        self.assertEqual(t.docker_state(), "empty")                  # kein Container-Ordner darin
        write(f"{self.d}/docker/abc/config.v2.json", '{"Name": "/plex", "State": {}}')
        self.assertIs(t.docker_state(), True)
        real_open = open

        def no_read(path, *x, **k):
            if str(path).endswith("config.v2.json"):
                raise PermissionError(13, "Permission denied")
            return real_open(path, *x, **k)
        with patch("builtins.open", no_read):
            self.assertEqual(t.docker_state(), "unreadable")         # nur root darf lesen (PUID ohne root)
        with patch.object(a.os, "listdir", side_effect=PermissionError(13, "Permission denied")):
            self.assertEqual(t.docker_state(), "unreadable")
        self.assertTrue(t.sources()["docker"])

    def test_downloads_nur_mit_sabnzbd(self):
        import sqlite3
        t = self.today()
        self.assertEqual(t.downloads_state(), "unused")
        # SABnzbd-Container (Image), aber kein Verlauf lesbar → Hinweis
        write(f"{self.d}/docker/abc/config.v2.json", json.dumps({"Name": "/downloader", "Config": {"Image": "lscr.io/linuxserver/sabnzbd:latest",
                                                                                              "Env": ["API_KEY=geheim"]}}))
        t._sab = (0, None, False)
        self.assertEqual(t.downloads_state(), "not_found")
        # Ordner in appdata ohne Verlauf → neuer Grund «no_history» mit Ordnername (1.20.11)
        t2 = self.today(docker_dir=f"{self.d}/nix")
        os.makedirs(f"{self.d}/s/appdata/SABnzbd")
        self.assertEqual(t2.downloads_state(), "no_history")
        self.assertEqual(t2.collect(24)["source_details"]["downloads"], "SABnzbd")
        self.assertEqual(t2.collect(24)["source_reasons"]["downloads"], "no_history")
        self.assertFalse(t2.sources()["downloads"])
        # Mit Verlauf → an
        os.makedirs(f"{self.d}/s/appdata/sabnzbd/admin")
        db = sqlite3.connect(f"{self.d}/s/appdata/sabnzbd/admin/history1.db")
        db.execute("CREATE TABLE history (completed INTEGER, name TEXT, category TEXT, status TEXT, bytes INTEGER, fail_message TEXT)")
        db.commit(); db.close()
        t3 = self.today(docker_dir=f"{self.d}/nix")
        self.assertIs(t3.downloads_state(), True)
        self.assertTrue(t3.sources()["downloads"])

    def test_sab_ordner_mit_grossbuchstaben_wird_gefunden(self):
        """1.20.11 (Tester): «SABnzbd»/«Sabnzbd» in appdata: der Verlauf wird gefunden (früher nur kleingeschrieben)."""
        for name in ("SABnzbd", "Sabnzbd", "binhex-SABnzbd"):
            root = tempfile.mkdtemp()
            write(f"{root}/appdata/{name}/admin/history1.db", "x")
            t = a.Today(a.Store(":memory:"), files_root=root, docker_dir=f"{root}/nix")
            self.assertTrue((t.sab_db() or "").endswith("history1.db"), name)
            self.assertIs(t.downloads_state(), True, name)

    def test_sab_symlink_aus_dem_ordner_wird_nicht_verfolgt(self):
        root = tempfile.mkdtemp(); out = tempfile.mkdtemp()
        write(f"{out}/admin/history1.db", "x")
        os.makedirs(f"{root}/appdata")
        os.symlink(out, f"{root}/appdata/SABnzbd")
        t = a.Today(a.Store(":memory:"), files_root=root, docker_dir=f"{root}/nix")
        self.assertIsNone(t.sab_db())

    def test_audit_docker_unlesbar_bleibt_ja_fuer_alte_apps(self):
        """Audit 1.20.5: Pfad da, aber nur root darf lesen → «sources» bleibt true (ältere Apps sagen sonst fälschlich «Pfad ergänzen»),
        der Grund steht in «source_reasons». Leerer Ordner (falsche Hostseite) → false."""
        t = self.today()
        with patch.object(t, "docker_state", return_value="unreadable"):
            st = t.source_states()
            self.assertEqual(st["docker"], "unreadable")
            self.assertIs(t.sources(st)["docker"], True)
        for why in ("empty", "no_path"):
            with patch.object(t, "docker_state", return_value=why):
                self.assertIs(t.sources()["docker"], False, why)

    def test_audit_sab_seen_kaputtes_json_und_keine_env(self):
        """Audit 1.20.5: tief verschachteltes oder kaputtes config.v2.json bricht «Heute» nicht ab; Env-Inhalte erscheinen nirgends."""
        write(f"{self.d}/docker/a/config.v2.json", "[" * 200000)
        write(f"{self.d}/docker/b/config.v2.json", "{kaputt")
        write(f"{self.d}/docker/c/config.v2.json", json.dumps({"Name": "/sab", "Config": {"Image": "lscr.io/linuxserver/sabnzbd",
                                                                                       "Env": ["SAB_API_KEY=supergeheim123"]}}))
        t = self.today()
        r = t.collect(24)
        self.assertEqual(r["source_reasons"]["downloads"], "not_found")
        self.assertNotIn("supergeheim123", json.dumps(r))

    def test_audit_bsd_zeile_iso_im_text_verschiebt_nicht(self):
        """Audit 1.20.5: eine ISO-Zeit im Meldungstext einer BSD-Zeile darf die Zeit nicht bestimmen (Zeile «verstecken»)."""
        now = int(time.time())
        bsd = time.strftime("%b %d %H:%M:%S", time.localtime(now - 30))
        write(f"{self.d}/log/syslog", f"{bsd} nas app: 2001-01-01T00:00:00Z error: verstecke mich\n")
        with patch.object(a, "LOGS_ON", True):
            items = [e for e in self.today().collect(24)["items"] if e["kind"] == "syslog"]
        self.assertEqual(len(items), 1, items)
        self.assertLess(abs(items[0]["t"] - (now - 30)), 5)
        self.assertEqual(items[0]["title"], "Systemprotokoll: app")

    def test_hostname_datei(self):
        f = f"{self.d}/hostname"
        self.assertEqual(a.hostname_state(f), "missing")
        os.makedirs(f)                                               # falsche Hostseite: Docker legt einen leeren Ordner an
        self.assertEqual(a.hostname_state(f), "dir")
        with patch.object(a, "HOST_HOSTNAME_FILE", f):
            self.assertEqual(a.nas_hostname(), a.socket.gethostname())   # Rückfall auf die Container-Kennung, kein Absturz
        os.rmdir(f)
        write(f, "  \n")
        self.assertEqual(a.hostname_state(f), "invalid")
        write(f, "Tower\n")
        self.assertIs(a.hostname_state(f), True)
        with patch.object(a, "HOST_HOSTNAME_FILE", f):
            self.assertEqual(a.nas_hostname(), "Tower")
            self.assertIs(self.today().source_states()["hostname"], True)

    def test_endpunkte(self):
        os.makedirs(f"{self.d}/docker")
        srv = Server115(today=self.today())
        try:
            code, r, _ = srv.get("/api/today")
            self.assertEqual(code, 200)
            self.assertEqual(set(r["sources"]), {"unraid", "downloads", "docker", "syslog"})
            self.assertEqual(set(r["source_reasons"]), {"unraid", "downloads", "docker", "syslog", "hostname"})
            self.assertEqual(r["source_reasons"]["docker"], "empty")
            for k in ("downloads", "failed", "errors", "warnings", "unread", "problems", "notices"):
                self.assertIsInstance(r["summary"][k], int, k)
            code, info, _ = srv.get("/api/info")
            self.assertEqual(info["version"], "1.22.0")
            self.assertIn(info["hostname_file"], (True, "missing", "dir", "invalid"))
            self.assertEqual(srv.get("/api/today", tok="falsch")[0], 401)      # Token-Schutz unverändert
            self.assertEqual(srv.get("/api/today", tok=None)[0], 401)
        finally:
            srv.close()

    def test_vorlage_hostseiten_und_changelog(self):
        import xml.etree.ElementTree as ET
        root = ET.parse(os.path.join(os.path.dirname(os.path.abspath(a.__file__)), "unraid", "nzblab-agent.xml")).getroot()
        desc = {c.get("Target"): c.get("Description") for c in root.iter("Config")}
        self.assertIn("enter /etc/hostname as the HOST path", desc["/host/etc/hostname"])
        self.assertIn("enter /var/lib/docker/containers as the HOST path", desc["/host/docker/containers"])
        self.assertIn("enter /boot/config/wireguard as the HOST path", desc["/host/boot/config/wireguard"])
        self.assertIn("enter /var/log as the HOST path", desc["/host/log"])
        self.assertIn("Log excerpts (optional)", desc["/host/log"])
        self.assertTrue(root.findtext("Changes").startswith("1.22.0:"))


class FilesScheduleTest(unittest.TestCase):
    """1.20.6 (Tester-Rückmeldung: Index alle 6 Stunden weckte die Platten): Vorgabe einmal am Tag in der Nachtstunde."""
    H = 3600

    def test_vorgabe_taeglich_um_3_uhr(self):
        self.assertEqual(a.FILES_EVERY_H, 24.0)
        self.assertEqual(a.FILES_AT_HOUR, 3)
        self.assertEqual(a.files_at_hour(), 3)

    def test_ohne_index_sofort(self):
        self.assertTrue(a.files_due(0, 1000 * self.H, True, 24, 3, hour=14))
        self.assertTrue(a.files_due(900 * self.H, 1000 * self.H, False, 24, 3, hour=14))   # alte Datenbank ohne Ordnergrössen

    def test_nur_in_der_nachtstunde(self):
        now = 1000 * self.H
        self.assertFalse(a.files_due(now - 25 * self.H, now, True, 24, 3, hour=14))        # tagsüber nie, auch wenn fällig
        self.assertTrue(a.files_due(now - 23 * self.H, now, True, 24, 3, hour=3))          # nachts, auch knapp vor 24 Std.
        self.assertFalse(a.files_due(now - 6 * self.H, now, True, 24, 3, hour=3))          # nicht zweimal pro Nacht

    def test_woechentlich(self):
        now = 1000 * self.H
        self.assertFalse(a.files_due(now - 3 * 24 * self.H, now, True, 168, 3, hour=3))
        self.assertTrue(a.files_due(now - 7 * 24 * self.H + 2 * self.H, now, True, 168, 3, hour=3))

    def test_nas_nachts_aus_spaetestens_einen_tag_danach(self):
        now = 1000 * self.H
        self.assertTrue(a.files_due(now - 49 * self.H, now, True, 24, 3, hour=14))

    def test_krumme_stunden_in_ganzen_naechten(self):
        now = 1000 * self.H
        self.assertTrue(a.files_due(now - 20 * self.H, now, True, 30, 3, hour=3))          # 30 Std. = jede Nacht
        self.assertFalse(a.files_due(now - 23 * self.H, now, True, 36, 3, hour=3))         # 36 Std. = jede 2. Nacht
        self.assertTrue(a.files_due(now - 47 * self.H, now, True, 36, 3, hour=3))
        self.assertFalse(a.files_due(now - 47 * self.H, now, True, 60, 3, hour=3))         # 60 Std. = 2,5 → 3 Nächte wie in der App
        self.assertTrue(a.files_due(now - 71 * self.H, now, True, 60, 3, hour=3))

    def test_fehllauf_wird_nicht_jede_minute_wiederholt(self):
        class Idx:
            has_sizes = False
            builds = 0
            def available(self): return True
            def meta(self, k, d): return "0"
            def build(self): Idx.builds += 1
            def precompute(self): pass
        class Stop:
            n = 0
            def is_set(self): return Stop.n >= 5
            def wait(self, t): Stop.n += 1
        a.run_indexer(Idx(), Stop())
        self.assertEqual(1, Idx.builds)

    def test_kurzes_intervall_wie_frueher(self):
        now = 1000 * self.H
        self.assertIsNone(a.files_at_hour(6, 3))
        self.assertTrue(a.files_due(now - 6 * self.H, now, True, 6, 3, hour=14))
        self.assertFalse(a.files_due(now - 5 * self.H, now, True, 6, 3, hour=3))
        self.assertIsNone(a.files_at_hour(24, -1))                                          # FILES_AT_HOUR=-1: ohne feste Stunde
        self.assertTrue(a.files_due(now - 24 * self.H, now, True, 24, -1, hour=14))

    def test_status_nennt_intervall_und_stunde(self):
        d = tempfile.mkdtemp()
        try:
            idx = a.FileIndex(os.path.join(d, "files.db"), root=d)
            st = idx.status()
            self.assertEqual(st["every_hours"], 24.0)
            self.assertEqual(st["at_hour"], 3)
            idx.db.close()
        finally:
            shutil.rmtree(d)


def calendar_ts(y, mo, d, h, mi, s):
    import calendar
    return calendar.timegm((y, mo, d, h, mi, s))


def _read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class Agent1211CacheRootsTest(unittest.TestCase):
    """1.20.11: ohne CACHE_ROOTS zählt jeder als /host/mnt/<Pool> eingebundene Pool für die Mover-Aufteilung mit."""
    def test_pools_aus_mountinfo(self):
        d = tempfile.mkdtemp()
        try:
            mi = os.path.join(d, "mi")
            with open(mi, "w") as f:
                for mp in ("/host/mnt/user", "/host/mnt/nvme", "/host/mnt/disk1", "/host/mnt/remotes", "/host/mnt/.x", "/host/mnt/cache", "/config", "/host/mnt/a/b"):
                    f.write(f"1 2 0:5{len(mp)} / {mp} rw - ext4 /dev/x rw\n")
            with patch.object(a, "CACHE_ROOTS_FROM_ENV", False), patch.object(a, "CACHE_ROOTS", ["/host/mnt/cache"]):
                self.assertEqual(a.cache_roots(mi), ["/host/mnt/cache", "/host/mnt/nvme"])
            with patch.object(a, "CACHE_ROOTS_FROM_ENV", True), patch.object(a, "CACHE_ROOTS", ["/x"]):
                self.assertEqual(a.cache_roots(mi), ["/x"])
            self.assertEqual(a.CacheShares(roots=["/y"]).roots, ["/y"])
        finally:
            shutil.rmtree(d, ignore_errors=True)


class Agent1209ExklusivTest(unittest.TestCase):
    """1.20.9 (Tester): Unraid-«exklusive» Freigabe: /mnt/user/appdata ist ein Symlink auf /mnt/<pool>/appdata, der im Container
    ins Leere zeigt. share_dir lenkt nur Ziele unter /mnt/ auf /host/mnt/<pool>/… oder CACHE_ROOTS um; fehlt der Pool, nennt
    share_pool_missing seinen Namen."""
    def setUp(self):
        a._SHARE_MEMO.clear()
        self.d = tempfile.mkdtemp()
        self.user = os.path.join(self.d, "user")
        os.makedirs(self.user)
        self.cache = os.path.join(self.d, "cache")
        os.makedirs(os.path.join(self.cache, "appdata", "plex"))
        with open(os.path.join(self.cache, "appdata", "plex", "x.db"), "wb") as f:
            f.write(b"x" * 5000)
        self.link = os.path.join(self.user, "appdata")
        os.symlink("/mnt/cache/appdata", self.link)        # so legt Unraid es an: absolutes Ziel auf dem Host

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_folgt_dem_pool_in_cache_roots(self):
        with patch.object(a, "CACHE_ROOTS", [self.cache]), patch.object(a, "FILES_ROOT", self.user):
            self.assertEqual(a.share_dir(self.link), os.path.join(self.cache, "appdata"))
            self.assertEqual(a.share_pool_missing(self.link), "")
            r = a.AppdataSizes(ttl=3600).get(wait=5)
            self.assertTrue(r["available"])
            self.assertEqual(r["root"], os.path.join(self.cache, "appdata"))
            self.assertEqual([c["name"] for c in r["containers"]], ["plex"])
            self.assertNotIn("pool_missing", r)

    def test_pool_fehlt_wird_genannt(self):
        with patch.object(a, "CACHE_ROOTS", ["/nicht/da"]), patch.object(a, "FILES_ROOT", self.user):
            self.assertEqual(a.share_dir(self.link), self.link)
            self.assertEqual(a.share_pool_missing(self.link), "cache")
            r = a.AppdataSizes().get()
            self.assertFalse(r["available"])
            self.assertEqual(r["pool_missing"], "cache")

    def test_nur_ziele_unter_mnt(self):
        bad = os.path.join(self.user, "boese")
        os.symlink("/config", bad)
        rel = os.path.join(self.user, "rel")
        os.symlink("../cache/appdata", rel)
        up = os.path.join(self.user, "hoch")
        os.symlink("/mnt/cache/../../config", up)
        with patch.object(a, "CACHE_ROOTS", [self.cache]):
            self.assertEqual(a.share_dir(bad), bad)
            self.assertEqual(a.share_pool_missing(bad), "")
            self.assertEqual(a._share_targets(up), [])
            # relatives Ziel funktioniert schon von selbst (zeigt im Container auf einen echten Ordner)
            self.assertEqual(a.share_dir(rel), rel)

    def test_ziel_mit_symlink_ausserhalb_abgelehnt(self):
        # Review 1.20.9: /host/mnt/<pool>/appdata selbst ein Symlink auf z. B. /config → nicht nehmen
        evil_pool = os.path.join(self.d, "evilpool")
        os.makedirs(evil_pool)
        secret = os.path.join(self.d, "config")
        os.makedirs(secret)
        os.symlink(secret, os.path.join(evil_pool, "appdata"))
        with patch.object(a, "CACHE_ROOTS", [evil_pool]):
            self.assertEqual(a.share_dir(self.link), self.link)

    def test_root_wechsel_verwirft_alten_messwert(self):
        with patch.object(a, "CACHE_ROOTS", [self.cache]), patch.object(a, "FILES_ROOT", self.user):
            s = a.AppdataSizes(ttl=3600)
            r = s.get(wait=5)
            self.assertEqual(r["root"], os.path.join(self.cache, "appdata"))
            os.remove(self.link)
            os.makedirs(os.path.join(self.link, "neu"))        # Freigabe wieder «normal»
            a._SHARE_MEMO.clear()
            r = s.get(wait=5)
            self.assertEqual(r["root"], self.link)
            self.assertEqual([c["name"] for c in r["containers"]], ["neu"])

    def test_web_hinweis_unabhaengig_von_downloads(self):
        web = _read_text(os.path.join(os.path.dirname(os.path.abspath(__file__)), "web.html"))
        self.assertIn('  if (pool)\n    fehlt.push(["appdata",', web)

    def test_normaler_ordner_unveraendert(self):
        p = os.path.join(self.d, "normal")
        os.makedirs(p)
        self.assertEqual(a.share_dir(p), p)
        self.assertEqual(a.share_pool_missing(p), "")

    def test_sab_und_dienste_suche_nutzen_share_dir(self):
        src = _read_text(os.path.join(os.path.dirname(os.path.abspath(__file__)), "nzblab_agent.py"))
        # 1.21: alle Suchstellen laufen über locate_apps(); dort geht jeder Kandidat durch share_dir (Plan «Gleich für alle», B)
        self.assertIn('target = share_dir(os.path.join(base, n))', src)
        self.assertIn('return [r for r in locate_apps(self.root, fresh=True)["roots"] if os.path.isabs(r)]', src)
        self.assertIn('"appdata_pool_missing": loc["pool"]', src)
        web = _read_text(os.path.join(os.path.dirname(os.path.abspath(__file__)), "web.html"))
        self.assertIn("T.appdata_pool_missing", web)


class Agent1210IndexExklusivTest(unittest.TestCase):
    """1.20.10 (Tester): exklusive Unraid-Datenfreigaben (Symlink /mnt/user/<share> → /mnt/<pool>/<share>) kommen in den
    Datei-Index, die Suche und die Prüfsummen. Nur die oberste Ebene, nur Ziele unter /mnt/ (share_dir); tiefere Symlinks und
    Ziele ausserhalb bleiben draussen."""
    def setUp(self):
        a._SHARE_MEMO.clear()
        self.d = tempfile.mkdtemp()
        self.user = os.path.join(self.d, "user")
        self.cache = os.path.join(self.d, "cache")
        os.makedirs(os.path.join(self.user, "Filme"))
        os.makedirs(os.path.join(self.cache, "Fotos", "2026"))
        with open(os.path.join(self.user, "Filme", "Tenzing.mkv"), "wb") as f:
            f.write(b"x" * 300)
        with open(os.path.join(self.cache, "Fotos", "2026", "Urlaub.jpg"), "wb") as f:
            f.write(b"y" * 200)
        os.symlink("/mnt/cache/Fotos", os.path.join(self.user, "Fotos"))          # exklusive Freigabe wie bei Unraid
        secret = os.path.join(self.d, "config")
        os.makedirs(secret)
        with open(os.path.join(secret, "token.txt"), "w") as f:
            f.write("geheim")
        os.symlink(secret, os.path.join(self.user, "Boese"))                       # Ziel ausserhalb /mnt → nie folgen
        os.symlink(secret, os.path.join(self.cache, "Fotos", "tief"))              # tiefer Symlink → wie bisher nie folgen
        self.cfg = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)
        shutil.rmtree(self.cfg, ignore_errors=True)

    def build(self):
        ix = a.FileIndex(os.path.join(self.cfg, "files.db"), root=self.user, exclude=set())
        ix.build()
        return ix

    def test_exklusive_freigabe_im_index(self):
        with patch.object(a, "CACHE_ROOTS", [self.cache]):
            ix = self.build()
            self.assertEqual(ix.alias, {"Fotos": os.path.join(self.cache, "Fotos")})
            r = ix.search("urlaub")
            self.assertEqual([x["path"] for x in r], ["Fotos/2026/Urlaub.jpg"])
            self.assertEqual(r[0]["size"], 200)
            self.assertTrue(ix.search("fotos")[0]["dir"])
            self.assertEqual(ix.search("tenzing")[0]["path"], "Filme/Tenzing.mkv")
            self.assertEqual(ix.search("token"), [])                               # weder «Boese» noch «tief» durchsucht

    def test_pruefsumme_auf_dem_pool(self):
        with patch.object(a, "CACHE_ROOTS", [self.cache]):
            ix = self.build()
            st = os.stat(os.path.join(self.cache, "Fotos", "2026", "Urlaub.jpg"))
            ix._hash_run([("Fotos/2026/Urlaub.jpg", 200, int(st.st_mtime))])
            h = ix.db.execute("SELECT h FROM hashes WHERE p=?", ("Fotos/2026/Urlaub.jpg",)).fetchone()[0]
            self.assertNotEqual(h, "!")
            # Pfad, der über das Ziel hinaus will, wird nicht gelesen
            with self.assertRaises(OSError):
                a.partial_hash(ix._abs("Fotos/tief/token.txt"), 6, ix._base("Fotos/tief/token.txt"))

    def test_ziel_unter_mnt_user_nicht_doppelt(self):
        # Review 1.20.10: /mnt/user/Kopie → /mnt/user/Filme wäre jede Datei doppelt (und ihr eigenes Duplikat)
        os.symlink("/mnt/user/Filme", os.path.join(self.user, "Kopie"))
        with patch.object(a, "CACHE_ROOTS", [self.cache]), patch.object(a, "_share_targets", lambda p: [os.path.join(self.user, "Filme")]):
            ix = self.build()
            self.assertNotIn("Kopie", ix.alias)
            self.assertEqual([x["path"] for x in ix.search("tenzing")], ["Filme/Tenzing.mkv"])

    def test_anderer_name_umgeht_ausschluss_nicht(self):
        # Review 1.20.10: «ad2» → /mnt/cache/appdata darf FILES_EXCLUDE (appdata) nicht umgehen
        os.makedirs(os.path.join(self.cache, "appdata", "nzblab-agent"))
        with open(os.path.join(self.cache, "appdata", "nzblab-agent", "token.txt"), "w") as f:
            f.write("geheim")
        os.symlink("/mnt/cache/appdata", os.path.join(self.user, "ad2"))
        os.symlink("/mnt/cache/appdata", os.path.join(self.user, "appdata"))
        with patch.object(a, "CACHE_ROOTS", [self.cache]):
            ix = a.FileIndex(os.path.join(self.cfg, "files.db"), root=self.user, exclude={"appdata"})
            ix.build()
            self.assertNotIn("ad2", ix.alias)
            self.assertNotIn("appdata", ix.alias)
            self.assertEqual(ix.search("token"), [])

    def test_neustart_ohne_pool_merkt_kein_fehler(self):
        # Review 1.20.10: nach Neustart ohne Index-Lauf und ohne Pool keine «!»-Prüfsumme für immer speichern
        with patch.object(a, "CACHE_ROOTS", [self.cache]):
            self.build()
        ix2 = a.FileIndex(os.path.join(self.cfg, "files.db"), root=self.user, exclude=set())
        with patch.object(a, "CACHE_ROOTS", ["/nicht/da"]):
            a._SHARE_MEMO.clear()
            ix2._hash_run([("Fotos/2026/Urlaub.jpg", 200, 0)])
        self.assertIsNone(ix2.db.execute("SELECT h FROM hashes WHERE p=?", ("Fotos/2026/Urlaub.jpg",)).fetchone())

    def test_ohne_pool_wie_bisher(self):
        with patch.object(a, "CACHE_ROOTS", ["/nicht/da"]):
            ix = self.build()
            self.assertEqual(ix.alias, {})
            self.assertEqual(ix.search("urlaub"), [])
            self.assertEqual(ix.search("tenzing")[0]["path"], "Filme/Tenzing.mkv")


class Agent1211WurzelnTest(unittest.TestCase):
    """1.20.11 (Tester): «Wenn Nutzer etwas auf ihre Art einbinden, muss es auch gehen.» Fehlende Pools exklusiver Freigaben werden
    gemeldet (Datei-Index, Dienste-Suche), leere Cache-Ordner ohne Pool heissen «not_mounted» mit den echten Pool-Namen, appdata
    pro Container nimmt dieselben Wurzeln wie die Dienste-Suche, FILES_EXCLUDE ohne Gross/Klein, /mnt/user an anderem Ort,
    journald und leere Unraid-Meldungen."""
    def setUp(self):
        a._SHARE_MEMO.clear()
        self.d = tempfile.mkdtemp()
        self.user = os.path.join(self.d, "user")
        os.makedirs(self.user)
        self.cfg = tempfile.mkdtemp()

    def tearDown(self):
        a._SHARE_MEMO.clear()
        shutil.rmtree(self.d, ignore_errors=True)
        shutil.rmtree(self.cfg, ignore_errors=True)

    def mountinfo(self, lines):
        p = os.path.join(self.d, "mountinfo")
        with open(p, "w") as f:
            f.write("\n".join(lines) + "\n")
        return p

    # 1. Datei-Index meldet fehlende Pools
    def test_index_meldet_fehlenden_pool(self):
        os.makedirs(os.path.join(self.user, "Filme"))
        os.symlink("/mnt/nvme/Fotos", os.path.join(self.user, "Fotos"))        # Pool «nvme» fehlt im Container
        os.symlink("/mnt/nvme/appdata", os.path.join(self.user, "AppData"))    # ausgeschlossen (ohne Gross/Klein) → nie melden
        os.symlink("/mnt/user0/Musik", os.path.join(self.user, "Musik"))       # nie user/user0
        os.symlink("/mnt/nvme/anders", os.path.join(self.user, "Videos"))      # anderer Name → nicht das Unraid-Muster
        os.symlink("/mnt/nvme/Mein Ordner", os.path.join(self.user, "Mein Ordner"))   # Name ausserhalb [A-Za-z0-9._-]
        with patch.object(a, "CACHE_ROOTS", ["/nicht/da"]):
            ix = a.FileIndex(os.path.join(self.cfg, "files.db"), root=self.user, exclude={"appdata"})
            self.assertEqual(ix.status()["pools_missing"], {"Fotos": "nvme"})   # nach Neustart, noch ohne Index-Lauf
            ix.build()
            self.assertEqual(ix.status()["pools_missing"], {"Fotos": "nvme"})

    def test_index_ohne_fehlenden_pool_leer(self):
        os.makedirs(os.path.join(self.user, "Filme"))
        ix = a.FileIndex(os.path.join(self.cfg, "files.db"), root=self.user, exclude=set())
        self.assertEqual(ix.status()["pools_missing"], {})

    # 2. Dienste-Suche nennt den fehlenden Pool
    def test_dienste_suche_pool_missing(self):
        os.symlink("/mnt/nvme/appdata", os.path.join(self.user, "appdata"))
        with patch.object(a, "CACHE_ROOTS", ["/nicht/da"]), patch.object(a, "FILES_ROOT", self.user), patch.object(a, "DISCOVER_ROOTS", []):
            r = a.Discover(cache_s=60).scan(with_keys=False)
            self.assertFalse(r["available"])
            self.assertEqual(r["pool_missing"], "nvme")
            self.assertEqual(a.Discover(cache_s=60).scan(with_keys=False)["pool_missing"], "nvme")
            self.assertNotIn("pool_missing", a.Discover(roots=[self.user]).scan())       # feste Wurzeln: nie

    def test_dienste_suche_normal_ohne_feld(self):
        os.makedirs(os.path.join(self.user, "appdata", "radarr"))
        with patch.object(a, "FILES_ROOT", self.user), patch.object(a, "DISCOVER_ROOTS", []):
            r = a.Discover().scan(with_keys=False)
            self.assertTrue(r["available"])
            self.assertNotIn("pool_missing", r)

    # 3. Cache-Ordner ohne Pool und echte Pool-Namen
    def test_cache_regel(self):
        leer = os.path.join(self.d, "cache")
        os.makedirs(leer)
        real = os.path.realpath(leer)
        host = ([{"mount": "/", "dev": "0:2"}, {"mount": "/mnt/nvme", "dev": "0:50"}, {"mount": "/mnt/user", "dev": "0:60"}], False)
        ohne = self.mountinfo(["1 0 0:30 / / rw - overlay overlay rw"])
        mit = self.mountinfo(["1 0 0:30 / / rw - overlay overlay rw", f"2 1 0:2 /mnt/cache {real} ro - rootfs rootfs rw"])
        self.assertTrue(a.cache_root_not_mounted(leer, ohne, host))           # kein Einhängepunkt: nur ein Ordner im Image
        self.assertTrue(a.cache_root_not_mounted(leer, mit, host))            # Docker-Ordner auf dem Wurzel-Dateisystem des Hosts
        pool = self.mountinfo([f"2 1 0:50 / {real} ro - btrfs /dev/nvme0n1p1 rw"])
        self.assertFalse(a.cache_root_not_mounted(leer, pool, host))          # echter (leerer) Pool: «nichts auf dem Cache»
        self.assertFalse(a.cache_root_not_mounted(leer, mit, (host[0], True)))   # ohne Host-Liste: im Zweifel wie bisher
        self.assertFalse(a.cache_root_not_mounted(leer, os.path.join(self.d, "fehlt"), host))   # mountinfo nicht lesbar
        open(os.path.join(leer, "x"), "w").close()
        self.assertFalse(a.cache_root_not_mounted(leer, mit, host))           # mit Inhalt nie

    def test_cache_shares_not_mounted_und_host_pools(self):
        leer = os.path.join(self.d, "cache")
        os.makedirs(leer)
        host = ([{"mount": m, "dev": d} for m, d in (("/", "0:2"), ("/mnt/nvme", "0:50"), ("/mnt/user", "0:60"), ("/mnt/user0", "0:61"),
                 ("/mnt/disk1", "8:1"), ("/mnt/disks", "0:70"), ("/mnt/disks/usb", "8:33"), ("/mnt/fast_pool", "0:51"),
                 ("/mnt/bös", "0:52"), ("/mnt/rootshare", "0:60"), ("/mnt/.hidden", "0:53"))], False)
        mi = self.mountinfo([f"2 1 0:2 /mnt/cache {os.path.realpath(leer)} ro - rootfs rootfs rw"])
        orig = a.own_mounts
        with patch.object(a, "host_mounts", lambda proc_dir=None: host), \
                patch.object(a, "own_mounts", lambda mountinfo=None: orig(mi)):
            r = a.CacheShares(roots=[leer], ttl=0).get_async(wait=5)
            self.assertFalse(r["available"])
            self.assertEqual(r["state"], "not_mounted")
            self.assertEqual(r["not_mounted"], [leer])
            self.assertEqual(r["host_pools"], ["fast_pool", "nvme"])
            self.assertNotIn("host_pools", a.CacheShares(roots=[], ttl=0).compute())     # ohne CACHE_ROOTS kein Feld
        with patch.object(a, "host_mounts", lambda proc_dir=None: ([], True)):
            r = a.CacheShares(roots=[os.path.join(self.d, "nicht-da")], ttl=0).compute()
            self.assertNotIn("host_pools", r)
            self.assertNotIn("state", r)
            self.assertEqual(r["not_mounted"], [])

    # 4. appdata pro Container mit denselben Wurzeln wie die Dienste-Suche
    def test_appdata_sizes_nimmt_apps(self):
        os.makedirs(os.path.join(self.user, "apps", "plex"))
        with open(os.path.join(self.user, "apps", "plex", "x.db"), "wb") as f:
            f.write(b"x" * 4000)
        with patch.object(a, "FILES_ROOT", self.user), patch.object(a, "DISCOVER_ROOTS", []):
            r = a.AppdataSizes(ttl=3600).get(wait=5)
            self.assertTrue(r["available"])
            self.assertEqual(r["root"], os.path.join(self.user, "apps"))
            self.assertEqual([c["name"] for c in r["containers"]], ["plex"])
            self.assertEqual(a.Discover().roots(), [os.path.join(self.user, "apps")])

    def test_appdata_sizes_nimmt_discover_roots(self):
        eigen = os.path.join(self.d, "eigen")
        os.makedirs(os.path.join(eigen, "sonarr"))
        with patch.object(a, "FILES_ROOT", self.user), patch.object(a, "DISCOVER_ROOTS", [eigen]):
            r = a.AppdataSizes(ttl=3600).get(wait=5)
            self.assertEqual(r["root"], eigen)
            self.assertEqual([c["name"] for c in r["containers"]], ["sonarr"])
            # Unraid-Standard appdata geht vor, auch mit DISCOVER_ROOTS
            os.makedirs(os.path.join(self.user, "appdata", "anderes"))
            a._SHARE_MEMO.clear()       # 1.21: locate_apps merkt das Ergebnis 45 s (sonst wäre der neue Ordner erst danach sichtbar)
            r = a.AppdataSizes(ttl=3600).get(wait=5)
            self.assertEqual(r["root"], os.path.join(self.user, "appdata"))

    def test_appdata_sizes_pool_missing_mit_discover_roots(self):
        os.symlink("/mnt/nvme/appdata", os.path.join(self.user, "appdata"))
        with patch.object(a, "CACHE_ROOTS", ["/nicht/da"]), patch.object(a, "FILES_ROOT", self.user), \
                patch.object(a, "DISCOVER_ROOTS", [os.path.join(self.d, "gibt-es-nicht")]):
            r = a.AppdataSizes().get()
            self.assertFalse(r["available"])
            self.assertEqual(r["pool_missing"], "nvme")

    # 5. FILES_EXCLUDE ohne Gross/Klein
    def test_ausschluss_ohne_gross_klein(self):
        for n in ("appdata", "Appdata", "AppData", "APPDATA"):
            self.assertTrue(a.top_excluded(n, {"appdata"}), n)
        self.assertTrue(a.top_excluded("appdata", {"AppData"}))
        self.assertTrue(a.top_excluded("@AppStore", {"@*"}))
        self.assertTrue(a.top_excluded("ISOs", {"is*"}))
        self.assertFalse(a.top_excluded("Filme", {"appdata", "@*"}))

    # 6. FILES_ROOT-Ausweg über fuse.shfs
    def test_files_root_ausweg(self):
        data = os.path.join(self.d, "data")
        os.makedirs(data)
        mi = self.mountinfo(["1 0 0:30 / / rw - overlay overlay rw",
                             f"5 1 0:60 /Filme {self.user} ro - fuse.shfs shfs ro",         # nur eine Freigabe: nicht nehmen
                             f"6 1 0:60 / {data} ro - fuse.shfs shfs ro"])
        root, note = a.files_root_fallback("", "/nicht/da", mi, "")
        self.assertEqual(root, data)
        self.assertIn(data, note)
        self.assertEqual(a.files_root_fallback("/nicht/da", "/nicht/da", mi, ""), ("/nicht/da", ""))   # ausdrücklich gesetzt
        self.assertEqual(a.files_root_fallback("", self.user, mi, ""), (self.user, ""))                # Standard da
        self.assertEqual(a.files_root_fallback("", "/nicht/da", self.mountinfo(["1 0 0:30 / / rw - overlay overlay rw"]), ""),
                         ("/nicht/da", ""))
        sp = self.mountinfo([r"6 1 0:60 / " + data.replace("data", "da\\040ta") + " ro - fuse.shfs shfs ro"])
        os.makedirs(os.path.join(self.d, "da ta"))
        self.assertEqual(a.shfs_root(sp, ""), os.path.join(self.d, "da ta"))

    def test_files_root_nie_user0(self):
        # Review 1.20.11: /mnt/user0 ist auch fuse.shfs mit Wurzel «/» → mit Host-Liste nur die Gerätenummer von /mnt/user
        u, u0 = os.path.join(self.d, "a-user"), os.path.join(self.d, "b")
        os.makedirs(u)
        os.makedirs(u0)
        mi = os.path.join(self.d, "self-mi")
        with open(mi, "w") as f:
            f.write(f"5 1 0:61 / {u0} ro - fuse.shfs shfs ro\n6 1 0:60 / {u} ro - fuse.shfs shfs ro\n")
        host = os.path.join(self.d, "host-mi")
        with open(host, "w") as f:
            f.write("20 1 0:60 / /mnt/user rw - fuse.shfs shfs rw\n21 1 0:61 / /mnt/user0 rw - fuse.shfs shfs rw\n")
        self.assertEqual(a.shfs_root(mi, host), u)                 # obwohl /…/b der kürzere Pfad ist
        self.assertEqual(a.shfs_root(mi, ""), "")                  # ohne Host-Liste und zwei Kandidaten: nicht raten

    # 7./8. journald und leere Unraid-Meldungen
    def test_journald_und_leere_meldungen(self):
        log, notify = os.path.join(self.d, "log"), os.path.join(self.d, "notify")
        os.makedirs(os.path.join(log, "journal"))
        os.makedirs(notify)
        t = a.Today(a.Store(":memory:"), files_root=self.user, notify_dir=notify, log_dir=log, docker_dir=os.path.join(self.d, "dk"))
        with patch.object(a, "LOGS_ON", True):
            st = t.source_states()
            self.assertEqual(st["syslog"], "no_file")                  # source_reasons wie bis 1.20.10 (ältere Apps)
            self.assertIs(st["unraid"], True)
            self.assertEqual(t.source_hints(st), {"syslog": "journald", "unraid": "empty"})
            self.assertEqual(t.collect(24)["source_hints"], {"syslog": "journald", "unraid": "empty"})
            os.rmdir(os.path.join(log, "journal"))
            os.makedirs(os.path.join(notify, "archive"))
            self.assertEqual(t.source_hints(), {})
            shutil.rmtree(notify)
            self.assertEqual(t.source_hints(), {})                     # Ordner fehlt: source_reasons sagt schon «no_path»

    def test_backup_suche_ausschluss_ohne_appdata(self):
        src = _read_text(os.path.join(os.path.dirname(os.path.abspath(__file__)), "nzblab_agent.py"))
        self.assertIn('{x for x in FILES_EXCLUDE if x.lower() != "appdata"}', src)
        self.assertNotIn('FILES_EXCLUDE - {"appdata"}', src)


class Agent12013ZfsTest(unittest.TestCase):
    """1.20.13 (Tester 12.12., ZFS-Dataset je Freigabe): share_location sagt, wo appdata liegt bzw. warum nicht; ein Dataset
    /mnt/<pool>/appdata auf dem Host nennt den Pool auch ohne Verweis in /mnt/user; dataset_sizes misst nur echte Dataset-Mounts."""
    HOST = ([{"mount": m, "fstype": t, "dev": "0:1"} for m, t in (("/", "rootfs"), ("/mnt/user", "fuse.shfs"), ("/mnt/tank", "zfs"),
             ("/mnt/tank/appdata", "zfs"), ("/mnt/tank/medien", "zfs"), ("/mnt/disk1/medien", "xfs"), ("/mnt/user/x", "zfs"),
             ("/mnt/tank/bös", "zfs"), ("/mnt/fast/data", "btrfs"))], False)

    def setUp(self):
        a._SHARE_MEMO.clear()
        a._DATASET_MEMO.clear()
        self.d = tempfile.mkdtemp()
        self.user = os.path.join(self.d, "user")
        os.makedirs(self.user)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)
        a._SHARE_MEMO.clear()
        a._DATASET_MEMO.clear()

    def test_host_share_mounts_nur_pools_und_sichere_namen(self):
        m = a._host_share_mounts(self.HOST)
        self.assertEqual(m, {"appdata": ("tank", "zfs"), "medien": ("tank", "zfs"), "data": ("fast", "btrfs")})
        self.assertEqual(a._host_share_mounts(([], True)), {})      # nur eigene Liste: nichts behaupten

    def test_share_location_zustaende(self):
        with patch.object(a, "CACHE_ROOTS", [os.path.join(self.d, "keincache")]):
            # gar nicht da, Host kennt das Dataset → Pool nennen
            self.assertEqual(a.share_location("appdata", self.user, mounts=self.HOST), {"state": "pool_missing", "path": "", "pool": "tank"})
            # gar nicht da, kein Dataset → missing
            self.assertEqual(a.share_location("appdata", self.user, mounts=([], False))["state"], "missing")
            # Ordner da → ok
            os.makedirs(os.path.join(self.user, "appdata"))
            loc = a.share_location("appdata", self.user, mounts=self.HOST)
            self.assertEqual((loc["state"], loc["path"]), ("ok", os.path.join(self.user, "appdata")))
            # Datei statt Ordner → not_dir
            open(os.path.join(self.user, "docker"), "w").close()
            self.assertEqual(a.share_location("docker", self.user, mounts=([], False))["state"], "not_dir")
            # Verweis ausserhalb /mnt → link_outside; Verweis auf fehlenden Pool → pool_missing (wie 1.20.9)
            os.symlink("/etc/nirgends", os.path.join(self.user, "apps"))
            self.assertEqual(a.share_location("apps", self.user, mounts=([], False))["state"], "link_outside")
            os.symlink("/mnt/nvme/media", os.path.join(self.user, "media"))
            self.assertEqual(a.share_location("media", self.user, mounts=([], False)), {"state": "pool_missing", "path": "", "pool": "nvme"})

    def test_appdata_sizes_und_discover_nennen_dataset_pool(self):
        with patch.object(a, "FILES_ROOT", self.user), patch.object(a, "DISCOVER_ROOTS", []), \
                patch.object(a, "CACHE_ROOTS", [os.path.join(self.d, "keincache")]), \
                patch.object(a, "host_mounts", lambda proc_dir=None: self.HOST):
            r = a.AppdataSizes(ttl=0).get()
            self.assertFalse(r["available"])
            self.assertEqual(r.get("pool_missing"), "tank")
            res = a.Discover(clock=time.monotonic)._pool({"available": False, "services": []}, [])
            self.assertEqual(res.get("pool_missing"), "tank")
        a._SHARE_MEMO.clear()
        with patch.object(a, "FILES_ROOT", self.user), patch.object(a, "DISCOVER_ROOTS", []), \
                patch.object(a, "CACHE_ROOTS", [os.path.join(self.d, "keincache")]), \
                patch.object(a, "host_mounts", lambda proc_dir=None: ([], False)):
            r = a.AppdataSizes(ttl=0).get()
            self.assertNotIn("pool_missing", r)
            self.assertEqual(r.get("appdata_state"), "missing")

    def test_today_liefert_appdata_state(self):
        src = _read_text(os.path.join(os.path.dirname(os.path.abspath(__file__)), "nzblab_agent.py"))
        # 1.21: ein Aufruf von _appdata_loc() (locate_apps) für beide Felder
        self.assertIn('loc = self._appdata_loc()', src)
        self.assertIn('"appdata_state": loc["state"]', src)
        self.assertIn('**({"dataset_sizes": dataset_sizes_cached()} if dataset_sizes_on() else {})', src)

    def test_dataset_sizes_schalter_aus_und_hintergrund(self):
        """Review 2.121.3: aus, solange die App es nicht nutzt (DATASET_SIZES=1 schaltet ein); an: nie die Anfrage blockieren."""
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DATASET_SIZES", None)
            self.assertFalse(a.dataset_sizes_on())
            os.environ["DATASET_SIZES"] = "1"
            self.assertTrue(a.dataset_sizes_on())
            os.environ.pop("DATASET_SIZES", None)
        gate = threading.Event()
        def slow(*_a, **_k):
            gate.wait(5)
            return {"medien": 7}
        with patch.object(a, "dataset_sizes", slow):
            t0 = time.monotonic()
            self.assertEqual(a.dataset_sizes_cached(), {})            # erster Aufruf: sofort, noch leer
            self.assertLess(time.monotonic() - t0, 1.0)
            gate.set()
            self.assertEqual(a.dataset_sizes_cached(wait=5), {"medien": 7})
        a._DATASET_MEMO.clear()

    def test_dataset_sizes_gesamtfrist(self):
        base = os.path.join(self.d, "host-mnt")
        os.makedirs(os.path.join(base, "tank", "appdata"))
        with patch.object(a.os.path, "ismount", lambda p: True), \
                patch.object(a, "_statvfs", lambda p, t=None: {"used": 1}):
            self.assertEqual(a.dataset_sizes(self.HOST, base=base, budget=-1), {})   # Frist schon vorbei: nichts messen

    def test_dataset_sizes_nur_echte_mounts(self):
        base = os.path.join(self.d, "host-mnt")
        os.makedirs(os.path.join(base, "tank", "appdata"))     # nur ein Ordner, kein eigener Einhängepunkt
        # ohne Einhängepunkt: nie den Wert des ganzen Pools liefern
        self.assertEqual(a.dataset_sizes(self.HOST, base=base), {})
        # Einhängepunkt (simuliert): statvfs-Wert übernehmen, nur zfs
        with patch.object(a.os.path, "ismount", lambda p: True), \
                patch.object(a, "_statvfs", lambda p, t=None: {"used": 4096, "size": 1, "free": 1, "dev": "0:1"}):
            self.assertEqual(a.dataset_sizes(self.HOST, base=base), {"appdata": 4096})
        with patch.object(a.os.path, "ismount", lambda p: True), patch.object(a, "_statvfs", lambda p, t=None: {"timeout": True}):
            self.assertEqual(a.dataset_sizes(self.HOST, base=base), {})


if __name__ == "__main__":
    unittest.main()


class Agent1208Test(unittest.TestCase):
    """1.20.8 (Tester): Plattenpreise auf der Browser-Seite ausgeblendet wie in der App (Code bleibt, Schalter aus)."""
    def test_preiskarte_aus(self):
        web = _read_text(os.path.join(os.path.dirname(os.path.abspath(__file__)), "web.html"))
        self.assertIn("const PRICES_SHOWN = false;", web)
        self.assertIn('if (!PRICES_SHOWN || !p || !p.available', web)
        self.assertIn("if (!PRICES_SHOWN) return;", web)


class Agent1212Test(unittest.TestCase):
    """1.20.12: Film-/Serienordner robuster erkennen (Namen, Ebene 3, MEDIA_*_DIRS, «roots») und SABnzbd mit eigenem admin_dir."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.root = os.path.join(self.d, "root")

    def put(self, rel, data=b"x"):
        write(os.path.join(self.root, rel), data.decode() if isinstance(data, bytes) else data)

    def inv(self, env=None):
        ix = a.FileIndex(os.path.join(self.d, "i.db"), root=self.root, exclude=set())
        ix.build()
        with patch.dict(os.environ, env or {}, clear=False):
            for k in ("MEDIA_MOVIE_DIRS", "MEDIA_SERIES_DIRS"):
                if k not in (env or {}):
                    os.environ.pop(k, None)
            return ix._inventory_compute()[1]

    def test_namen(self):
        for n in ("Filme", "movies", "Movie", "Movies 4K", "movies-4k", "4K Movies", "4K_Filme", "Spielfilme", "Kinderfilme",
                  "Kids Movies", "Anime Movies", "UHD.Movies"):
            self.assertEqual(a.media_kind(n), "movie", n)
        for n in ("TV", "TV Shows", "tv-shows", "TVShows", "tv_series", "Serien", "Serie", "Shows", "Anime", "Serien 4K", "Kids TV"):
            self.assertEqual(a.media_kind(n), "series", n)
        for n in ("Filmmusik", "Musik", "Dokus", "Dokumentationen", "Films of 1990", "Moviestar", "Showcase", "tvheadend", "Animation", ""):
            self.assertIsNone(a.media_kind(n), n)

    def test_trash_ebene_3_und_roots(self):
        self.put("data/media/movies/Film A (2010)/Film A (2010).mkv")
        self.put("data/media/tv/Serie B (2020)/Season 1/Serie B - S01E01.mkv")
        self.put("data/media/tv/Shows/Irgendwas/x - S01E01.mkv")            # in «tv»: nicht als eigene Wurzel
        self.put("data/media/movies/4K Movies/Film C (2011)/c.mkv")         # in «movies»: nicht doppelt
        self.put("a/b/c/Movies/Zu tief (2000)/z.mkv")                        # Ebene 4: nicht automatisch
        inv = self.inv()
        self.assertEqual(inv["roots"], [{"path": "data/media/movies", "kind": "movie", "auto": True},
                                        {"path": "data/media/tv", "kind": "series", "auto": True}])
        self.assertEqual(sorted(m["folder"] for m in inv["movies"]), ["data/media/movies/4K Movies", "data/media/movies/Film A (2010)"])
        self.assertEqual(sorted(s["title"] for s in inv["series"]), ["Serie B", "Shows"])

    def test_alte_ebene_bleibt(self):
        self.put("Media/Filme/X (1999)/x.mkv")
        self.put("TV Shows/Y (2001)/y - S01E01.mkv")
        inv = self.inv()
        self.assertEqual([(r["path"], r["kind"]) for r in inv["roots"]], [("Media/Filme", "movie"), ("TV Shows", "series")])
        self.assertEqual(len(inv["movies"]), 1)
        self.assertEqual(len(inv["series"]), 1)

    def test_eigene_ordner(self):
        self.put("Medien/Kino/Film A (2010)/a.mkv")
        self.put("Medien/Kino/Dokus/Doku Serie/Doku Serie - S01E01.mkv")
        self.put("Filme/Auto (2000)/auto.mkv")
        self.put("Serien/Auto Serie/auto - S01E01.mkv")
        inv = self.inv({"MEDIA_MOVIE_DIRS": " /Medien/Kino/ , ../etc, Fehlt/Weg", "MEDIA_SERIES_DIRS": "Medien/Kino/Dokus"})
        roots = {r["path"]: r for r in inv["roots"]}
        self.assertEqual(set(roots), {"Medien/Kino", "Fehlt/Weg", "Medien/Kino/Dokus"})   # automatische Filme/Serien aus
        self.assertEqual(roots["Medien/Kino"], {"path": "Medien/Kino", "kind": "movie", "auto": False, "exists": True})
        self.assertFalse(roots["Fehlt/Weg"]["exists"])
        self.assertEqual(roots["Medien/Kino/Dokus"]["kind"], "series")
        self.assertEqual([m["title"] for m in inv["movies"]], ["Film A"])           # Dokus nicht als Film gezählt
        self.assertEqual([s["title"] for s in inv["series"]], ["Doku Serie"])
        # nur Filme gesetzt: Serien weiter automatisch; absoluter Pfad unter der Index-Wurzel wird relativ
        inv = self.inv({"MEDIA_MOVIE_DIRS": os.path.join(self.root, "Medien/Kino")})
        self.assertEqual([(r["path"], r["auto"]) for r in inv["roots"]], [("Serien", True), ("Medien/Kino", False)])
        self.assertNotIn(self.d, json.dumps(inv))                                   # keine absoluten Pfade an die App
        # eigene Filme «Medien», darin automatisch erkannte Serien: Serien bleiben Serien, nicht als Film gezählt
        self.put("Medien/Serien/S (2001)/s - S01E01.mkv")
        inv = self.inv({"MEDIA_MOVIE_DIRS": "Medien"})
        self.assertIn({"path": "Medien/Serien", "kind": "series", "auto": True}, inv["roots"])
        self.assertNotIn("Serien", [m["title"] for m in inv["movies"]])
        self.assertIn("S", [s["title"] for s in inv["series"]])

    def test_nichts_gefunden(self):
        self.put("Musik/Filmmusik/a.mkv")
        inv = self.inv()
        self.assertEqual((inv["roots"], inv["movies"], inv["series"]), ([], [], []))

    def test_ini_parser(self):
        txt = "__version__ = 19\n[misc]\napi_key = GEHEIM\nadmin_dir = \"/config/admin2\"\n[servers]\n[[x]]\nadmin_dir = falsch\n"
        self.assertEqual(a.sab_admin_dir(txt), "/config/admin2")
        self.assertEqual(a.sab_admin_dir("[servers]\nadmin_dir = x\n"), "")
        self.assertEqual(a.sab_admin_dir(""), "")

    def _today(self):
        return a.Today(a.Store(":memory:"), files_root=self.root, docker_dir=os.path.join(self.d, "dk"))

    def test_sab_admin_dir_absolut_relativ(self):
        sab = os.path.join(self.root, "appdata", "sabnzbd")
        write(f"{sab}/admin/history1.db", "alt")                                    # alter Standard-Ordner
        write(f"{sab}/sabnzbd.ini", "[misc]\napi_key = GEHEIM\nadmin_dir = /config/verlauf\n")
        write(f"{sab}/verlauf/history1.db", "neu")
        self.assertEqual(self._today().sab_db(), f"{sab}/verlauf/history1.db")
        write(f"{sab}/sabnzbd.ini", "[misc]\nadmin_dir = sub/admin\n")
        write(f"{sab}/sub/admin/history1.db", "x")
        self.assertEqual(self._today().sab_db(), f"{sab}/sub/admin/history1.db")
        # binhex: INI in Unterordner config/, Container-Pfad /config/data/admin → hintere Teile
        shutil.rmtree(sab)
        b = os.path.join(self.root, "appdata", "binhex-sabnzbdvpn")
        write(f"{b}/config/sabnzbd.ini", "[misc]\nadmin_dir = /config/data/admin\n")
        write(f"{b}/config/data/admin/history1.db", "x")
        self.assertEqual(self._today().sab_db(), f"{b}/config/data/admin/history1.db")

    def test_sab_admin_dir_bleibt_im_sab_ordner(self):
        sab = os.path.join(self.root, "appdata", "sabnzbd")
        write(os.path.join(self.root, "appdata", "anderes", "history1.db"), "fremd")
        write(f"{sab}/sabnzbd.ini", "[misc]\nadmin_dir = ../anderes\n")
        t = self._today()
        self.assertIsNone(t.sab_db())
        self.assertEqual(t.downloads_state(), "no_history")                        # Grund bleibt
        os.symlink(os.path.join(self.root, "appdata", "anderes"), f"{sab}/link")
        write(f"{sab}/sabnzbd.ini", "[misc]\nadmin_dir = link\n")
        self.assertIsNone(self._today().sab_db())                                   # Symlink hinaus zählt nicht
        # Review: admin_dir eigener Wert, aber ins Leere → kein Ersatz aus altem admin/, Grund «no_history»
        write(f"{sab}/sabnzbd.ini", "[misc]\nadmin_dir = /config/nirgends\n")
        write(f"{sab}/admin/history1.db", "x")
        t = self._today()
        self.assertIsNone(t.sab_db())
        self.assertEqual(t.downloads_state(), "no_history")
        # Standardwert («admin» bzw. /config/admin) oder leer: übliche Suche wie bisher
        for v in ("admin", "/config/admin", ""):
            write(f"{sab}/sabnzbd.ini", f"[misc]\nadmin_dir = {v}\n")
            self.assertEqual(self._today().sab_db(), f"{sab}/admin/history1.db", v)

    def test_sab_ini_gross_wird_begrenzt(self):
        sab = os.path.join(self.root, "appdata", "sabnzbd")
        write(f"{sab}/sabnzbd.ini", "[misc]\n" + "# x\n" * 70000 + "admin_dir = weit\n")   # > 256 KB: Wert dahinter nicht gelesen
        write(f"{sab}/weit/history1.db", "x")
        self.assertIsNone(self._today().sab_db())

    def test_trash_download_ordner_kein_bestand(self):
        """Review 1.20.12 (Wächter): Download-Ordner auf Ebene 3 sind kein Bestand, nur data/media/*."""
        self.put("data/media/movies/Film A (2010)/Film A (2010).mkv")
        self.put("data/media/tv/Serie B (2020)/Season 1/Serie B - S01E01.mkv")
        self.put("data/torrents/movies/Film.A.2010.1080p/Film.A.2010.1080p.mkv")
        self.put("data/usenet/tv/Serie.B.S01E01.1080p/Serie.B.S01E01.1080p.mkv")
        self.put("Downloads/complete/movies/Film.A.2010/a.mkv")
        inv = self.inv()
        self.assertEqual([r["path"] for r in inv["roots"]], ["data/media/movies", "data/media/tv"])
        self.assertEqual([m["title"] for m in inv["movies"]], ["Film A"])
        self.assertEqual([x["title"] for x in inv["series"]], ["Serie B"])

    def test_ebene_3_nur_unter_media_oder_ohne_flachen_treffer(self):
        self.put("Filme/A (2000)/a.mkv")
        self.put("x/y/Movies/B (2001)/b.mkv")                    # Ebene 3, Eltern nicht «media», Filme schon auf Ebene 1
        self.put("x/y/Serien/C (2002)/c - S01E01.mkv")            # Ebene 3, aber keine Serien auf Ebene 1–2: zählt
        self.assertEqual([r["path"] for r in self.inv()["roots"]], ["Filme", "x/y/Serien"])

    def test_gross_klein_nicht_doppelt(self):
        self.put("Filme/A (2000)/a.mkv")
        self.put("filme/B (2001)/b.mkv")
        inv = self.inv()
        self.assertEqual([r["path"] for r in inv["roots"]], ["Filme", "filme"])
        self.assertEqual(sorted(m["folder"] for m in inv["movies"]), ["Filme/A (2000)", "filme/B (2001)"])

    def test_sab_verlauf_pfad_mit_sonderzeichen(self):
        sab = os.path.join(self.root, "appdata", "sabnzbd ?#%41")
        os.makedirs(f"{sab}/admin")
        db = a.sqlite3.connect(f"{sab}/admin/history1.db")
        db.execute("CREATE TABLE history (completed INTEGER, name TEXT, category TEXT, status TEXT, bytes INTEGER, fail_message TEXT)")
        db.execute("INSERT INTO history VALUES (?, 'Test.Datei', 'tv', 'Completed', 1000, '')", (int(time.time()),))
        db.commit()
        db.close()
        t = self._today()
        self.assertEqual(t.sab_db(), f"{sab}/admin/history1.db")
        self.assertEqual([x["title"] for x in t.downloads(0)], ["Heruntergeladen: Test.Datei"])


class Agent1211AbbruchTest(unittest.TestCase):
    """1.21.1 (A1, Echttest): bricht der Client ab (Seitenwechsel in der App, TLS ohne Anfrage zu), schreibt der Agent keinen
    Traceback ins Log; echte Fehler weiterhin schon."""

    def setUp(self):
        self.cfg = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.cfg, True)
        self.patches = [patch.object(a, "CONFIG", self.cfg),
                        patch.object(a, "TLS_STATE", {"enabled": False, "fingerprint": "", "source": "", "error": ""})]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])
        self.servers = []
        self.addCleanup(lambda: [(s.shutdown(), s.server_close()) for s in self.servers])

    def start(self, tls=False):
        ctx = a.setup_tls() if tls else None
        if tls and ctx is None:
            self.skipTest("TLS nicht verfügbar")
        srv = a.make_server("127.0.0.1", 0, a.make_handler(a.Store(":memory:"), lambda: {}, "geheim"), tls=ctx, http=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.servers.append(srv)
        return srv

    @staticmethod
    def rst(sock):
        """Verbindung hart beenden (RST statt FIN), wie eine abgebrochene Anfrage."""
        import struct
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        sock.close()

    def run_quiet(self, fn):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            fn()
            time.sleep(0.3)        # Server-Fäden fertig laufen lassen
        return out.getvalue() + err.getvalue()

    def test_client_gone_erkennt_auch_verkettete_ausnahmen(self):
        import ssl
        for e in (BrokenPipeError(), ConnectionResetError(), ConnectionAbortedError(), ssl.SSLEOFError()):
            self.assertTrue(a.client_gone(e), type(e).__name__)
        outer = RuntimeError("x")
        outer.__context__ = BrokenPipeError()
        self.assertTrue(a.client_gone(outer))
        for e in (ValueError(), OSError(5, "io"), TimeoutError(), None):
            self.assertFalse(a.client_gone(e), repr(e))

    def test_ausgehender_reset_wird_weiter_geloggt(self):
        """Review 1.21.1, Befund 2: ein Reset einer AUSGEHENDEN Verbindung (SABnzbd, Plex, ntfy …) ist ein echter Fehler: Logzeile."""
        def lauf():
            try:
                try:
                    raise ConnectionResetError(104, "Connection reset by peer")
                except ConnectionResetError:
                    raise ValueError("Antwort von SABnzbd unlesbar")
            except ValueError as e:
                self.assertEqual(a.log_internal_error("/api/x", e), {"error": a.INTERNAL_ERROR})
            self.assertEqual(a.log_internal_error("/api/y", BrokenPipeError(32, "Broken pipe")), {"error": a.INTERNAL_ERROR})
        log = self.run_quiet(lauf)
        self.assertIn("Fehler in /api/x: ValueError", log)
        self.assertIn("Fehler in /api/y: BrokenPipeError", log)

    def test_reply_auf_totem_socket_still(self):
        """reply() schreibt in einen geschlossenen Socket: keine Ausnahme nach aussen (sonst reply(500) und doppelter Traceback)."""
        H = a.make_handler(a.Store(":memory:"), lambda: {}, "geheim")

        class Tot:
            def write(self, _b):
                raise BrokenPipeError(32, "Broken pipe")

            def flush(self):
                pass
        h = H.__new__(H)
        h.wfile, h.request_version, h.requestline, h.command = Tot(), "HTTP/1.1", "GET /api/info HTTP/1.1", "GET"
        h.client_address, h.close_connection = ("127.0.0.1", 1), False
        self.assertIsNone(h.reply(200, {"x": 1}))
        self.assertTrue(h.close_connection)

    def test_handle_error_still_nur_bei_client_weg(self):
        srv = self.start()

        def weg():
            try:
                raise ConnectionResetError(104, "Connection reset by peer")
            except ConnectionResetError:
                srv.handle_error(None, ("127.0.0.1", 1))
        self.assertEqual(self.run_quiet(weg), "")

        def echt():
            try:
                raise ValueError("echter Fehler")
            except ValueError:
                srv.handle_error(None, ("127.0.0.1", 1))
        self.assertIn("ValueError", self.run_quiet(echt))       # echte Fehler bleiben sichtbar

    def test_abgebrochene_anfrage_ohne_traceback(self):
        srv = self.start()

        def lauf():
            for i in range(15):
                s = socket.create_connection(("127.0.0.1", srv.server_port), timeout=5)
                s.sendall(b"GET /api/info HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer geheim\r\n" + (b"\r\n" if i % 2 else b""))
                self.rst(s)
        log = self.run_quiet(lauf)
        self.assertNotIn("Traceback", log)
        self.assertNotIn("Exception occurred", log)
        self.assertEqual(Server115(a.Store(":memory:")).get("/api/info")[0], 200)     # Agent antwortet weiter

    def test_tls_ohne_anfrage_ohne_traceback(self):
        import ssl
        if not shutil.which("openssl"):
            self.skipTest("openssl fehlt")
        srv = self.start(tls=True)
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE

        def lauf():
            for i in range(6):
                raw = socket.create_connection(("127.0.0.1", srv.server_port), timeout=5)
                s = ctx.wrap_socket(raw)          # Handshake fertig, dann ohne Anfrage weg
                if i % 2:
                    s.sendall(b"GET /api/info HTTP/1.1\r\n")
                self.rst(s)
        log = self.run_quiet(lauf)
        self.assertNotIn("Traceback", log)
        self.assertNotIn("Exception occurred", log)


class Precheck122Test(unittest.TestCase):
    """1.22 «Agent rechnet vor»: NZBLAB_PRECHECK, Klasse Precheck, GET /api/snapshot, info_reply = /api/info."""

    def test_variable_takt_grenzen_und_aus(self):
        self.assertEqual(a.parse_precheck(""), (60, ""))
        self.assertEqual(a.parse_precheck(None), (60, ""))
        self.assertEqual(a.parse_precheck("0"), (0, ""))
        self.assertEqual(a.parse_precheck(" 15 "), (15, ""))
        self.assertEqual(a.parse_precheck("3600"), (3600, ""))
        for bad in ("14", "3601", "-5", "abc", "1.5", "99999999999999999999"):
            v, note = a.parse_precheck(bad)
            self.assertEqual(v, 60, bad)
            self.assertIn("NZBLAB_PRECHECK", note, bad)

    def test_feature_und_info_precheck_s(self):
        with patch.object(a, "PRECHECK_S", 60):
            self.assertIn("snapshot", a.agent_features())
            self.assertEqual(a.info_reply(a.Store(":memory:"))["precheck_s"], 60)
        with patch.object(a, "PRECHECK_S", 0):
            self.assertNotIn("snapshot", a.agent_features())
            self.assertEqual(a.info_reply(a.Store(":memory:"))["precheck_s"], 0)

    def test_leerlauf_nach_30_minuten_und_zurueck(self):
        t = [1000.0]
        p = a.Precheck([], interval=60, clock=lambda: t[0])
        self.assertEqual(p.next_wait(), 60)
        t[0] += 1799
        self.assertEqual(p.next_wait(), 60)
        t[0] += 1
        self.assertEqual(p.next_wait(), 300)            # 30 Min. ohne Abruf: Leerlauf
        r = p.reply()
        self.assertTrue(r["idle"])
        self.assertTrue(p.kick.is_set())                # Abruf im Leerlauf: gleich eine Runde
        self.assertEqual(p.next_wait(), 60)             # und wieder der normale Takt
        self.assertFalse(p.reply()["idle"])
        slow = a.Precheck([], interval=3600, clock=lambda: t[0])
        t[0] += 4000
        self.assertEqual(slow.next_wait(), 3600)        # ein längerer eigener Takt bleibt im Leerlauf

    def test_aus_liefert_leeren_stand(self):
        calls = []
        p = a.Precheck([("/api/now", lambda: calls.append(1) or {})], interval=0)
        self.assertFalse(p.enabled)
        self.assertIsNone(p.run_once())
        stop = threading.Event()
        p.loop(stop, first_wait=0)                      # kehrt sofort zurück, kein Faden läuft
        self.assertEqual(calls, [])
        self.assertEqual(p.reply(), {"enabled": False, "interval_s": 0, "parts": {}})
        srv = Server115(precheck=p)
        try:
            self.assertEqual(srv.get("/api/snapshot")[1], {"enabled": False, "interval_s": 0, "parts": {}})
        finally:
            srv.close()

    def test_fehler_einer_teilpruefung_bricht_runde_nicht_ab(self):
        def kaputt():
            raise OSError("/host/fs/geheim/pfad token=abc123")
        p = a.Precheck([("/api/raid", kaputt), ("/api/now", lambda: {"cpu": 3})], interval=60)
        with contextlib.redirect_stdout(io.StringIO()):
            snap = p.run_once()
        self.assertEqual(snap["parts"]["/api/raid"]["ok"], False)
        self.assertNotIn("geheim", snap["parts"]["/api/raid"]["error"])
        self.assertNotIn("abc123", snap["parts"]["/api/raid"]["error"])
        self.assertNotIn("data", snap["parts"]["/api/raid"])
        self.assertEqual(snap["parts"]["/api/now"], {"ok": True, "ms": snap["parts"]["/api/now"]["ms"], "data": {"cpu": 3}})
        self.assertIsInstance(snap["parts"]["/api/now"]["ms"], int)

    def test_speicher_begrenzt_je_teil(self):
        p = a.Precheck([("/api/now", lambda: {"x": "a" * 5000})], interval=60)
        with patch.object(a, "PRECHECK_PART_MAX", 1000):
            snap = p.run_once()
        self.assertEqual(snap["parts"]["/api/now"]["error"], "zu gross")

    def test_snapshot_nur_mit_token(self):
        srv = Server115()
        try:
            self.assertEqual(srv.get("/api/snapshot", tok=None)[0], 401)
            self.assertEqual(srv.get("/api/snapshot", tok="falsch")[0], 401)
            code, body, hdr = srv.get("/api/snapshot")
            self.assertEqual(code, 200)
            self.assertEqual(hdr.get("Cache-Control"), "no-store")
            if a.PRECHECK_S:                            # Faden läuft in Tests nicht: noch kein Stand
                self.assertEqual((body["enabled"], body["at"], body["parts"]), (True, None, {}))
        finally:
            srv.close()

    def test_snapshot_gleich_wie_endpunkte_und_ohne_geheimnis(self):
        st = a.Store(":memory:")
        today = a.Today(st)
        p = a.Precheck(a.precheck_parts(st, lambda: {}, today=today), interval=60)
        srv = Server115(st, today=today, precheck=p)
        try:
            snap = p.run_once()
            print(f"\nVorprüfung: eine Runde {snap['duration_ms']} ms "
                  "(" + ", ".join(f"{k} {v['ms']}" for k, v in snap["parts"].items()) + ")", flush=True)
            code, body, _ = srv.get("/api/snapshot")
            self.assertEqual(code, 200)
            for k in ("enabled", "interval_s", "at", "age_s", "duration_ms", "parts"):
                self.assertIn(k, body)
            self.assertEqual(body["interval_s"], 60)
            self.assertLessEqual(body["age_s"], 2)
            want = {"/api/info", "/api/now", "/api/today?hours=24", "/api/raid", "/api/backups", "/api/smart"}
            self.assertTrue(want <= set(body["parts"]), body["parts"].keys())
            for name, part in body["parts"].items():
                self.assertTrue(part["ok"], (name, part))
                if name == "/api/today?hours=24":
                    live = srv.get(name)[1]
                    self.assertEqual(part["data"]["summary"], live["summary"])
                    self.assertEqual(part["data"]["sources"], live["sources"])
                else:
                    self.assertEqual(part["data"], srv.get(name)[1], name)   # info_reply == /api/info usw.
            self.assertEqual(body["parts"]["/api/info"]["data"]["secure"], False)
            txt = json.dumps(body)
            self.assertNotIn("geheim", txt)            # Token des Test-Servers
            for k in ("token", "apikey", "api_key", "password"):
                self.assertNotIn(f'"{k}"', txt.lower())
        finally:
            srv.close()

    def test_faden_takt_und_abruf_weckt_aus_leerlauf(self):
        n = []
        p = a.Precheck([("/api/now", lambda: n.append(1) or {})], interval=3600)
        stop = threading.Event()
        th = threading.Thread(target=p.loop, args=(stop,), kwargs={"first_wait": 0, "step": 0.05}, daemon=True)
        th.start()
        try:
            for _ in range(100):
                if n:
                    break
                time.sleep(0.02)
            self.assertEqual(len(n), 1)                 # erste Runde, dann wartet der Faden 3600 s
            time.sleep(0.2)
            self.assertEqual(len(n), 1)
            p.started -= 4000                           # 30 Min. ohne Abruf
            self.assertTrue(p.reply()["idle"])
            for _ in range(100):
                if len(n) >= 2:
                    break
                time.sleep(0.02)
            self.assertEqual(len(n), 2)                 # Abruf im Leerlauf: sofort eine frische Runde
            self.assertFalse(p.reply()["idle"])
        finally:
            stop.set()
            th.join(2)
        self.assertFalse(th.is_alive())

    def test_gleichzeitig_abrufen_und_rechnen(self):
        p = a.Precheck([("/api/now", lambda: {"v": list(range(50))})], interval=60)
        errs = []

        def lesen():
            try:
                for _ in range(200):
                    p.reply()
            except Exception as e:  # noqa: BLE001
                errs.append(e)
        ts = [threading.Thread(target=lesen) for _ in range(4)] + [threading.Thread(target=lambda: [p.run_once() for _ in range(50)])]
        for t in ts:
            t.start()
        for t in ts:
            t.join(10)
        self.assertEqual(errs, [])
        self.assertTrue(p.reply()["parts"]["/api/now"]["ok"])


class Precheck122ReviewTest(unittest.TestCase):
    """1.22 Review-Befunde 3, 4, 8: «Aufräumen» gemerkt und ohne Warten auf die Index-Sperre, «Heute»-Zählung je Aufruf,
    Pause nach 24 h ohne Abruf."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def _index(self):
        root = os.path.join(self.d, "root")
        os.makedirs(os.path.join(root, "Media/Downloads"))
        wfile(os.path.join(root, "Media/Downloads/a.mkv"), "wb", b"x" * 10)
        ix = a.FileIndex(os.path.join(self.d, "i.db"), root=root, exclude=set())
        ix.build()
        return ix

    def _set_last(self, ix, v):
        with ix.lock:
            ix.db.execute("INSERT OR REPLACE INTO meta VALUES ('last', ?)", (str(v),))
            ix.db.commit()

    def test_cleanup_bei_gleichem_index_nicht_neu_gerechnet(self):
        ix = self._index()
        t = [1000.0]
        memo = a.CleanupMemo(ix, clock=lambda: t[0])
        first = memo()
        self.assertEqual(first, a.cleanup_reply(ix))           # dieselbe Funktion wie /api/files/cleanup
        t[0] += 899
        self.assertEqual(memo(), first)
        self.assertEqual(memo.computed, 1)                      # Index gleich, unter 15 Min.: nicht neu gerechnet
        self._set_last(ix, ix.last_key() + 5)                   # neuer Index-Lauf
        memo()
        self.assertEqual(memo.computed, 2)
        t[0] += 900                                             # 15 Min. vorbei: auch ohne neuen Index neu
        memo()
        self.assertEqual(memo.computed, 3)

    def test_cleanup_letzter_teil_und_gemerkt_ueber_runden(self):
        ix = self._index()
        parts = a.precheck_parts(a.Store(":memory:"), lambda: {}, index=ix)
        self.assertEqual(parts()[-1][0], "/api/files/cleanup")
        self.assertIs(parts()[-1][1], parts()[-1][1])           # ein Gedächtnis für alle Runden
        memo = parts()[-1][1]
        p = a.Precheck(parts, interval=60)
        p.run_once()
        p.run_once()
        self.assertEqual(memo.computed, 1)

    def test_belegte_sperre_blockiert_runde_nicht(self):
        ix = self._index()
        memo = a.CleanupMemo(ix, lock_timeout=0.05)
        p = a.Precheck([("/api/now", lambda: {"cpu": 1}), ("/api/files/cleanup", memo)], interval=60)
        with ix.lock:                                           # Index-Bau oder Suche hält die Sperre
            t0 = time.monotonic()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                snap = p.run_once()
            self.assertLess(time.monotonic() - t0, 0.9)
        self.assertEqual(out.getvalue(), "")                    # kein Fehler im Log
        self.assertEqual(snap["parts"]["/api/files/cleanup"]["ok"], False)
        self.assertEqual(snap["parts"]["/api/files/cleanup"]["error"], "Index beschäftigt")
        self.assertTrue(snap["parts"]["/api/now"]["ok"])
        good = p.run_once()["parts"]["/api/files/cleanup"]       # Sperre frei: gerechnet
        self.assertTrue(good["ok"])
        with ix.lock:                                           # wieder belegt: gemerkter Stand
            again = p.run_once()["parts"]["/api/files/cleanup"]
        self.assertEqual((again["ok"], again["data"]), (True, good["data"]))
        with self.assertRaises(a.IndexBusy):                    # zu alt und belegt: Fehler
            memo.memo = (memo.memo[0], memo.memo[1] - 901, memo.memo[2])
            with ix.lock:
                memo()
        self.assertEqual(a.cleanup_reply(ix), {"folders": ix.cleanup(30)})   # Endpunkt wartet wie bisher

    def _today_sab(self):
        root = os.path.join(self.d, "files")
        sab = os.path.join(root, "appdata", "sabnzbd", "admin")
        os.makedirs(sab)
        db = a.sqlite3.connect(f"{sab}/history1.db")
        db.execute("CREATE TABLE history (completed INTEGER, name TEXT, category TEXT, status TEXT, bytes INTEGER, fail_message TEXT)")
        now = int(time.time())
        rows = [(now - 3600, f"neu{i}", "tv", "Completed", 1000, "") for i in range(2)]
        rows += [(now - 3 * 86400, f"alt{i}", "tv", "Completed", 1000, "") for i in range(5)]
        rows += [(now - 3 * 86400, "kaputt", "tv", "Failed", 0, "x")]
        db.executemany("INSERT INTO history VALUES (?,?,?,?,?,?)", rows)
        db.commit()
        db.close()
        return a.Today(a.Store(":memory:"), files_root=root, docker_dir=os.path.join(self.d, "dk"))

    def test_heute_24_und_168_eigene_zaehlung(self):
        t = self._today_sab()
        inner = []
        orig = t.containers

        def dazwischen(since):                                  # während «24 h» rechnet jemand «168 h» (HTTP-Faden)
            if not inner:
                inner.append(None)
                inner[0] = t.collect(168)
            return orig(since)
        with patch.object(t, "containers", dazwischen):
            day = t.collect(24)
        self.assertEqual((day["summary"]["downloads"], day["summary"]["failed"]), (2, 0))
        self.assertEqual((inner[0]["summary"]["downloads"], inner[0]["summary"]["failed"]), (7, 1))

    def test_heute_parallel(self):
        t = self._today_sab()
        errs = []

        def run(h, want):
            try:
                for _ in range(15):
                    s = t.collect(h)["summary"]
                    if (s["downloads"], s["failed"]) != want:
                        errs.append((h, s["downloads"], s["failed"]))
            except Exception as e:  # noqa: BLE001
                errs.append(e)
        ts = [threading.Thread(target=run, args=(24, (2, 0))) for _ in range(3)]
        ts += [threading.Thread(target=run, args=(168, (7, 1))) for _ in range(3)]
        for th in ts:
            th.start()
        for th in ts:
            th.join(30)
        self.assertEqual(errs, [])
        self.assertEqual([x["title"] for x in t.downloads(0)][:1], ["Heruntergeladen: neu0"])  # alte Form bleibt (Liste)

    def test_pause_nach_24h_und_aufwachen(self):
        t = [1000.0]
        p = a.Precheck([("/api/now", lambda: {"x": 1})], interval=60, clock=lambda: t[0])
        p.run_once()
        t[0] += 86399
        self.assertFalse(p.paused())
        self.assertEqual(p.next_wait(), 300)                    # noch Leerlauf
        t[0] += 1
        self.assertTrue(p.paused())
        r = p.reply()                                           # weckt: wie vor der ersten Runde, gleich eine Runde
        self.assertEqual((r["at"], r["parts"], r["idle"]), (None, {}, True))
        self.assertTrue(p.kick.is_set())
        self.assertFalse(p.paused())
        self.assertEqual(p.next_wait(), 60)
        p.run_once()
        self.assertTrue(p.reply()["parts"]["/api/now"]["ok"])

    def test_faden_pausiert_und_abruf_weckt(self):
        n = []
        p = a.Precheck([("/api/now", lambda: n.append(1) or {"n": len(n)})], interval=15)
        p.started -= 90000                                      # 24 h ohne Abruf
        stop = threading.Event()
        th = threading.Thread(target=p.loop, args=(stop,), kwargs={"first_wait": 0, "step": 0.05}, daemon=True)
        th.start()
        try:
            for _ in range(100):
                if n:
                    break
                time.sleep(0.02)
            self.assertEqual(len(n), 1)
            time.sleep(0.3)
            self.assertEqual(len(n), 1)                         # pausiert: keine weitere Runde
            self.assertEqual(p.reply()["parts"], {})            # Abruf weckt
            for _ in range(100):
                if len(n) >= 2:
                    break
                time.sleep(0.02)
            self.assertEqual(len(n), 2)
            self.assertTrue(p.reply()["parts"]["/api/now"]["ok"])
        finally:
            stop.set()
            th.join(2)
        self.assertFalse(th.is_alive())
