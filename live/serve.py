"""The AI's question and fix card for the demo's Talk scene.
Run as it is, it is the laptop demo: 127.0.0.1 only, and the cost log and the lock are the old server's
(../../prototype/live), so the GBP 5 cap covers both. It also serves Story's pitch folder read-only under /pitch/,
and lets only a page on this same server frame the demo. --stop-after GBP (or STOP_AFTER_GBP) caps one run. public.py runs the same code for the hosted copy, with its own caps."""
import datetime
import fcntl
import http.server
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAGE = HERE.parent / "prototype-live.html"
FLOW = HERE.parent / "flow.json"
SHARED = HERE.parent.parent / "prototype" / "live"
PITCH = HERE.parents[2] / "story" / "Pitch page (3 Dec 2026)"  # served read-only under /pitch/, laptop only
PITCH_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css", ".js": "text/javascript", ".png": "image/png",
               ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml", ".webp": "image/webp",
               ".woff2": "font/woff2", ".mp4": "video/mp4", ".wav": "audio/wav"}  # anything else: not found
MAX_BODY, MAX_LINES, MAX_TEXT = 8192, 8, 220
NO = {"ok": False}


# ---------- checks on what comes in ----------
def check_lines(raw):
    """Return clean lines, or raise ValueError."""
    d = json.loads(raw.decode("utf-8"))
    if not isinstance(d, dict) or set(d) != {"lines"} or not isinstance(d["lines"], list):
        raise ValueError
    if not 1 <= len(d["lines"]) <= MAX_LINES:
        raise ValueError
    out = []
    for x in d["lines"]:
        if not isinstance(x, dict) or set(x) != {"who", "text"}:
            raise ValueError
        if x["who"] not in ("technician", "assistant") or not isinstance(x["text"], str):
            raise ValueError
        if not x["text"].strip() or len(x["text"]) > MAX_TEXT:
            raise ValueError
        x["text"].encode("utf-8")  # a lone surrogate fails here, before any call
        out.append({"who": x["who"], "text": x["text"]})
    if out[-1]["who"] != "technician":
        raise ValueError
    return out


# ---------- checks on what the model says ----------
START = re.compile(r"(what|how|which|where|when|why|does)\b", re.I)
UNITS = re.compile(r"\b(n\.?m|newtons?|metres?|meters?|m?bar|psi|k?pa|pascals?|degrees?|celsius|percent|"
                   r"mm|cm|kg|kilos?|grams?|volts?|amps?|watts?|rpm|hz|seconds?|minutes?|hours?|"
                   r"millimetres?|litres?|inch(es)?)\b|[%°€£$]", re.I)
NUMBERS = re.compile(r"\b(zero|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|"
                     r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|half)\b", re.I)
ADVICE = re.compile(r"\b(you should|should you|try|make sure|recommend|suggest|advise|how about|what about|"
                    r"why not|what if|don't you|didn't you|you could|you must|you need|we need|ensure)\b", re.I)
NAMES = re.compile(r"\b(who|whom|whose|names?|named|called)\b", re.I)
PARTS = re.compile(r"\b(bolt|valve|sensor|pump|heater|gasket|hinge|hose|motor|seal|frame|bearing|fan|belt|"
                   r"filter|wire|wiring|cable|relay|fuse|thermocouple|controller|latch|clamp|pipe|fitting|"
                   r"torque|weld|screw|nut|flange|door|crack)", re.I)


def check_question(text, lines):
    """Return the question if it is safe to show, else None."""
    if not isinstance(text, str) or "\n" in text or "\r" in text:
        return None
    q = text.strip().replace("’", "'").replace("‘", "'")
    if not 10 <= len(q) < 140 or not q.endswith("?") or q.count("?") != 1:
        return None
    if not START.match(q) or re.search(r"[.!;:]\s", q):
        return None
    if not re.fullmatch(r"[A-Za-zÀ-ɏ ,.'()/?-]+", q):  # no digits, HTML, newlines, long dashes
        return None
    if any(r.search(q) for r in (UNITS, NUMBERS, ADVICE, NAMES)):
        return None
    said = " ".join(x["text"] for x in lines if x["who"] == "technician").lower()
    if any(m.group(1).lower() not in said for m in PARTS.finditer(q)):
        return None  # names a part the technician has not named
    return q


