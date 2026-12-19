#!/usr/bin/env python3
"""NookOS shell server v9: stdlib only.
Dashboard, kid site, setup, parents PIN, settings, files/photos,
AI helper + AI app creator, auto-update check/apply."""
import base64, hashlib, html, json, os, re, secrets, shutil, subprocess, tarfile
import time, urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

BASE = Path(__file__).resolve().parent.parent  # /opt/nookos or overlay/opt/nookos
SHELL = BASE / "shell" / "index.html"
SITE_DIR = Path(os.environ.get("NOOK_SITE_DIR", "/srv/nook-site"))
if not SITE_DIR.parent.exists():
    SITE_DIR = BASE / "site"
DATA = Path(os.environ.get("NOOK_DATA_DIR", str(BASE / "data")))
APPS_DIR = DATA / "apps"
FILES_DIR = DATA / "files"
PHOTOS_DIR = DATA / "photos"
CONFIG = DATA / "config.json"
PORT = int(os.environ.get("NOOK_PORT", "8080"))
OLLAMA = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
MODEL = os.environ.get("NOOK_MODEL", "llama3.2:1b")
UPDATE_URLS = [u for u in os.environ.get(
    "NOOK_UPDATE_URLS",
    "https://raw.githubusercontent.com/palkipl/nookos/main/version.json,https://nook.luminoai.pro/version.json,https://mwcrobotics.org/nook-version.json"
).split(",") if u.strip()]
VERSION = "9.0.0"
_vf = BASE / "VERSION"
if _vf.exists():
    VERSION = _vf.read_text().strip() or VERSION
TOKENS = {}  # parent session token -> expiry

DEFAULT_CONFIG = {
    "setup_done": False, "kid_name": "", "pin_salt": "", "pin_hash": "",
    "bedtime": {"enabled": False, "time": "20:00", "wake": "07:00"},
    "visitors": ["Grandma", "Best friend"], "site_name": "",
}

def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        cfg.update(json.loads(CONFIG.read_text()))
    except Exception:
        pass
    return cfg

def save_config(cfg):
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=1))
    tmp.replace(CONFIG)

def hash_pin(pin, salt):
    return hashlib.sha256((salt + ":" + pin).encode()).hexdigest()

def set_pin(cfg, pin):
    cfg["pin_salt"] = secrets.token_hex(8)
    cfg["pin_hash"] = hash_pin(pin, cfg["pin_salt"])

def pin_ok(cfg, pin):
    return bool(cfg.get("pin_hash")) and secrets.compare_digest(
        hash_pin(str(pin or ""), cfg.get("pin_salt", "")), cfg["pin_hash"])

def bedtime_active(cfg):
    b = cfg.get("bedtime") or {}
    if not b.get("enabled"):
        return False
    now = datetime.now().strftime("%H:%M")
    t, w = b.get("time", "20:00"), b.get("wake", "07:00")
    return now >= t or now < w if t > w else t <= now < w

# Kid-friendly filter: block, never repeat the word back.
_BAD = ["fuck","shit","bitch","bastard","asshole","dick","pussy","cock","whore",
 "slut","nigger","nigga","faggot","retard","porn","sex","kill yourself","kys",
 "damn","hell","crap","piss","boobs","penis","vagina","rape","nazi","hitler"]
_BAD_RE = re.compile(r"\b(" + "|".join(re.escape(w) for w in _BAD) + r")\b", re.I)
KINDER = "Let's pick kinder words and try again. "
def kinder_ok(*texts):
    for t in texts:
        norm = re.sub(r"[^a-z ]", "", str(t or "").lower())
        squashed = norm.replace(" ", "")
        if _BAD_RE.search(norm) or any(w.replace(" ","") in squashed for w in _BAD if len(w) >= 4 and w not in ("hell","damn","crap","sex")):
            return False
    return True

def _run(args, timeout=15):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except Exception as e:
        return 1, "", str(e)

def ollama_up():
    try:
        urllib.request.urlopen(OLLAMA + "/api/tags", timeout=1)
        return True
    except Exception:
        return False

