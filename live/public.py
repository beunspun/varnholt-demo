"""The hosted copy of the demo: the same server code as the laptop (serve.py), with the public caps.
Plan: work/build/design/Hosting plan (4 Dec 2026).md. Run: python -B live/public.py

Settings come from the host, never from a file:
  PORT          the port to listen on (the host sets it)
  SITE_NAME     the site's name, such as demo.onrender.com (else RENDER_EXTERNAL_HOSTNAME)
  DATA_DIR      the disk folder that keeps the cost log through restarts (must already exist)
  ANTHROPIC_API_KEY   held only in the host's secret store. No key: the AI is off
  LIVE          "on" lets the AI answer. Anything else, or missing, is the stop switch: the AI is off
  BIND          the address to listen on (default 0.0.0.0)
  PROXY_HOPS    which X-Forwarded-For entry is the visitor, counted from the right (default 1)
With the AI off, every visitor sees the prepared question and card, as on any refusal.
"""
import datetime
import fcntl
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

import serve

HERE = Path(__file__).resolve().parent
KEEP = ("id", "time", "model", "visitor", "tokens", "cost_gbp", "seconds", "result")  # no typed words, no addresses


class PublicLog(serve.Log):
    """The cost log on the host's disk. Keeps only KEEP. Refuses a call past the total, day or visitor cap."""

    def __init__(self, path, day_calls, visitor_calls):
        super().__init__(path, must_exist=True)  # deleted mid-run: no call is made
        self.day_calls, self.visitor_calls = int(day_calls), int(visitor_calls)

    def _add(self, d):
        super()._add({k: d[k] for k in KEEP if k in d})

    def today(self, day, visitor):
        """Calls started on this day (UTC), in all and by this visitor. A damaged line raises, so no call."""
        seen, mine = set(), set()
        for line in self.path.read_text("utf-8").splitlines():
            d = json.loads(line)
            if str(d["time"])[:10] == day:
                seen.add(d["id"])
                if d.get("visitor") == visitor:
                    mine.add(d["id"])
        return len(seen), len(mine)

    def reserve(self, d, cap):
        with self.lock:
            spent = self.total()[1]
            day, mine = self.today(d["time"][:10], d.get("visitor"))
            if d.get("visitor") is None or day >= self.day_calls or mine >= self.visitor_calls \
                    or not spent + d["cost_gbp"] <= cap:
                return False
            self._add(d)
            return True


class Off:
    """The AI is off (stop switch, or no key): no call, the page shows what is prepared."""

    def ask(self, lines, deadline, visitor=None):
        return "off", None

    card = ask


class PublicHandler(serve.Handler):
    salt, hops = "", 1
    same_origin_frames = False  # no other page may frame the hosted demo: X-Frame-Options DENY, frame-ancestors 'none'

    def pitch_file(self):
        return None  # the hosted copy never serves the presentation folder

    def visitor(self):
        """A mark for this visitor today: scrambled with a secret salt and the day, so it holds no address
        and can't be followed from one day to the next. Behind the host's proxy the visitor's address is
        the X-Forwarded-For entry the proxy added (counted from the right), so a faked entry is ignored."""
        fwd = [x.strip() for x in ",".join(self.headers.get_all("X-Forwarded-For") or []).split(",") if x.strip()]
        addr = fwd[-self.hops] if len(fwd) >= self.hops else self.client_address[0]
        day = serve.now()[:10]
        return hashlib.sha256((self.salt + "|" + day + "|" + addr).encode()).hexdigest()[:16]


def settings(env):
    """Read the host's settings. Stops with a plain message if the site can't work safely."""
    site = (env.get("SITE_NAME") or env.get("RENDER_EXTERNAL_HOSTNAME") or "").strip().lower()
    if not site or not all(c.isalnum() or c in ".-" for c in site):
        sys.exit("SITE_NAME is missing or not a plain site name, so no request could pass. Set it on the host.")
    data = Path(env.get("DATA_DIR", ""))
    if not env.get("DATA_DIR") or not data.is_dir():
        sys.exit("DATA_DIR is missing or not a folder, so the spend count would not survive a restart.")
    port = env.get("PORT", "10000")
    if not port.isdigit() or not 0 <= int(port) < 65536:
        sys.exit("PORT must be a number.")
    hops = env.get("PROXY_HOPS", "1")
    if not hops.isdigit() or int(hops) < 1:
        sys.exit("PROXY_HOPS must be a whole number from 1.")
    return {"port": int(port), "site": site, "data": data, "key": bool(env.get("ANTHROPIC_API_KEY", "").strip()),
            "live": env.get("LIVE", "").strip().lower() == "on", "bind": env.get("BIND", "0.0.0.0"), "hops": int(hops)}


def salt(data):
    """A random secret kept on the disk, so visitor marks stay the same through a restart."""
    p = data / "salt"
    if not p.exists():
        p.write_text(secrets.token_hex(16))
        p.chmod(0o600)
    return p.read_text().strip()


def make(env, client_maker, cfg=None, page=serve.PAGE):
    """Build the server from the host's settings. client_maker() is only called with a key and LIVE=on."""
    cfg = cfg or json.loads((HERE / "config.public.json").read_text("utf-8"))
    s = settings(env)
    path = s["data"] / "calls.jsonl"
    if not path.exists():
        path.touch()  # created once at start; if it goes missing later, no call is made
    log = PublicLog(path, cfg["day_calls"], cfg["visitor_calls"])
    on = s["key"] and s["live"]
    asker, films = serve.parts(cfg, client_maker() if on else None, log)
    srv = serve.make_server(asker if on else Off(), s["port"], page, cfg["seconds"], cfg["card_seconds"], films,
                            bind=s["bind"], hosts=(s["site"],), scheme="https", most=cfg["max_connections"],
                            base=PublicHandler)
    srv.RequestHandlerClass.salt, srv.RequestHandlerClass.hops = salt(s["data"]), s["hops"]
    srv.ai = "on" if on else "off (%s)" % ("no key" if not s["key"] else "LIVE is not on")
    return srv


def main():
    env = os.environ
    cfg = json.loads((HERE / "config.public.json").read_text("utf-8"))
    s = settings(env)
    lock = open(str(s["data"] / ".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("Already running on this disk. Stop the other one first.")

    def client():
        import anthropic  # reads ANTHROPIC_API_KEY itself; the key is never printed or logged
        return anthropic.Anthropic(max_retries=0, timeout=cfg["card_seconds"])

    srv = make(env, client, cfg)
    print("Serving https://%s/ on port %d. AI %s. Caps: GBP %.2f in all, %d calls a day, %d per visitor, %d connections."
          % (s["site"], s["port"], srv.ai, cfg["cap_gbp"], cfg["day_calls"], cfg["visitor_calls"],
             cfg["max_connections"]), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