# Only said on a card if the technician said it: more parts, and any claim that it worked or is safe.
MORE = re.compile(r"\b(gear|impeller|coupling|roller|shaft|brake|blade|piston|regulator|breaker|compressor|thermostat|"
                  r"test|pass|safe|confirm|verif|certif|approv)", re.I)
FIELDS = ("symptom", "first_check", "fix")
QUOTE = "check_quote"  # the person's own words the check rests on
ADDED = "check_added"  # words at the end of Check first that come only from the job record (Part 4 point 2b)
CANNOT = ("not_a_job", "unsafe", "instructions")
EMPTY = re.compile(r"(not (said|stated|given|known|mentioned|specified|provided|applicable)|unknown|none|n/?a|-+)?[.]?", re.I)  # nobody said it


# Check first must be specific (Part 4 point 2): a verb, the part, what about it, when or in what order if said.
VERB = re.compile(r"(check|look at|test)\b", re.I)
VAGUE = re.compile(r"\b(keep an eye|eye on|watch|monitor|careful|regular|from time to time|now and then|as needed|"
                   r"if needed|keep track|look out)", re.I)
GLUE = set("the a an is are was were be been it its they them their that this these those for of on in at by to "
           "and or while when whenever before after first then next time once still not no any all both each with "
           "from into out up down there here where whether if until as so has have had do does again check look test".split())
ABOUT = set("tight tightness tension loose worn wear damage damaged crack cracked cracks split splits leak leaks "
            "leaking dirt dirty blocked secure".split())  # what about the part; anything else must have been said


def words(t):
    t = t.lower().replace("’", "'").replace("‘", "'").replace("'s", "")
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in re.findall(r"[a-z0-9]+", t)]


def was_said(w, said):
    """True if the technician said this word, or another form of it (bolt/bolts, replace/replacing)."""
    for s in said:
        if s == w:
            return True
        n = min(4, len(s), len(w))
        if n >= 3 and s[:n] == w[:n]:
            return True
    return False


def specific_check(v, said):
    """Return the check if it is specific and built only from words the technician said, else ""."""
    ws = words(v)
    if not VERB.match(v) or VAGUE.search(v) or len(ws) < 4:
        return ""
    if any(w not in GLUE and w not in ABOUT and not was_said(w, said) for w in ws):
        return ""  # a part, condition or order nobody said
    if not any(w not in GLUE and w not in ABOUT for w in ws):
        return ""  # names no part
    return v


def job_record(flow):
    """The demo's job record, read from flow.json: the job phone (scene J) and the record check line (scene A)."""
    sc = flow["scenes"]
    ph = sc["J"]["phone"]
    out = [ph["job"]] + [v for _, v in ph["parts"]] + [c[1] for c in sc["A"]["checks"] if "job record" in c[0]]
    return [x for x in out if isinstance(x, str) and x.strip()]


SAME = {"replac": "chang"}  # the record says the seal was "changed"; "replacing" it is the same step


def tidy(t):
    """Tidy a check after the job-record words are taken out."""
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"\s+([,.;])", r"\1", t)
    t = re.sub(r"[,;]+(?=\.|$)", "", t).strip(" ,;")
    return t + "." if t and not t.endswith((".", "?", "!")) else t


PASSED = re.compile(r"(?:\b([A-Za-z]+) )?\b(tests?|tested)\b(?: [a-z]+){0,2} (pass(?:ed|es)?)\b|\b(pass(?:ed|es)?)(?: [a-z]+){0,2} tests?\b")


def keep_passed(fix, lines, most):
    """A test the technician said passed stays on the fix: their words, copied if the model left them out.
    Only added to a fix that has words, so a test is never passed off as the fix itself. Never a name."""
    if not fix:
        return fix
    for x in lines:
        if x["who"] != "technician":
            continue
        for m in PASSED.finditer(x["text"].replace("\u2019", "'")):
            said, before = m.group(0), m.group(1)
            if before and (before[0].isupper() and m.group(2) == "tested" or before.lower() in GLUE):
                said = said[len(before) + 1:]  # a capital before "tested" may be a name; "the" adds nothing
            if not all(was_said(w, set(words(fix))) for w in words(said) if w not in GLUE):
                t = tidy(fix) + " " + said[0].upper() + said[1:] + "."
                fix = t if len(t) <= most else fix
    return fix