def ollama_generate(prompt, timeout=120):
    req = urllib.request.Request(OLLAMA + "/api/generate",
        data=json.dumps({"model": MODEL, "prompt": prompt, "stream": False}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read()).get("response", "")

def minecraft_running():
    rc, out, _ = _run(["systemctl", "is-active", "nookos-minecraft"], timeout=5)
    return out == "active"

def minecraft_control(action):
    if action not in ("start", "stop"):
        return {"ok": False, "error": "Unknown action."}
    if action == "start" and not ((BASE / "minecraft" / "server.jar").exists() and shutil.which("java")):
        _run(["sudo", "-n", "/usr/bin/systemctl", "start", "nookos-autoinstall"], timeout=15)
        return {"ok": True, "installing": True,
                "message": "Nook is setting up Minecraft by itself..."}
    rc, out, err = _run(["sudo", "-n", "/usr/bin/systemctl", action, "nookos-minecraft"], timeout=30)
    if rc != 0:
        return {"ok": False, "error": (err or out or "Could not " + action + " Minecraft.")[:300]}
    return {"ok": True, "running": minecraft_running()}

def _nmcli_fields(line):
    out, cur, i = [], "", 0
    while i < len(line):
        if line[i] == "\\" and i + 1 < len(line):
            cur += line[i + 1]; i += 2
        elif line[i] == ":":
            out.append(cur); cur = ""; i += 1
        else:
            cur += line[i]; i += 1
    out.append(cur); return out

def network_status():
    if not shutil.which("nmcli"):
        return {"available": False, "error": "NetworkManager not installed (demo mode)",
                "devices": [], "wifi": []}
    devices = []
    rc, out, _ = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"])
    for line in out.splitlines():
        f = _nmcli_fields(line)
        if len(f) >= 4 and f[1] in ("ethernet", "wifi"):
            ip = ""
            rc2, out2, _ = _run(["nmcli", "-t", "-f", "IP4.ADDRESS", "device", "show", f[0]])
            for l in out2.splitlines():
                if l.startswith("IP4.ADDRESS"):
                    ip = l.split(":", 1)[-1].split("/")[0]; break
            devices.append({"device": f[0], "type": f[1], "state": f[2],
                            "connection": f[3], "ip": ip})
    wifi, seen = [], set()
    rc, out, _ = _run(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list"])
    for line in out.splitlines():
        f = _nmcli_fields(line)
        if len(f) >= 4 and f[1] and f[1] not in seen:
            seen.add(f[1])
            try: sig = int(f[2])
            except Exception: sig = 0
            wifi.append({"ssid": f[1], "signal": sig, "security": f[3],
                         "connected": f[0].strip() == "*"})
    wifi.sort(key=lambda w: -w["signal"])
    connected = [d for d in devices if d["state"].startswith("connected")]
    return {"available": True, "online": bool(connected),
            "devices": devices, "wifi": wifi[:20]}

def network_connect(ssid, password):
    ssid, password = str(ssid or ""), str(password or "")
    if not (1 <= len(ssid) <= 32) or re.search(r"[\x00-\x1f\x7f]", ssid):
        return {"ok": False, "error": "Pick a Wi-Fi name from the list."}
    if password and not (8 <= len(password) <= 63):
        return {"ok": False, "error": "Wi-Fi password must be 8-63 characters."}
    if re.search(r"[\x00-\x1f\x7f]", password):
        return {"ok": False, "error": "Password has characters we cannot use."}
    if not shutil.which("nmcli"):
        return {"ok": False, "error": "NetworkManager not installed (demo mode)"}
    args = ["sudo", "-n", "/usr/bin/nmcli", "device", "wifi", "connect", ssid]
    if password:
        args += ["password", password]
    rc, out, err = _run(args, timeout=60)
    return {"ok": True, "message": f"Connected to {ssid}"} if rc == 0 else \
        {"ok": False, "error": (err or out or "Could not connect")[:300]}

# ---------- apps ----------
def slugify(name):
    s = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")[:40]
    return s or "my-app"

def list_apps():
    apps = []
    if APPS_DIR.exists():
        for meta in sorted(APPS_DIR.glob("*.json")):
            try:
                a = json.loads(meta.read_text())
                a["slug"] = meta.stem
                apps.append(a)
            except Exception:
                pass
    return apps

def app_topic(prompt):
    """Extract the real subject: 'make an app about me' -> 'me',
    'make me a dinosaur game' -> 'dinosaur'."""
    p = re.sub(r"\s+", " ", str(prompt or "")).strip().strip(".!?")
    parts = [x.strip() for x in p.split(",") if x.strip()]
    if len(parts) > 1 and len(set(x.lower() for x in parts)) == 1:
        p = parts[0]  # collapse a repeated phrase to one
    p = re.sub(r"^(please\s+)?(can you\s+)?(make|build|create|design)\s+",
               "", p, flags=re.I)
    p = re.sub(r"^(me\s+)?(a\s+|an\s+|the\s+)?", "", p, flags=re.I)
    p = re.sub(r"^(app|game|website|page)\s+(about|for|with)\s+", "", p, flags=re.I)
    p = re.sub(r"\s+(app|game|website|page)$", "", p, flags=re.I)
    p = re.sub(r"^(about|for)\s+", "", p, flags=re.I)
    return p.strip()

def app_name_for(prompt):
    topic = app_topic(prompt)
    if topic.lower() in ("me", "myself", "i"):
        return "All About Me", "you"
    if not topic or topic.lower() in ("hi", "hello", "hey", "it", "something"):
        return "", topic
    name = topic[:36].strip().title()
    if re.search(r"\bgame\b", str(prompt), re.I) and "game" not in name.lower():
        name += " Game"
    return name, topic

def _repeated(text):
    """True if a phrase repeats like a stuck model ('app about me, app about me...')."""
    words = re.findall(r"[a-z']+", str(text).lower())
    if len(words) < 12:
        return False
    grams = {}
    for i in range(len(words) - 2):
        g = tuple(words[i:i + 3]); grams[g] = grams.get(g, 0) + 1
    return bool(grams) and max(grams.values()) >= 5

def dedupe_reply(text):
    parts, seen = [], set()
    for part in re.split(r"(?<=[.!?])\s+", str(text or "").strip()):
        key = re.sub(r"\W+", " ", part.lower()).strip()
        if key and key not in seen:
            seen.add(key); parts.append(part)
    return " ".join(parts).strip()

def fallback_app_html(name, prompt):
    _, topic = app_name_for(prompt)
    topic = html.escape(topic or name)
    title = html.escape(name)
    return f"""<!doctype html><meta charset=utf-8><title>{title}</title>
<body style="font-family:system-ui,sans-serif;background:#fffaf0;color:#243b42;
text-align:center;padding:28px">
<h1>{title}</h1><p>A little app about {topic}, made on your Nook.</p>
<div id="box" style="margin:24px"><svg width="110" height="110" viewBox="0 0 100 100">
<polygon id="star" points="50,5 61,38 98,38 68,59 79,93 50,72 21,93 32,59 2,38 39,38"
fill="#f2b705" stroke="#243b42" stroke-width="3" stroke-linejoin="round"/></svg></div>
<p id="msg">Tap the star to collect points.</p>
<p>Score: <b id="score">0</b></p>
<button onclick="tap()" style="font-size:20px;padding:14px 30px;border:0;
border-radius:999px;background:#0d7a7d;color:#fff;font-weight:700">Tap me!</button>
<script>var s=0,cols=['#f2b705','#0d7a7d','#e4572e','#5b8e7d','#7b5ea7'],
msgs=['Nice tap!','Keep going!','Great job!','Wow!','You are doing it!'];
function tap(){{s++;document.getElementById('score').textContent=s;
document.getElementById('star').setAttribute('fill',cols[s%cols.length]);
document.getElementById('msg').textContent=msgs[s%msgs.length];}}</script></body>"""

def create_app(prompt, name=""):
    prompt = str(prompt or "")[:500].strip()
    if not prompt and not name:
        return {"ok": False, "error": "Tell me what app to make first! "
                "Try: make me a dinosaur game."}
    if not name:
        name, _ = app_name_for(prompt)
        if not name:
            return {"ok": False, "error": "Tell me what your app should be about! "
                    "Try: make me a dinosaur game, or make an app about me."}
    name = str(name)[:40]
    slug = slugify(name)
    APPS_DIR.mkdir(parents=True, exist_ok=True)
    if (APPS_DIR / (slug + ".json")).exists():
        meta = json.loads((APPS_DIR / (slug + ".json")).read_text())
        return {"ok": True, "app": dict(meta, slug=slug), "already": True}
    page, made_by = None, "template"
    if ollama_up():
        try:
            reply = ollama_generate(
                "Write ONE complete tiny kid-safe HTML page (inline CSS+JS only, "
                "no external links, no emoji) for this app idea: " + prompt +
                "\nReply with only the HTML code, starting <!doctype html>.", timeout=120)
            m = re.search(r"<!doctype html.*", reply, re.I | re.S)
            if m and len(m.group(0)) > 200 and not _repeated(m.group(0)):
                page = re.sub(r"https?://[^\s\"'<>]+", "#", m.group(0))[:60000]
                made_by = "ai"
        except Exception:
            page = None
    if not page:
        page = fallback_app_html(name, prompt)
    (APPS_DIR / (slug + ".html")).write_text(page)
    meta = {"name": name, "icon": "sparkle", "prompt": prompt, "made_by": made_by,
            "created": int(time.time())}
    (APPS_DIR / (slug + ".json")).write_text(json.dumps(meta))
    return {"ok": True, "app": dict(meta, slug=slug)}

def offline_reply(prompt):
    """Sensible built-in answers when the local model is still starting."""
    q = str(prompt or "").strip()
    low = q.lower()
    if re.fullmatch(r"(hi|hello|hey|hiya|yo)[!. ]*", low):
        return "Hi! Ask me something, or say \u201cmake me a dinosaur game\u201d and I will build it."
    if "your name" in low or "who are you" in low:
        return "I am Nook Helper. I live on your Nook and I can make apps and games, help with your website, and answer questions."
    if "what can you do" in low or low in ("help", "help me"):
        return ("I can make you an app or game (try \u201cmake me a space game\u201d), "
                "help build your website, and answer questions. What sounds fun?")
    if "joke" in low:
        return "Why did the computer go to the doctor? It had a virus. Want another one, or shall I make you a game?"
    if "thank" in low:
        return "You are welcome. What shall we make next?"
    if re.search(r"\b(time|date|day)\b", low) and ("what" in low or "today" in low):
        return "Right now it is " + datetime.now().strftime("%A, %B %d at %I:%M %p") + "."
    m = re.fullmatch(r"(?:what is\s+)?(-?\d+(?:\.\d+)?)\s*([+\-x*/])\s*(-?\d+(?:\.\d+)?)\??", low)
    if m:
        a, op, b = float(m.group(1)), m.group(2), float(m.group(3))
        if op == "/" and b == 0:
            return "You cannot divide by zero - even a computer says no to that one."
        val = {"+" : a+b, "-": a-b, "x": a*b, "*": a*b, "/": a/b}[op]
        return f"{m.group(1)} {op} {m.group(3)} = {val:g}."
    if re.search(r"\b(website|web ?site|web ?page)\b", low):
        return ("Tap Website on the home screen and tell it what your site is about. "
                "I will build it for you there.")
    if re.search(r"\bminecraft\b", low):
        return "Tap Minecraft World on the home screen to start your world. Friends on your Wi-Fi can join nook.local."
    return ("Good question. My local AI brain is still waking up, so I cannot answer "
            "that one properly yet. Try again in a minute, or say \u201cmake me a game\u201d "
            "and I will build one right now.")


# ---------- update ----------
def ver_tuple(v):
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.\-]", str(v))[:4])

def update_check():
    errors = []
    for url in UPDATE_URLS:
        try:
            req = urllib.request.Request(url.strip(), headers={"User-Agent": "NookOS/" + VERSION})
            with urllib.request.urlopen(req, timeout=8) as r:
                info = json.loads(r.read())
            latest = str(info.get("version", ""))
            return {"ok": True, "current": VERSION, "latest": latest,
                    "update_available": ver_tuple(latest) > ver_tuple(VERSION),
                    "notes": info.get("notes", ""), "payload_url": info.get("payload_url", ""),
                    "sha256": info.get("sha256", ""), "source": url.strip()}
        except Exception as e:
            errors.append(f"{url.strip()}: {e}")
    return {"ok": False, "current": VERSION, "update_available": False,
            "error": "Could not reach the update site yet.", "detail": errors}

def update_apply(reboot=False):
    info = update_check()
    if not info.get("ok"):
        return info
    if not info["update_available"]:
        return {"ok": True, "message": "Nook is already up to date.", "current": VERSION}
    url = info.get("payload_url") or ""
    if not (url.startswith("https://") or url.startswith("http://127.0.0.1")):
        return {"ok": False, "error": "Update has no safe download address."}
    DATA.mkdir(parents=True, exist_ok=True)
    payload = DATA / "update-payload.tar.gz"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "NookOS/" + VERSION})
        with urllib.request.urlopen(req, timeout=120) as r, open(payload, "wb") as f:
            shutil.copyfileobj(r, f)
    except Exception as e:
        return {"ok": False, "error": f"Download failed: {e}"}
    want = (info.get("sha256") or "").lower()
    if want:
        got = hashlib.sha256(payload.read_bytes()).hexdigest()
        if got != want:
            payload.unlink(missing_ok=True)
            return {"ok": False, "error": "Update file did not match its checksum. Nothing changed."}
    stage = DATA / "update-stage"
    shutil.rmtree(stage, ignore_errors=True); stage.mkdir(parents=True)
    try:
        with tarfile.open(payload) as tf:
            for member in tf.getmembers():  # no absolute/traversal paths
                p = Path(member.name)
                if p.is_absolute() or ".." in p.parts:
                    raise ValueError("unsafe path in update")
            tf.extractall(stage)
    except Exception as e:
        return {"ok": False, "error": f"Update file is broken: {e}. Nothing changed."}
    src = stage / "nookos" if (stage / "nookos").exists() else stage
    if not (src / "shell" / "index.html").exists():
        return {"ok": False, "error": "Update is missing the dashboard. Nothing changed."}
    backup = DATA / ("backup-" + VERSION)
    shutil.rmtree(backup, ignore_errors=True); backup.mkdir(parents=True)
    for part in ("shell", "server", "scripts"):
        if (BASE / part).exists():
            shutil.copytree(BASE / part, backup / part)
    if (BASE / "VERSION").exists():
        shutil.copy2(BASE / "VERSION", backup / "VERSION")
    for part in ("shell", "server", "scripts"):
        if (src / part).exists():
            shutil.rmtree(BASE / part, ignore_errors=True)
            shutil.copytree(src / part, BASE / part)
    (BASE / "VERSION").write_text(info["latest"] + "\n")
    payload.unlink(missing_ok=True)
    result = {"ok": True, "message": f"Updated to {info['latest']}! Restarting Nook…",
              "version": info["latest"], "backup": str(backup)}
    if reboot:
        _run(["sudo", "-n", "/usr/bin/systemctl", "reboot"], timeout=10)
    else:
        _run(["sudo", "-n", "/usr/bin/systemctl", "restart", "nookos-kiosk"], timeout=10)
        _run(["sudo", "-n", "/usr/bin/systemctl", "restart", "nookos-server"], timeout=10)
    return result