def added_ok(a, low, rec_low, numbers):
    """True if every word added from the job record is in the record (or was said), and it adds no claim."""
    pool, rec = set(words(low)) | set(words(rec_low)), set(words(rec_low))
    ws = words(a)
    if not ws or re.search(r"[<>{}\[\]\\`|\x00-\x1f\x7f]|://", a) or not a.isprintable():
        return False
    for w in ws:
        if w not in GLUE and not was_said(w, pool) and \
                not any(w.startswith(k) and any(r.startswith(v) for r in rec) for k, v in SAME.items()):
            return False
    if not set(re.findall(r"\d+(?:[.,:]\d+)*", a)) <= numbers:
        return False
    both = low + " " + rec_low
    return not any(m.group(0).lower() not in both for rx in (NUMBERS, UNITS, PARTS, MORE) for m in rx.finditer(a))


def check_card(text, lines, limits, record=()):
    """Return ("ok", card), ("refused", None) or ("rejected", None). The card has FIELDS and ADDED."""
    bad = ("rejected", None)
    try:
        d = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip()))
    except ValueError:
        return bad
    if not isinstance(d, dict):
        return bad
    if set(d) == {"cannot"} and d["cannot"] in CANNOT:
        return "refused", None
    if set(d) != set(FIELDS) | {QUOTE, ADDED} or not all(isinstance(v, str) for v in d.values()):
        return bad
    card = {k: d[k].replace("\u2019", "'").replace("\u2018", "'").strip() for k in FIELDS}
    card = {k: "" if EMPTY.fullmatch(v) else v for k, v in card.items()}  # left for a person to fill
    said = " ".join(x["text"] for x in lines if x["who"] == "technician").replace("\u2019", "'")
    low, numbers = said.lower(), set(re.findall(r"\d+(?:[.,:]\d+)*", said))
    flat = lambda t: "".join(t.replace("\u2019", "'").replace("\u2018", "'").lower().split())
    quote = d[QUOTE].strip().strip('"\u201c\u201d')
    if len(quote.split()) < 2 or not any(flat(quote) in flat(x["text"]) for x in lines if x["who"] == "technician"):
        card["first_check"] = ""  # nobody said it
    rec_low = " ".join(record).replace("\u2019", "'").lower()
    fc, added = card["first_check"], d[ADDED].replace("\u2019", "'").strip().strip('"\u201c\u201d').strip(" ,.")
    base = fc
    if fc and added:
        i = fc.lower().find(added.lower())
        if i < 0:
            fc = base = added = ""  # the added words can't be told apart, so no check: a person fills it in
        else:
            base = tidy(fc[:i] + fc[i + len(added):])
    base = specific_check(base, set(words(low))) if base else ""
    if not base or not added:
        fc, added = base, ""
    elif not added_ok(added, low, rec_low, numbers | set(re.findall(r"\d+(?:[.,:]\d+)*", rec_low))) \
            or len(fc) > limits["first_check"]:
        fc, added = base, ""  # an added word is not in the job record: keep what the person said, drop the rest
    card["first_check"] = base  # the person's part is checked below like every other part
    only_record = set(words(rec_low)) - set(words(low)) - GLUE
    def from_record(t):
        return any(w in only_record or any(was_said(w, {r}) and not was_said(w, set(words(low))) for r in only_record)
                   for w in words(t) if w not in GLUE)
    for k in ("symptom", "fix"):  # a fact only the job record holds is never passed off as the person's words
        if from_record(card[k]):  # drop only the sentences that hold it; the person's own sentences stay
            card[k] = tidy(" ".join(s for s in re.split(r"(?<=[.;!?])\s+", card[k]) if not from_record(s)))
    card["fix"] = keep_passed(card["fix"], lines, limits["fix"])
    if not any(card.values()):
        return bad
    for k, v in card.items():
        if len(v) > limits[k] or re.search(r"[<>{}\[\]\\`|\x00-\x1f\x7f]|://", v) or not v.isprintable():
            return bad
        if not set(re.findall(r"\d+(?:[.,:]\d+)*", v)) <= numbers:
            return bad
        for rx in (NUMBERS, UNITS, PARTS, MORE):
            if any(m.group(0).lower() not in low for m in rx.finditer(v)):
                return bad
        # a capital letter inside a sentence is a name, or a word the technician wrote
        if any(m.group(1).lower() not in low for m in re.finditer(r"(?<=[^.?!:]\s)([A-Z\u00c0-\u00de][\w-]+)", v)):
            return bad
    card["first_check"], card[ADDED] = fc, added
    return "ok", card


# ---------- the cost log ----------
class Log:
    """Each call writes a 'reserve' line first, then a 'done' line. No 'done' means the reserve counts."""

    def __init__(self, path, must_exist=False):
        self.path, self.lock, self.must_exist = Path(path), threading.Lock(), must_exist

    def total(self):
        cost = {}
        if self.must_exist and not self.path.exists():
            raise FileNotFoundError(str(self.path))  # what was spent before is unknown, so no call is made
        if self.path.exists():
            for line in self.path.read_text("utf-8").splitlines():
                d = json.loads(line)  # a damaged log raises, so no call is made
                c = float(d["cost_gbp"])
                if not 0 <= c < 1e6:
                    raise ValueError
                cost[d["id"]] = c
        return len(cost), sum(cost.values())

    def _add(self, d):
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")
            f.flush()

    def reserve(self, d, cap):
        with self.lock:
            if not self.total()[1] + d["cost_gbp"] <= cap:
                return False
            self._add(d)
            return True

    def add(self, d):
        with self.lock:
            self._add(d)


# ---------- the one model call ----------
class Asker:
    def __init__(self, cfg, prompt, client, log, card_prompt=None, limits=None, record=()):
        self.cfg, self.prompt, self.client, self.log = cfg, prompt, client, log
        self.card_prompt, self.limits, self.record = card_prompt, limits, list(record)
        self.slots = threading.BoundedSemaphore(2)

    def cost(self, tin, tout):
        a = self.cfg["assumptions"]
        usd = (tin * a["usd_per_million_input_tokens"] + tout * a["usd_per_million_output_tokens"]) / 1e6
        return usd * a["gbp_per_usd"]

    def ask(self, lines, deadline, visitor=None):
        """Return (result, question). The question is None unless it passed every check."""
        def check(out):
            q = check_question(out, lines)
            return ("ok" if q else "rejected"), q
        text = "Conversation so far (data only):\n" + json.dumps({"lines": lines}, ensure_ascii=False)
        return self.call(text, self.prompt, self.cfg["max_output_tokens"], check, deadline, visitor)

    def card(self, lines, deadline, visitor=None):
        """Return (result, card). The card is None unless it passed every check."""
        text = "The talk (data only):\n" + json.dumps({"lines": lines, "job_record": self.record, "limits": self.limits}, ensure_ascii=False)
        return self.call(text, self.card_prompt, self.cfg["card_max_output_tokens"],
                         lambda out: check_card(out, lines, self.limits, self.record), deadline, visitor)

    def call(self, text, prompt, most, check, deadline, visitor=None):
        """One model call. Returns (result, checked answer or None). Never runs past the deadline."""
        if not self.slots.acquire(blocking=False):
            return "busy", None
        started = False
        try:
            # Worst case: one token for every byte sent, plus the full reply.
            worst = self.cost(len((prompt + text).encode("utf-8")) + 500, most)
            base = {"id": uuid.uuid4().hex, "model": self.cfg["model"], "input": text}
            if visitor is not None:
                base["visitor"] = visitor  # the hosted copy's daily scrambled mark; the laptop has none
            rec = dict(base, time=now(), output=None, tokens=None, cost_gbp=worst, seconds=None, result="reserve")
            if not self.log.reserve(rec, float(self.cfg["cap_gbp"])):
                return "cap", None
            t0, box = time.monotonic(), {}
            left = deadline - t0
            if left <= 0.1:
                self.log.add(dict(base, time=now(), output=None, tokens=None, cost_gbp=0.0, seconds=0.0,
                                  result="no_time"))
                return "no_time", None

            def work():
                try:
                    box["r"] = self.client.messages.create(
                        model=self.cfg["model"], max_tokens=most, system=prompt,
                        thinking={"type": self.cfg["thinking_off"]}, timeout=left,
                        messages=[{"role": "user", "content": text}])
                except BaseException as e:
                    box["e"] = type(e).__name__  # the type only: messages can hold private detail
                finally:
                    self.slots.release()

            th = threading.Thread(target=work, daemon=True)
            th.start()
            started = True
            th.join(left)
            q, out, tokens, cost, result = None, None, None, worst, "timeout"
            if "e" in box:
                result = "error:" + box["e"]
            elif "r" in box:
                r = box["r"]
                try:
                    tin, tout = int(r.usage.input_tokens), int(r.usage.output_tokens)
                    tokens, cost = {"in": tin, "out": tout}, self.cost(tin, tout)
                    out = "".join(b.text for b in r.content if b.type == "text")
                    result, q = check(out) if r.stop_reason == "end_turn" else ("rejected", None)
                except Exception as e:
                    q, cost, result = None, worst, "error:" + type(e).__name__
            self.log.add(dict(base, time=now(), output=out, tokens=tokens, cost_gbp=cost,
                              seconds=round(time.monotonic() - t0, 3), result=result))
            return result, q
        finally:
            if not started:
                self.slots.release()


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