def status():
    total, used, _ = shutil.disk_usage("/")
    cfg = load_config()
    return {
        "version": VERSION, "setup_done": bool(cfg.get("setup_done")),
        "kid_name": cfg.get("kid_name", ""), "bedtime_active": bedtime_active(cfg),
        "bedtime": cfg.get("bedtime"), "visitors": cfg.get("visitors", []),
        "storage_total_gb": round(total / 1e9, 1),
        "storage_used_gb": round(used / 1e9, 1),
        "storage_percent": round(used * 100 / total),
        "minecraft_installed": (BASE / "minecraft" / "server.jar").exists(),
        "minecraft_running": minecraft_running(),
        "ollama": ollama_up(), "apps": list_apps(),
        "site_name": cfg.get("site_name",""),
        "photos_count": len(list(PHOTOS_DIR.glob("*"))) if PHOTOS_DIR.exists() else 0,
        "files_count": len(list(FILES_DIR.glob("*"))) if FILES_DIR.exists() else 0,
    }

UPLOAD_PAGE = """<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Send a photo to Nook</title>
<body style="font-family:system-ui;background:#fffaf0;padding:28px;text-align:center">
<h1> Send a photo to Nook</h1><p>Pick a photo from this phone. It will appear
in AI Photos and the Website Builder.</p>
<input type=file accept="image/*" id=f style="font-size:18px">
<p id=m></p><script>
document.getElementById('f').onchange=function(){
 var file=this.files[0]; if(!file)return;
 var r=new FileReader();
 r.onload=function(){fetch('/api/photos/upload',{method:'POST',
  headers:{'Content-Type':'application/json'},
  body:JSON.stringify({name:file.name,data:r.result})})
  .then(function(x){return x.json()}).then(function(d){
   document.getElementById('m').textContent=d.ok?'Sent!  Check your Nook.':(d.error||'Try again');});};
 r.readAsDataURL(file);};</script></body>"""