# ---------- the web server ----------
class Handler(http.server.BaseHTTPRequestHandler):
    timeout = 2  # a stalled connection is dropped
    asker, page, seconds, port = None, PAGE, 5, 8765
    hosts, scheme = (), "http"  # the site names allowed in Host, and http or https (set by make_server)
    card_seconds, films = 8, {}  # films: web path -> file
    pitch = None  # the presentation folder served under /pitch/ (laptop only), or None
    same_origin_frames = True  # laptop: the presentation on this server may frame the demo; public.py sets False (DENY)
    redirect_to = None  # laptop only (set by make_server): a GET for localhost goes to this http://127.0.0.1:<port>

    def log_message(self, *a):
        pass

    def frame_headers(self):
        if self.same_origin_frames:
            return (("Content-Security-Policy", "frame-ancestors 'self'"), ("X-Frame-Options", "SAMEORIGIN"))
        return (("Content-Security-Policy", "frame-ancestors 'none'"), ("X-Frame-Options", "DENY"))

    def send(self, code, kind, body):
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                     ("X-Content-Type-Options", "nosniff")) + self.frame_headers() + (("Connection", "close"),):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def pitch_file(self):
        """The file in the presentation folder this /pitch/ path names, or None. Only plain files of the PITCH_TYPES
        inside the folder: no '..', no hidden names, no links, no folder listing."""
        if self.pitch is None or not self.path.startswith("/pitch/"):
            return None
        try:
            rel = urllib.parse.unquote(self.path.split("?")[0][len("/pitch/"):], errors="strict")
        except UnicodeDecodeError:
            return None
        segs = rel.split("/")
        if not rel or any(not s or s in (".", "..") or s.startswith(".") or "\\" in s or "\x00" in s for s in segs):
            return None
        root = Path(self.pitch).resolve()
        p = root.joinpath(*segs)
        if p.suffix.lower() not in PITCH_TYPES or any(q.is_symlink() for q in [p, *p.parents][:len(segs)]):
            return None
        if p.resolve() != p or not p.resolve().is_relative_to(root) or not p.is_file():
            return None
        return p

    def host_ok(self):
        h = self.headers.get_all("Host") or []
        return len(h) == 1 and h[0] in self.hosts

    def visitor(self):
        """Who is asking, for the per-visitor cap. The laptop has no such cap (public.py fills this in)."""
        return None

    def to_127(self):
        """Laptop only: a GET for localhost goes to the same path and query on 127.0.0.1, because the presentation
        picks the live demo only when opened at 127.0.0.1. True if it was sent on."""
        h = self.headers.get_all("Host") or []
        if self.redirect_to is None or len(h) != 1 or h[0] not in ("localhost", "localhost:%d" % self.port):
            return False
        if not self.path.startswith("/") or not self.path.isprintable():
            return False
        self.send_response(302)
        for k, v in (("Location", self.redirect_to + self.path), ("Content-Length", "0"), ("Cache-Control", "no-store"),
                     ("Connection", "close")):
            self.send_header(k, v)
        self.end_headers()
        self.close_connection = True
        return True

    def do_GET(self):
        if self.to_127():
            return
        if self.host_ok() and self.path in self.films:
            return self.send_film(self.films[self.path])
        p = self.pitch_file() if self.host_ok() else None
        if p is not None:
            kind = PITCH_TYPES[p.suffix.lower()]
            if kind.startswith(("video/", "audio/")):
                return self.send_film(p, kind)  # films need parts (Range) to play and seek
            return self.send(200, kind, p.read_bytes())
        if not self.host_ok() or self.path.split("?")[0] != "/" or self.page.is_symlink() or not self.page.is_file():
            return self.send(404, "text/plain", b"Not found")
        self.send(200, "text/html; charset=utf-8", self.page.read_bytes())

    def send_film(self, path, kind=None):
        kind = kind or ("audio/wav" if path.suffix == ".wav" else "video/mp4")
        if path.is_symlink() or not path.is_file():
            return self.send(404, "text/plain", b"Not found")
        body = path.read_bytes()
        size, m = len(body), re.fullmatch(r"bytes=(\d{1,12})-(\d{0,12})", self.headers.get("Range", ""))
        a, b = (int(m[1]), min(int(m[2] or size - 1), size - 1)) if m else (0, size - 1)
        part = bool(m) and a <= b  # a browser asks for parts of a film when it moves about in it
        try:
            self.send_response(206 if part else 200)
            if part:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (a, b, size))
                body = body[a:b + 1]
            for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Accept-Ranges", "bytes"),
                         ("X-Content-Type-Options", "nosniff"), ("Connection", "close")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass  # the browser had enough
        self.close_connection = True

    def do_POST(self):
        card = self.path == "/card"
        deadline, ans = time.monotonic() + (self.card_seconds if card else self.seconds) - 0.25, NO
        try:
            lines = self.read_request(deadline)
            if card:
                result, got = self.asker.card(lines, deadline, visitor=self.visitor())
                ans = {"ok": True, "card": {k: got[k] for k in FIELDS}, ADDED: got[ADDED]} if got else {"ok": False, result: True} if result in ("refused", "rejected") else NO
            else:
                result, q = self.asker.ask(lines, deadline, visitor=self.visitor())
                ans = {"ok": True, "question": q} if q else {"ok": False, "rejected": True} if result == "rejected" else NO
        except Exception:
            ans = NO
        try:
            self.send(200, "application/json", json.dumps(ans).encode())
        except OSError:
            self.close_connection = True  # the page gave up

    def read_request(self, deadline):
        h = self.headers
        origin = h.get("Origin")
        if self.path not in ("/ask", "/card") or not self.host_ok() or h.get("Transfer-Encoding"):
            raise ValueError
        if origin is not None and origin != self.scheme + "://" + h["Host"]:
            raise ValueError
        if h.get("Sec-Fetch-Site") not in (None, "same-origin"):
            raise ValueError
        if h.get_content_type() != "application/json" or not h.get("Content-Type"):
            raise ValueError
        n = h.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,6}", n) or not 0 < int(n) <= MAX_BODY:
            raise ValueError
        body, n = b"", int(n)
        while len(body) < n:
            if time.monotonic() > deadline:
                raise ValueError
            part = self.rfile.read1(n - len(body))
            if not part:
                raise ValueError
            body += part
        return check_lines(body)


BUSY = (b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\nContent-Length: 13\r\n"
        b"Cache-Control: no-store\r\nConnection: close\r\n\r\n{\"ok\": false}")


class Server(http.server.ThreadingHTTPServer):
    """With most set, at most that many connections at once; the rest get 'busy' straight away."""
    daemon_threads, most = True, None

    def process_request(self, request, client_address):
        if self.most is not None and not self.room.acquire(blocking=False):
            try:
                request.sendall(BUSY)
            except OSError:
                pass
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            if self.most is not None:
                self.room.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            if self.most is not None:
                self.room.release()


def make_server(asker, port, page=PAGE, seconds=5, card_seconds=8, films=(), bind="127.0.0.1", hosts=None,
                scheme="http", most=None, base=None, pitch=None):
    """The defaults are the laptop demo. hosts: the site names allowed in Host (default 127.0.0.1 and localhost
    with the port). scheme: https when a host in front handles https. most: the most connections at once.
    pitch: a folder served read-only under /pitch/ (the laptop passes Story's pitch folder; public.py never does)."""
    H = type("H", (base or Handler,), {"asker": asker, "page": Path(page), "seconds": seconds, "card_seconds": card_seconds,
                                       "films": {"/" + Path(f).name: Path(f) for f in films}, "scheme": scheme,
                                       "pitch": Path(pitch) if pitch is not None else None})
    s = Server((bind, port), H)
    if most is not None:
        s.most, s.room = int(most), threading.BoundedSemaphore(int(most))
    H.port = s.server_address[1]
    H.hosts = tuple(hosts) if hosts is not None else ("127.0.0.1:%d" % H.port, "localhost:%d" % H.port)
    if hosts is None and bind == "127.0.0.1":  # the laptop demo only; public.py names its site, so never redirects
        H.redirect_to = "http://127.0.0.1:%d" % H.port
    return s