def site_name_check(name):
    name = slugify(name)
    if len(name) < 3:
        return {"ok": False, "name": name, "error": "Pick a name with at least 3 letters."}
    if not kinder_ok(name.replace("-", " ")):
        return {"ok": False, "name": name, "error": KINDER}
    if name in ("nook", "admin", "www", "api", "updates", "help", "support", "lumino"):
        return {"ok": False, "name": name, "error": "That name is taken. Try another!"}
    # Local check only; the public registry at nook.luminoai.pro/s/<name>
    # is the final availability check when the site is published online.
    return {"ok": True, "name": name, "available": True,
            "address": f"nook.luminoai.pro/s/{name}",
            "note": "Final check happens when publishing online."}

def ai_site_html(prompt, kid, photos):
    imgs = "".join(f'<img src="{html.escape(u)}" style="max-width:90%;border-radius:20px;margin:10px">'
                   for u in photos[:6])
    if ollama_up():
        try:
            reply = ollama_generate(
                "Write a short fun kid website text (title line, then 3 short lines) about: "
                + prompt, timeout=90)
            lines = [html.escape(l.strip()) for l in reply.splitlines() if l.strip()][:4]
            if lines:
                body = f"<h1>{lines[0]}</h1>" + "".join(f"<p>{l}</p>" for l in lines[1:])
                return body + imgs, "ai"
        except Exception:
            pass
    topic = html.escape(prompt or "my favorite things")
    return (f"<h1>{html.escape(kid or 'My')}’s website </h1>"
            f"<p>Welcome! This page is about {topic}.</p>"
            "<p>I made it on my Nook, my own little corner of the internet.</p>"
            "<p>Thanks for visiting! </p>" + imgs), "template"

def make_photo_art(prompt):
    """On-device picture maker: draws a scene from the prompt, no cloud,
    no model download. Photoreal AI needs a large image model (not bundled)."""
    import hashlib, random
    p=str(prompt or "").strip()[:120]
    if not p: return {"ok":False,"error":"Tell me what picture to make, like: a dinosaur at sunset."}
    if not kinder_ok(p): return {"ok":False,"error":KINDER,"blocked":True}
    low=p.lower(); rnd=random.Random(hashlib.sha256(low.encode()).hexdigest())
    if any(w in low for w in ("night","space","star","moon","rocket","galaxy")):
        sky=("#0b1035","#27407a"); ground="#16264d"; night=True
    elif any(w in low for w in ("sunset","evening","orange")):
        sky=("#ff9a5a","#ffd29b"); ground="#7a4a63"; night=False
    elif any(w in low for w in ("snow","winter","ice")):
        sky=("#bfe3f5","#eef8ff"); ground="#ffffff"; night=False
    elif any(w in low for w in ("desert","sand")):
        sky=("#ffe3ae","#fff3d6"); ground="#e8b36a"; night=False
    elif any(w in low for w in ("ocean","sea","beach","water","fish","whale","shark")):
        sky=("#8fd8f2","#e6fbff"); ground="#1b7fa8"; night=False
    else:
        sky=("#8fd0f0","#eaf9ff"); ground="#58b368"; night=False
    parts=[f'<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="768" viewBox="0 0 1024 768">',
      f'<defs><linearGradient id="s" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{sky[0]}"/><stop offset="1" stop-color="{sky[1]}"/></linearGradient></defs>',
      '<rect width="1024" height="768" fill="url(#s)"/>']
    if night:
        for _ in range(90):
            parts.append(f'<circle cx="{rnd.randint(0,1024)}" cy="{rnd.randint(0,430)}" r="{rnd.choice([2,3,4])}" fill="#ffffff" opacity="0.9"/>')
        parts.append('<circle cx="850" cy="130" r="58" fill="#f7ead0"/><circle cx="828" cy="118" r="50" fill="'+sky[0]+'"/>')
    else:
        parts.append('<circle cx="850" cy="130" r="62" fill="#ffd94d"/><circle cx="850" cy="130" r="86" fill="#ffd94d" opacity="0.25"/>')
        for cx,cy in [(180,120),(430,90),(660,160)]:
            parts.append(f'<g fill="#ffffff" opacity="0.92"><ellipse cx="{cx}" cy="{cy}" rx="95" ry="34"/><ellipse cx="{cx+55}" cy="{cy-18}" rx="65" ry="30"/></g>')
    parts.append(f'<path d="M0 560 L240 380 L430 560 L640 400 L850 560 L1024 450 L1024 768 L0 768 Z" fill="{ground}" opacity="0.55"/>')
    parts.append(f'<rect y="600" width="1024" height="168" fill="{ground}"/>')
    if any(w in low for w in ("ocean","sea","beach","water","fish","whale","shark")):
        for i in range(7):
            y=630+i*18; parts.append(f'<path d="M0 {y} Q 128 {y-16} 256 {y} T 512 {y} T 768 {y} T 1024 {y}" stroke="#ffffff" stroke-width="5" fill="none" opacity="0.55"/>')
    for x in (90,190,820,920):
        parts.append(f'<rect x="{x-8}" y="520" width="16" height="90" fill="#7a4a2b"/><path d="M{x} 400 L{x+58} 545 L{x-58} 545 Z" fill="#1f7a4d"/>')
    if "rocket" in low or "space" in low:
        parts.append('<g><path d="M512 150 C575 250 575 400 545 500 L479 500 C449 400 449 250 512 150Z" fill="#f4f7fa"/><circle cx="512" cy="320" r="42" fill="#57b8e8" stroke="#243b42" stroke-width="8"/><path d="M479 470 L410 580 L485 545Z" fill="#ef6a5a"/><path d="M545 470 L614 580 L539 545Z" fill="#ef6a5a"/><path d="M480 505 L512 640 L544 505Z" fill="#ffb340"/></g>')
    elif "dinosaur" in low or "dino" in low or "dragon" in low:
        parts.append('<g fill="#2e9e62"><ellipse cx="500" cy="500" rx="190" ry="105"/><path d="M640 470 Q760 380 735 285 L680 300 Q690 390 590 430Z"/><circle cx="725" cy="292" r="42"/><path d="M330 480 Q190 520 120 610 L330 570Z"/><rect x="420" y="560" width="52" height="115" rx="20"/><rect x="560" y="560" width="52" height="115" rx="20"/></g><circle cx="738" cy="284" r="8" fill="#123"/>')
    elif "house" in low or "home" in low or "castle" in low:
        parts.append('<g><rect x="382" y="420" width="260" height="210" fill="#fff3df"/><path d="M350 430 L512 300 L674 430Z" fill="#ef6a5a"/><rect x="478" y="510" width="68" height="120" fill="#7a4a2b"/><rect x="410" y="465" width="52" height="52" fill="#57b8e8"/><rect x="562" y="465" width="52" height="52" fill="#57b8e8"/></g>')
    elif any(w in low for w in ("cat","dog","fox","bear","rabbit","bunny")):
        parts.append('<g fill="#f2a65a"><ellipse cx="512" cy="540" rx="150" ry="95"/><circle cx="650" cy="455" r="78"/><path d="M600 400 L585 320 L650 375Z"/><path d="M690 395 L725 320 L735 405Z"/><path d="M370 520 Q270 470 300 390 L390 480Z"/></g><circle cx="675" cy="450" r="9" fill="#123"/><circle cx="712" cy="478" r="10" fill="#123"/>')
    else:
        parts.append('<path d="M512 300 L565 455 L728 458 L598 555 L645 712 L512 618 L379 712 L426 555 L296 458 L459 455Z" fill="#ffd94d" stroke="#e8a93c" stroke-width="10" stroke-linejoin="round"/>')
    title=html.escape(p[:60])
    parts.append(f'<rect x="42" y="42" width="{min(880,90+len(title)*17)}" height="58" rx="29" fill="#ffffff" opacity="0.88"/><text x="72" y="80" font-family="sans-serif" font-size="30" fill="#243b42">{title}</text></svg>')
    PHOTOS_DIR.mkdir(parents=True,exist_ok=True)
    name=f"nook-picture-{int(time.time())}-{rnd.randint(1000,9999)}.svg"
    (PHOTOS_DIR/name).write_text("".join(parts))
    return {"ok":True,"photo":"/photos/"+name,"name":name,"made_on":"this Nook"}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def send_body(self, body, ctype="text/html; charset=utf-8", code=200, extra=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
    def send_json(self, obj, code=200):
        self.send_body(json.dumps(obj), "application/json", code)
    def parent_ok(self):
        cfg = load_config()
        if not cfg.get("pin_hash"):
            return True
        tok = self.headers.get("X-Nook-Parent", "")
        return TOKENS.get(tok, 0) > time.time()
    def need_parent(self):
        if self.parent_ok():
            return False
        self.send_json({"ok": False, "error": "Parent PIN needed.", "pin_needed": True}, 401)
        return True

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self.send_body(SHELL.read_bytes() if SHELL.exists() else b"NookOS shell missing")
        elif path == "/api/health":
            self.send_json({"ok": True, "version": VERSION})
        elif path == "/api/status":
            self.send_json(status())
        elif path == "/api/config":
            cfg = load_config()
            self.send_json({"setup_done": bool(cfg.get("setup_done")),
                            "kid_name": cfg.get("kid_name", ""),
                            "pin_set": bool(cfg.get("pin_hash")),
                            "bedtime": cfg.get("bedtime"), "visitors": cfg.get("visitors", []),
                            "version": VERSION})
        elif path == "/api/network":
            self.send_json(network_status())
        elif path == "/api/apps":
            self.send_json({"apps": list_apps()})
        elif path.startswith("/apps/"):
            slug = slugify(unquote(path[6:]))
            page = APPS_DIR / (slug + ".html")
            if page.exists():
                self.send_body(page.read_bytes(), extra={
                    "Content-Security-Policy": "sandbox allow-scripts; default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:"})
            else:
                self.send_body("App not found", code=404)
        elif path == "/api/install/status":
            f = DATA / "install-status.json"
            try: self.send_json(json.loads(f.read_text()))
            except Exception: self.send_json({"state": "idle", "percent": 0, "message": ""})
        elif path == "/api/photos":
            PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
            self.send_json({"photos": ["/photos/" + p.name for p in sorted(PHOTOS_DIR.iterdir())
                                        if p.is_file()]})
        elif path.startswith("/photos/"):
            name = Path(unquote(path[8:])).name
            f = PHOTOS_DIR / name
            if f.exists() and f.suffix.lower() in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
                ctype = {".png": "image/png", ".gif": "image/gif", ".webp": "image/webp"}.get(
                    f.suffix.lower(), "image/jpeg")
                self.send_body(f.read_bytes(), ctype)
            else:
                self.send_body("Not found", code=404)
        elif path == "/upload":
            self.send_body(UPLOAD_PAGE)
        elif path == "/api/site/name/check":
            from urllib.parse import parse_qs
            q = parse_qs(urlparse(self.path).query)
            self.send_json(site_name_check((q.get("name") or [""])[0]))
        elif path == "/api/files":
            FILES_DIR.mkdir(parents=True, exist_ok=True)
            files = [{"name": p.name, "size": p.stat().st_size}
                     for p in sorted(FILES_DIR.iterdir()) if p.is_file()]
            self.send_json({"files": files})
        elif path == "/api/site/preview":
            page = SITE_DIR / "index.html"
            if not page.exists():
                self.send_json({"ok": False, "error": "No website yet. Ask AI to make one!"})
            else:
                raw = page.read_text(errors="ignore")
                text = re.sub(r"<(script|style).*?</\1>", " ", raw, flags=re.S | re.I)
                text = html.unescape(re.sub(r"<[^>]+>", "\n", text))
                lines = [l.strip() for l in text.splitlines() if l.strip()]
                cfg = load_config()
                self.send_json({"ok": True, "title": lines[0] if lines else "My website",
                                "text": "\n".join(lines[:12]),
                                "address": "nook.local:8080/site"})
        elif path == "/api/update/check":
            self.send_json(update_check())
        elif path.startswith("/site") or path.startswith("/s/"):
            cfg = load_config()
            if path.startswith("/s/") and cfg.get("site_name") and \
                    slugify(unquote(path[3:].strip("/"))) != cfg["site_name"]:
                return self.send_body("That site does not live on this Nook.", code=404)
            page = SITE_DIR / "index.html"
            self.send_body(page.read_bytes() if page.exists()
                           else "<h1>My Nook site</h1><p>Nothing published yet.</p>")
        else:
            self.send_body("Not found", code=404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            data = {}
        path = urlparse(self.path).path
        cfg = load_config()
        if path == "/api/setup":
            pin = str(data.get("pin", ""))
            if not re.fullmatch(r"\d{4,8}", pin):
                return self.send_json({"ok": False, "error": "Parent PIN must be 4-8 numbers."})
            if not kinder_ok(data.get("kid_name", "")):
                return self.send_json({"ok": False, "error": KINDER})
            cfg["kid_name"] = str(data.get("kid_name", ""))[:30].strip()
            set_pin(cfg, pin)
            cfg["setup_done"] = True
            save_config(cfg)
            return self.send_json({"ok": True, "kid_name": cfg["kid_name"]})
        if path == "/api/parents/verify":
            if pin_ok(cfg, data.get("pin")):
                tok = secrets.token_hex(16)
                TOKENS[tok] = time.time() + 900
                return self.send_json({"ok": True, "token": tok})
            return self.send_json({"ok": False, "error": "That PIN is not right."}, 401)
        if path == "/api/parents/pin":
            if self.need_parent(): return
            pin = str(data.get("pin", ""))
            if not re.fullmatch(r"\d{4,8}", pin):
                return self.send_json({"ok": False, "error": "Parent PIN must be 4-8 numbers."})
            set_pin(cfg, pin); save_config(cfg)
            return self.send_json({"ok": True, "message": "Parent PIN saved."})
        if path == "/api/parents/bedtime":
            if self.need_parent(): return
            b = cfg.get("bedtime") or {}
            b["enabled"] = bool(data.get("enabled", b.get("enabled")))
            for k in ("time", "wake"):
                if re.fullmatch(r"\d{2}:\d{2}", str(data.get(k, ""))):
                    b[k] = data[k]
            cfg["bedtime"] = b; save_config(cfg)
            return self.send_json({"ok": True, "bedtime": b, "bedtime_active": bedtime_active(cfg)})
        if path == "/api/parents/visitors":
            if self.need_parent(): return
            name = str(data.get("name", ""))[:40].strip()
            if not kinder_ok(name):
                return self.send_json({"ok": False, "error": KINDER})
            visitors = cfg.get("visitors", [])
            if data.get("remove"):
                visitors = [v for v in visitors if v != name]
            elif name and name not in visitors:
                visitors.append(name)
            cfg["visitors"] = visitors; save_config(cfg)
            return self.send_json({"ok": True, "visitors": visitors})
        if path == "/api/settings":
            if self.need_parent(): return
            if "kid_name" in data:
                cfg["kid_name"] = str(data["kid_name"])[:30].strip()
            save_config(cfg)
            return self.send_json({"ok": True, "kid_name": cfg["kid_name"]})
        if path == "/api/system/restart":
            if self.need_parent(): return
            self.send_json({"ok": True, "message": "Restarting Nook…"})
            _run(["sudo", "-n", "/usr/bin/systemctl", "reboot"], timeout=10)
            return
        if path == "/api/update/apply":
            if self.need_parent(): return
            return self.send_json(update_apply(reboot=bool(data.get("reboot", True))))
        if path == "/api/photos/generate":
            return self.send_json(make_photo_art(data.get("prompt", "")))
        if path == "/api/photos/upload":
            raw = str(data.get("data", ""))
            m = re.match(r"data:image/(jpeg|png|gif|webp);base64,(.+)", raw, re.S)
            if not m:
                return self.send_json({"ok": False, "error": "Pick a photo file (JPG or PNG)."})
            try:
                blob = base64.b64decode(m.group(2), validate=True)
            except Exception:
                return self.send_json({"ok": False, "error": "That photo did not come through. Try again."})
            if len(blob) > 8_000_000:
                return self.send_json({"ok": False, "error": "Photo is too big (8 MB max)."})
            magic = {b"\xff\xd8": "jpg", b"\x89PNG": "png", b"GIF8": "gif", b"RIFF": "webp"}
            ext = next((e for k, e in magic.items() if blob.startswith(k)), None)
            if not ext:
                return self.send_json({"ok": False, "error": "That does not look like a photo."})
            PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
            name = f"photo-{int(time.time())}.{ext}"
            (PHOTOS_DIR / name).write_bytes(blob)
            return self.send_json({"ok": True, "photo": "/photos/" + name})
        if path == "/api/site/name":
            check = site_name_check(data.get("name", ""))
            if not check["ok"]:
                return self.send_json(check)
            cfg["site_name"] = check["name"]; save_config(cfg)
            return self.send_json(dict(check, ok=True))
        if path == "/api/site/ai":
            prompt = str(data.get("prompt", ""))[:500].strip()
            if not kinder_ok(prompt):
                return self.send_json({"ok": False, "error": KINDER})
            PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
            photos = ["/photos/" + p.name for p in sorted(PHOTOS_DIR.iterdir()) if p.is_file()]
            body, made = ai_site_html(prompt, cfg.get("kid_name", ""), photos)
            SITE_DIR.mkdir(parents=True, exist_ok=True)
            (SITE_DIR / "index.html").write_text(
                "<!doctype html><meta charset=utf-8><title>My Nook site</title>"
                "<body style='font-family:ui-rounded,system-ui;background:#fff8ec;"
                "padding:40px;text-align:center;color:#243b42'>" + body + "</body>")
            return self.send_json({"ok": True, "made_by": made,
                "address": ("nook.luminoai.pro/s/" + cfg["site_name"]) if cfg.get("site_name") else "/site/"})
        if path == "/api/minecraft":
            return self.send_json(minecraft_control(data.get("action")))
        if path == "/api/network/connect":
            return self.send_json(network_connect(data.get("ssid"), data.get("password")))
        if path == "/api/network/rescan":
            _run(["sudo", "-n", "/usr/bin/nmcli", "device", "wifi", "rescan"], timeout=20)
            return self.send_json(network_status())
        if path == "/api/site":
            if not kinder_ok(data.get("text", "")):
                return self.send_json({"ok": False, "error": KINDER})
            text = html.escape(str(data.get("text", ""))[:5000])
            title = html.escape(cfg.get("kid_name") or "My")
            SITE_DIR.mkdir(parents=True, exist_ok=True)
            (SITE_DIR / "index.html").write_text(
                "<!doctype html><meta charset=utf-8><title>My Nook site</title>"
                "<body style='font-family:system-ui;background:#fff8ec;padding:40px'>"
                f"<h1>{title}'s Nook site</h1><p>{text}</p></body>")
            return self.send_json({"ok": True})
        if path == "/api/files/create":
            name = re.sub(r"[^A-Za-z0-9 _.\-]", "", str(data.get("name", "note")))[:60].strip() or "note"
            if not name.endswith(".txt"):
                name += ".txt"
            FILES_DIR.mkdir(parents=True, exist_ok=True)
            (FILES_DIR / name).write_text(str(data.get("text", ""))[:20000])
            return self.send_json({"ok": True, "name": name})
        if path in ("/api/files/delete", "/api/photos/delete"):
            folder = FILES_DIR if path.startswith("/api/files") else PHOTOS_DIR
            name = Path(str(data.get("name", ""))).name
            target = folder / name
            if not name or not target.is_file() or target.parent != folder:
                return self.send_json({"ok": False, "error": "That file is already gone."})
            target.unlink()
            return self.send_json({"ok": True, "deleted": name})
        if path == "/api/apps/create":
            if not kinder_ok(data.get("prompt", ""), data.get("name", "")):
                return self.send_json({"ok": False, "error": KINDER})
            return self.send_json(create_app(data.get("prompt"), data.get("name", "")))
        if path == "/api/apps/delete":
            slug = slugify(data.get("slug", ""))
            for ext in (".json", ".html"):
                (APPS_DIR / (slug + ext)).unlink(missing_ok=True)
            return self.send_json({"ok": True, "apps": list_apps()})
        if path == "/api/ai":
            prompt = str(data.get("prompt", ""))[:1000].strip()
            if not kinder_ok(prompt):
                return self.send_json({"reply": KINDER, "blocked": True})
            if not prompt:
                return self.send_json({"reply": "Ask me something, or say “make me a game about…”!"})
            if re.search(r"\b(make|build|create)\b.*\b(app|game)\b", prompt, re.I):
                r = create_app(prompt)
                if r.get("ok"):
                    return self.send_json({"reply": f"I made you a new app: {r['app']['name']}! "
                        "It is on your home screen now. Tap it to play. ", "app": r["app"]})
            if re.fullmatch(r"(hi|hello|hey|hiya)[!. ]*", prompt, re.I):
                return self.send_json({"reply": "Hi! Ask me something, or say "
                    "\u201cmake me a dinosaur game\u201d and I will build it."})
            if ollama_up():
                try:
                    reply = dedupe_reply(ollama_generate(
                        "You are Nook Helper, a friendly helper for a kid. "
                        "Keep it short and safe. No emoji.\n\n" + prompt))
                    if reply and not _repeated(reply):
                        return self.send_json({"reply": reply})
                except Exception:
                    pass
            return self.send_json({"reply": offline_reply(prompt)})
        self.send_body("Not found", code=404)

if __name__ == "__main__":
    DATA.mkdir(parents=True, exist_ok=True)
    APPS_DIR.mkdir(parents=True, exist_ok=True)
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        SITE_DIR.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    print(f"NookOS {VERSION} shell on http://0.0.0.0:{PORT}")
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