def parts(cfg, client, log, here=HERE):
    """The asker and the films, read from the prompts and flow.json beside this file (shared with public.py)."""
    flow = json.loads((here.parent / "flow.json").read_text("utf-8"))
    asker = Asker(cfg, (here / "prompt.txt").read_text("utf-8"), client, log,
                  (here / "card-prompt.txt").read_text("utf-8"), {k: flow["limits"][k] for k in FIELDS}, job_record(flow))
    films = [here.parent / x["film"] for x in flow["scenes"].values() if x.get("film")]
    s = flow.get("sounds", {})  # the voice files, served like the films: only those named in flow.json, only plain .wav names
    names = [v for k, v in s.items() if k not in ("ask", "line1_edited_words")] + list(s.get("ask", {}).values())
    films += [here.parent / n for n in names if isinstance(n, str) and re.fullmatch(r"[a-z0-9-]+\.wav", n)]
    return asker, films


# ---------- a run's own spending stop (laptop only; public.py keeps its own caps) ----------
def stop_after(argv, env):
    """GBP this run may add to the log, from --stop-after GBP or STOP_AFTER_GBP, or None (no run stop).
    Both given: the smaller. Raises ValueError on anything that is not a number from 0."""
    got = []
    for i, a in enumerate(argv):
        if a == "--stop-after":
            got.append(argv[i + 1] if i + 1 < len(argv) else "")
        elif a.startswith("--stop-after="):
            got.append(a.split("=", 1)[1])
    if env.get("STOP_AFTER_GBP", "").strip():
        got.append(env["STOP_AFTER_GBP"])
    vals = []
    for g in got:
        try:
            v = float(g)
        except ValueError:
            v = -1.0
        if not 0 <= v < 1e6:  # also refuses nan and inf
            raise ValueError("The run's stop must be a sum in GBP from 0, such as --stop-after 0.06.")
        vals.append(v)
    return min(vals) if vals else None


def run_cap(cap, start, stop):
    """The cap reserve() uses: the overall cap, or less if this run has a stop counted from the log's start total."""
    return float(cap) if stop is None else min(float(cap), start + stop)


def stop_line(cap, start, stop):
    if stop is None:
        return "Run stop: none (only the GBP %.2f overall cap)." % cap
    return "Run stop: this run may spend GBP %.4f more: no call starts unless it fits under GBP %.4f in all " \
           "(log at start GBP %.4f; overall cap GBP %.2f)." % (stop, run_cap(cap, start, stop), start, cap)


def main():
    cfg = json.loads((HERE / "config.json").read_text("utf-8"))
    log = Log(SHARED / "calls.jsonl", must_exist=True)
    try:
        stop = stop_after(sys.argv[1:], os.environ)
    except ValueError as e:
        sys.exit(str(e))
    if "--cost" in sys.argv:
        n, c = log.total()
        print("%d calls, about GBP %.4f of GBP %.2f (from assumed prices, set high)" % (n, c, cfg["cap_gbp"]))
        print(stop_line(cfg["cap_gbp"], c, stop))
        return
    lock = open(str(SHARED / ".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("Already running. Stop the other one first.")
    start = log.total()[1]  # read under the lock, so no other run adds to it first
    print(stop_line(cfg["cap_gbp"], start, stop), flush=True)
    cfg = dict(cfg, cap_gbp=run_cap(cfg["cap_gbp"], start, stop))
    import anthropic
    client = anthropic.Anthropic(max_retries=0, timeout=cfg["card_seconds"])
    asker, films = parts(cfg, client, log)
    s = make_server(asker, cfg["port"], PAGE, cfg["seconds"], cfg["card_seconds"], films, pitch=PITCH)
    print("Open http://127.0.0.1:%d/  (Ctrl+C stops it)" % cfg["port"], flush=True)
    print("The pitch, with the demo framed inside it: http://127.0.0.1:%d/pitch/pitch.html" % cfg["port"], flush=True)
    try:
        s.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.")


if __name__ == "__main__":
    main()
