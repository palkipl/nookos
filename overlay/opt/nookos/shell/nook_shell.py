#!/usr/bin/env python3
"""NookOS native shell (GTK4). No browser anywhere: this app draws the
dashboard itself and talks to the local Nook server APIs on :8080.
Custom AI apps are HTML by design, so their *view* is the one panel that
cannot render natively yet; everything else here is native."""
import json, os, threading, urllib.request

API = os.environ.get("NOOK_API", "http://127.0.0.1:8080")
TOKEN = {"parent": ""}

def api(path, data=None, timeout=30):
    req = urllib.request.Request(API + path,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Content-Type": "application/json",
                 "X-Nook-Parent": TOKEN["parent"]})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")

def api_async(path, data, done):
    def run():
        try:
            result = api(path, data)
        except Exception as e:
            result = {"ok": False, "error": str(e)}
        GLib.idle_add(done, result)
    threading.Thread(target=run, daemon=True).start()

try:
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk, GLib, Gdk
    HAVE_GTK = True
except Exception:
    HAVE_GTK = False

CSS = b"""
window { background: #fffaf0; color: #243b42; font-family: sans-serif; }
.tile { border-radius: 26px; padding: 26px 18px; font-size: 21px; font-weight: 700;
        border: none; box-shadow: 0 6px 16px rgba(90,80,50,.15); }
.tile:hover { filter: brightness(1.04); }
.t-green{background:#dff3d8}.t-blue{background:#dcecfb}.t-yellow{background:#fdeec3}
.t-pink{background:#fde0ec}.t-purple{background:#e7defc}.t-mint{background:#d9f2ec}
.big { font-size: 44px; font-weight: 800; }
.sub { color: #5b737c; font-size: 17px; }
.card { background: white; border-radius: 24px; padding: 20px;
        box-shadow: 0 8px 20px rgba(90,80,50,.12); }
button.action { background: #0d7a7d; color: white; border-radius: 999px;
  padding: 18px 30px; font-size: 20px; min-height: 56px; font-weight: 700; border: none; }
button.alt { background: white; color: #243b42; border-radius: 999px;
  padding: 18px 30px; font-size: 20px; min-height: 56px; font-weight: 700; border: none;
  box-shadow: 0 4px 12px rgba(90,80,50,.16); }
entry { font-size: 20px; padding: 16px 18px; min-height: 56px; border-radius: 16px; }
.dock { background: white; padding: 10px 22px; box-shadow: 0 -6px 18px rgba(90,80,50,.14); }
.dock button { border-radius: 16px; font-size: 15px; min-height: 64px; min-width: 76px; font-weight: 700; padding: 8px 14px; border: none; background: transparent; }
.dock button:hover { background: #eef6f5; }
.tile label { font-size: 21px; font-weight: 700; }
"""

if HAVE_GTK:
    class Nook(Gtk.Application):
        def __init__(self):
            super().__init__(application_id="pro.luminoai.nook.shell")
            self.status = {}
        def do_activate(self):
            provider = Gtk.CssProvider(); provider.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self.win = Gtk.ApplicationWindow(application=self, title="NookOS")
            self.win.fullscreen()
            self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
            self.stack.set_vexpand(True)
            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            root.append(self.stack)
            root.append(self.build_dock())  # dock is outside the stack: always visible
            self.win.set_child(root)
            self.build_waking(); self.build_home(); self.build_setup()
            self.build_simple_panels()
            self.win.present()
            self.stack.set_visible_child_name("waking")
            self.poll_ready()
        # ---------- helpers ----------
        def icon(self, name, size=28):
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "icons", name + ".svg")
            img = Gtk.Image.new_from_file(path)
            img.set_pixel_size(size)
            return img
        def build_dock(self):
            dock = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
            dock.add_css_class("dock")
            dock.set_hexpand(True)
            for icon, label, target in [
                    ("home", "Home", "home"), ("apps", "My Apps", "apps"),
                    ("chat", "AI Helper", "ai"),
                    ("camera", "Photos", "photos"), ("wifi", "Network", "network"),
                    ("shield", "Parents", "parents"), ("gear", "Settings", "settings")]:
                inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2,
                                halign=Gtk.Align.CENTER)
                inner.append(self.icon(icon, 30))
                inner.append(Gtk.Label(label=label))
                b = Gtk.Button(child=inner)
                b.connect("clicked", lambda *_, t=target: self.open_panel(t))
                dock.append(b)
            return dock
        def page(self, name, title=None):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14,
                          margin_top=26, margin_bottom=26, margin_start=34, margin_end=34)
            scroll = Gtk.ScrolledWindow(child=box, vexpand=True)
            if title:
                row = Gtk.Box(spacing=14)
                back = Gtk.Button(label="‹ Home"); back.add_css_class("alt")
                back.connect("clicked", lambda *_: self.go("home"))
                row.append(back)
                lab = Gtk.Label(label=title, xalign=0); lab.add_css_class("big")
                row.append(lab); box.append(row)
            self.stack.add_named(scroll, name)
            return box
        def go(self, name):
            if (self.status and not self.status.get("setup_done")
                    and name not in ("setup", "waking")):
                name = "setup"
            if getattr(self, "ai_in", None) is not None and name != "ai":
                self.ai_in.set_text("")
            self.stack.set_visible_child_name(name)
            if name == "home": self.refresh_home()
        def label(self, text, cls="sub", wrap=True):
            lab = Gtk.Label(label=text, xalign=0, wrap=wrap)
            if cls: lab.add_css_class(cls)
            return lab
        def entry(self, placeholder, password=False):
            e = Gtk.Entry(placeholder_text=placeholder)
            if password: e.set_visibility(False)
            return e
        def btn(self, text, cb, cls="action"):
            b = Gtk.Button(label=text); b.add_css_class(cls)
            b.connect("clicked", lambda *_: cb()); return b
        def card(self, parent):
            c = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            c.add_css_class("card"); parent.append(c); return c
        # ---------- waking / recovery ----------
        def build_waking(self):
            box = self.page("waking")
            box.set_valign(Gtk.Align.CENTER)
            face = self.icon("home", 110); face.set_halign(Gtk.Align.CENTER)
            box.append(face)
            t = Gtk.Label(label="Nook is waking up…"); t.add_css_class("big"); box.append(t)
            box.append(self.label("Hang tight, this usually takes a few seconds."))
        def poll_ready(self):
            def done(r):
                if r.get("ok"):
                    api_async("/api/status", None, self.got_status)
                else:
                    GLib.timeout_add(2000, lambda: self.poll_ready() or False)
            api_async("/api/health", None, done)
        def got_status(self, s):
            self.status = s if isinstance(s, dict) else {}
            self.refresh_home()
            self.go("setup"if not self.status.get("setup_done") else "home")
        # ---------- home ----------
        def build_home(self):
            box = self.page("home")
            self.hello = Gtk.Label(label="Hi there! ", xalign=0); self.hello.add_css_class("big")
            box.append(self.hello)
            self.home_sub = self.label("Your home server is on and ready."); box.append(self.home_sub)
            grid = Gtk.Grid(column_spacing=16, row_spacing=16, vexpand=True)
            tiles = [("Minecraft World", "cube", "t-green", "minecraft"),
                     ("Website", "globe", "t-blue", "website"),
                     ("My Apps", "apps", "t-yellow", "apps"),
                     ("AI Photos", "image", "t-pink", "photos"),
                     ("AI Helper", "sparkle", "t-purple", "ai"),
                     ("Network", "wifi", "t-mint", "network")]
            for i, (text, icon, cls, target) in enumerate(tiles):
                inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                                halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
                inner.append(self.icon(icon, 56))
                inner.append(Gtk.Label(label=text))
                b = Gtk.Button(child=inner); b.add_css_class("tile"); b.add_css_class(cls)
                b.set_hexpand(True); b.set_vexpand(True)
                b.connect("clicked", lambda *_, t=target: self.open_panel(t))
                grid.attach(b, i % 3, i // 3, 1, 1)
            box.append(grid)
            self.storage = self.label(""); box.append(self.storage)
        def refresh_home(self):
            s = self.status
            name = s.get("kid_name") or ""
            self.hello.set_label(f"Hi {name}! "if name else "Hi there! ")
            if s.get("storage_total_gb"):
                free = round(s["storage_total_gb"] - s.get("storage_used_gb", 0))
                self.storage.set_label(f"{free} GB free of {s['storage_total_gb']:.0f} GB   •   NookOS {s.get('version','')}")
        def open_panel(self, name):
            self.go(name)
            loader = getattr(self, "load_"+ name, None)
            if loader: loader()
        # ---------- setup ----------
        def build_setup(self):
            box = self.page("setup")
            t = Gtk.Label(label="Welcome to Nook!", xalign=0); t.add_css_class("big"); box.append(t)
            self.setup_dots = Gtk.Label(label="● ○ ○ ○"); box.append(self.setup_dots)
            self.setup_pages = []
            steps = []
            c = self.card(box); steps.append(c)
            c.append(self.label("Your own little corner of the internet.\nLet's set it up together — it takes one minute."))
            c.append(self.btn("Start ›", lambda: self.setup_step(1)))
            c = self.card(box); steps.append(c)
            c.append(self.label("Who is this Nook for?"))
            self.su_name = self.entry("Kid's name"); c.append(self.su_name)
            c.append(self.btn("Next ›", lambda: self.setup_step(2)))
            c = self.card(box); steps.append(c)
            c.append(self.label("‍‍ Grown-ups: choose a parent PIN (4-8 numbers)."))
            self.su_pin = self.entry("Parent PIN", True); c.append(self.su_pin)
            self.su_pin2 = self.entry("Type it again", True); c.append(self.su_pin2)
            self.su_msg = self.label(""); c.append(self.su_msg)
            c.append(self.btn("Next ›", self.setup_pin_next))
            c = self.card(box); steps.append(c)
            c.append(self.label("Wi-Fi: plugged in with a cable? You're already connected.\nOr tap Network after this — you can skip for now."))
            self.su_msg2 = self.label(""); c.append(self.su_msg2)
            c.append(self.btn("Finish setup", self.finish_setup))
            self.setup_pages = steps
            self.setup_step(0)
        def setup_step(self, n):
            for i, c in enumerate(self.setup_pages):
                c.set_visible(i == n)
            self.setup_dots.set_label("".join("●"if i <= n else "○"for i in range(4)))
        def setup_pin_next(self):
            p, p2 = self.su_pin.get_text(), self.su_pin2.get_text()
            if not (p.isdigit() and 4 <= len(p) <= 8):
                self.su_msg.set_label("PIN must be 4-8 numbers."); return
            if p != p2:
                self.su_msg.set_label("PINs do not match."); return
            self.setup_step(3)
        def finish_setup(self):
            def done(r):
                if r.get("ok"):
                    api_async("/api/status", None, self.got_status)
                else:
                    self.su_msg2.set_label(r.get("error", "Try again"))
            api_async("/api/setup", {"kid_name": self.su_name.get_text().strip(),
                                     "pin": self.su_pin.get_text()}, done)
        # ---------- panels ----------
        def build_simple_panels(self):
            # Minecraft
            box = self.page("minecraft", "Minecraft World"); c = self.card(box)
            self.mc_msg = self.label(""); c.append(self.mc_msg)
            self.mc_bar = Gtk.ProgressBar(); self.mc_bar.set_show_text(True); c.append(self.mc_bar)
            c.append(self.btn("Start my world", lambda: self.mc("start")))
            c.append(self.btn("Stop and save", lambda: self.mc("stop"), "alt"))
            # Website
            box = self.page("website", "Website"); c = self.card(box)
            c.append(self.label("Ask AI to make your website, or write it yourself."))
            self.site_prompt = self.entry("Make my website about…"); c.append(self.site_prompt)
            self.site_msg = self.label(""); c.append(self.site_msg)
            c.append(self.btn("AI, make my website", self.ai_site))
            self.site_name_e = self.entry("Site name (nook.luminoai.pro/s/…)"); c.append(self.site_name_e)
            c.append(self.btn("Save site name", self.save_site_name, "alt"))
            c.append(self.btn("See my website", self.preview_site))
            self.site_preview = self.label(""); c.append(self.site_preview)
            # Photos
            box = self.page("photos", "AI Photos"); c = self.card(box)
            c.append(self.label("Make a picture right here on your Nook, or send photos from a phone: nook.local:8080/upload"))
            self.photo_prompt = self.entry("Make a picture of... (a dinosaur at sunset)"); c.append(self.photo_prompt)
            c.append(self.btn("Create picture on Nook", self.create_photo))
            self.photo_msg = self.label(""); c.append(self.photo_msg)
            self.photo_preview = Gtk.Picture(); self.photo_preview.set_size_request(520, 300); c.append(self.photo_preview)
            self.photos_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); c.append(self.photos_list)
            # AI helper
            box = self.page("ai", "AI Helper"); c = self.card(box)
            self.ai_out = self.label("Ask me something, or say “make me a game about…”!"); c.append(self.ai_out)
            self.ai_in = self.entry("Ask Nook…"); c.append(self.ai_in)
            c.append(self.btn("Ask ", self.ask_ai))
            # Apps
            box = self.page("apps", "My Apps"); c = self.card(box)
            self.app_prompt = self.entry("Make me a game about…"); c.append(self.app_prompt)
            self.apps_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); c.append(self.apps_list)
            self.apps_msg = self.label(""); c.append(self.apps_msg)
            c.append(self.btn("Create my app", self.create_app))
            # Play panel (native, no browser)
            box = self.page("play", "Play"); c = self.card(box)
            self.play_title = self.label(""); c.append(self.play_title)
            self.play_score = self.label("Score: 0"); c.append(self.play_score)
            self.play_msg = self.label("Tap the star!"); c.append(self.play_msg)
            star = Gtk.Button(child=self.icon("sparkle", 140)); star.add_css_class("tile")
            star.connect("clicked", lambda *_: self.tap_star()); c.append(star)
            c.append(self.btn("Back to My Apps", lambda: self.open_panel("apps"), "alt"))
            # Network
            box = self.page("network", "Network"); c = self.card(box)
            self.net_msg = self.label("Checking…"); c.append(self.net_msg)
            self.wifi_ssid = self.entry("Wi-Fi name"); c.append(self.wifi_ssid)
            self.wifi_pass = self.entry("Wi-Fi password", True); c.append(self.wifi_pass)
            c.append(self.btn("Connect", self.connect_wifi))
            c.append(self.btn("Look again", lambda: self.load_network(), "alt"))
            # Parents
            box = self.page("parents", "Parents"); c = self.card(box)
            self.pin_in = self.entry("Parent PIN", True); c.append(self.pin_in)
            self.parents_msg = self.label(""); c.append(self.parents_msg)
            c.append(self.btn("Unlock", self.verify_pin))
            self.parents_body = self.card(box); self.parents_body.set_visible(False)
            pb = self.parents_body
            pb.append(self.label("Bedtime (HH:MM)"))
            self.bed_time = self.entry("20:00"); pb.append(self.bed_time)
            self.bed_wake = self.entry("07:00"); pb.append(self.bed_wake)
            pb.append(self.btn("Bedtime on", lambda: self.save_bedtime(True)))
            pb.append(self.btn("Bedtime off", lambda: self.save_bedtime(False), "alt"))
            pb.append(self.label("Approved visitors"))
            self.visitors_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); pb.append(self.visitors_box)
            self.parents_body_msg = self.label(""); pb.append(self.parents_body_msg)
            self.visitor_in = self.entry("Visitor name"); pb.append(self.visitor_in)
            pb.append(self.btn("Approve visitor", self.add_visitor))
            pb.append(self.label("Change parent PIN"))
            self.pin_new = self.entry("New PIN (4-8 numbers)", True); pb.append(self.pin_new)
            pb.append(self.btn("Save PIN", self.change_pin))
            # Settings
            box = self.page("settings", "Settings"); c = self.card(box)
            self.about = self.label(""); c.append(self.about)
            self.set_name = self.entry("Kid name"); c.append(self.set_name)
            self.set_msg = self.label(""); c.append(self.set_msg)
            c.append(self.btn("Save name", self.save_settings))
            c.append(self.btn("Wi-Fi setup", lambda: self.open_panel("network"), "alt"))
            self.update_spinner = Gtk.Spinner(); c.append(self.update_spinner)
            c.append(self.btn("Check for updates", self.check_update, "alt"))
            c.append(self.label("Nook also checks GitHub by itself every day and updates in the background."))
            c.append(self.btn("Restart Nook (parent PIN)", self.restart_nook))
        def clear_box(self, box):
            child = box.get_first_child()
            while child:
                nxt = child.get_next_sibling(); box.remove(child); child = nxt
        def delete_row(self, box, text, endpoint, payload, reload_fn):
            row = Gtk.Box(spacing=10)
            lab = self.label(text); lab.set_hexpand(True); row.append(lab)
            b = Gtk.Button(label="Delete"); b.add_css_class("alt")
            state = {"armed": False}
            def clicked(*_):
                if not state["armed"]:
                    state["armed"] = True; b.set_label("Sure? Delete")
                    GLib.timeout_add(4000, lambda: (b.set_label("Delete"),
                        state.update(armed=False), False)[2])
                    return
                b.set_label("Deleting...")
                api_async(endpoint, payload, lambda r: reload_fn())
            b.connect("clicked", clicked)
            row.append(b); box.append(row)
        # loaders / actions
        def load_minecraft(self):
            s = self.status
            self.mc_msg.set_label("Your world is running! Join nook.local:25565"if s.get("minecraft_running")
                else "Minecraft is ready to start."if s.get("minecraft_installed")
                else "Tap Start and Nook will set up Minecraft all by itself.")
        def mc(self, action):
            self.mc_msg.set_label("Working...")
            def done(r):
                if r.get("installing"):
                    self.mc_msg.set_label(r.get("message", "Nook is setting up Minecraft..."))
                    GLib.timeout_add(1500, self.poll_install)
                else:
                    self.mc_msg.set_label("Your world is running! Join nook.local:25565" if r.get("running")
                        else "Done!" if r.get("ok") else r.get("error", "Try again"))
            api_async("/api/minecraft", {"action": action}, done)
        def poll_install(self):
            def done(r):
                self.mc_bar.set_fraction(max(0, min(100, r.get("percent", 0))) / 100)
                self.mc_bar.set_text(str(r.get("percent", 0)) + "%")
                self.mc_msg.set_label(r.get("message", "Setting up..."))
                if r.get("state") == "installing":
                    GLib.timeout_add(1500, self.poll_install)
                elif r.get("state") == "done":
                    self.mc_msg.set_label("Your world is starting! Join nook.local:25565")
            api_async("/api/install/status", None, done)
            return False
        def ai_site(self):
            self.site_msg.set_label("Making your website...")
            def done(r):
                if r.get("ok"):
                    self.site_prompt.set_text("")
                    self.site_msg.set_label("Published! Tap See my website.")
                    self.preview_site()
                else:
                    if r.get("blocked"): self.site_prompt.set_text("")
                    self.site_msg.set_label(r.get("error", "Try again"))
            api_async("/api/site/ai", {"prompt": self.site_prompt.get_text()}, done)
        def preview_site(self):
            def done(r):
                self.site_preview.set_label((r.get("text", "") + "\n\nFriends on your Wi-Fi: " + r.get("address", ""))
                    if r.get("ok") else r.get("error", "No website yet."))
            api_async("/api/site/preview", None, done)
        def save_site_name(self):
            api_async("/api/site/name", {"name": self.site_name_e.get_text()},
                      lambda r: self.site_msg.set_label("Your address: "+ r.get("address", "") if r.get("ok") else r.get("error", "Try again")))
        def load_photos(self):
            def done(r):
                self.clear_box(self.photos_list)
                photos = r.get("photos", [])
                if not photos:
                    self.photos_list.append(self.label("No photos yet - send one from a phone!"))
                for p in photos:
                    name = p.rsplit("/", 1)[-1]
                    self.delete_row(self.photos_list, name, "/api/photos/delete",
                                    {"name": name}, self.load_photos)
            api_async("/api/photos", None, done)
        def create_photo(self):
            self.photo_msg.set_label("Drawing on your Nook...")
            def done(r):
                if r.get("ok"):
                    self.photo_msg.set_label("Made on this Nook: " + r.get("name", ""))
                    self.photo_preview.set_filename("/opt/nookos/data/photos/" + r.get("name", ""))
                    self.load_photos()
                else:
                    if r.get("blocked"): self.photo_prompt.set_text("")
                    self.photo_msg.set_label(r.get("error", "Try again"))
            api_async("/api/photos/generate", {"prompt": self.photo_prompt.get_text()}, done)
        def ask_ai(self):
            text = self.ai_in.get_text()
            self.ai_in.set_text("")  # clear the box, including any blocked word
            self.ai_out.set_label("Thinking...")
            def done(r):
                if r.get("blocked"): self.ai_in.set_text("")
                self.ai_out.set_label(r.get("reply", "Try again"))
            api_async("/api/ai", {"prompt": text}, done)
        def load_apps(self):
            def done(r):
                self.clear_box(self.apps_list)
                apps = r.get("apps", [])
                if not apps:
                    self.apps_list.append(self.label("No apps yet. Ask AI to make one!"))
                for a in apps:
                    row = Gtk.Box(spacing=10)
                    play = Gtk.Button(label="Play  " + a["name"]); play.add_css_class("action")
                    play.set_hexpand(True)
                    play.connect("clicked", lambda *_, n=a["name"]: self.play_app(n))
                    row.append(play); self.apps_list.append(row)
                    self.delete_row(self.apps_list, a["name"], "/api/apps/delete",
                                    {"slug": a["slug"]}, self.load_apps)
            api_async("/api/apps", None, done)
        def play_app(self, name):
            self.play_name = name; self.score = 0
            self.play_title.set_label(name)
            self.play_score.set_label("Score: 0")
            self.play_msg.set_label("Tap the star!")
            self.go("play")
        def tap_star(self):
            self.score = getattr(self, "score", 0) + 1
            msgs = ["Great!", "You got it!", "Wow!", "Keep going!", "Super!"]
            self.play_score.set_label(f"Score: {self.score}")
            self.play_msg.set_label(msgs[self.score % len(msgs)])
        def create_app(self):
            self.apps_msg.set_label("Creating...")
            def done(r):
                if r.get("ok"):
                    self.app_prompt.set_text("")
                    self.apps_msg.set_label(("You already have " if r.get("already") else "Made ")
                        + r["app"]["name"] + "! Tap Play.")
                    self.load_apps()
                else:
                    if r.get("blocked"): self.app_prompt.set_text("")
                    self.apps_msg.set_label(r.get("error", "Try again"))
            api_async("/api/apps/create", {"prompt": self.app_prompt.get_text()}, done)
        def load_network(self):
            def done(r):
                if not r.get("available"):
                    self.net_msg.set_label("You are connected by cable. That just works - nothing to do!"); return
                lines = [("Connected: "+ d["connection"] + ""+ d.get("ip", ""))
                         for d in r.get("devices", []) if d["state"].startswith("connected")]
                lines += [""+ w["ssid"] + f"({w['signal']}%)"for w in r.get("wifi", [])[:10]]
                self.net_msg.set_label("\n".join(lines) or "No Wi-Fi networks found yet. If a cable is plugged in, you are already online.")
            api_async("/api/network", None, done)
        def connect_wifi(self):
            self.net_msg.set_label("Connecting…")
            api_async("/api/network/connect",
                      {"ssid": self.wifi_ssid.get_text(), "password": self.wifi_pass.get_text()},
                      lambda r: self.net_msg.set_label(r.get("message", "Connected! ") if r.get("ok") else r.get("error", "Try again")))
        def verify_pin(self):
            def done(r):
                if r.get("ok"):
                    TOKEN["parent"] = r["token"]
                    self.parents_body.set_visible(True)
                    self.parents_msg.set_label("Unlocked ")
                    self.pin_in.set_text("")
                    self.show_visitors(self.status.get("visitors", []))
                else:
                    self.parents_msg.set_label(r.get("error", "That PIN is not right."))
            api_async("/api/parents/verify", {"pin": self.pin_in.get_text()}, done)
        def save_bedtime(self, on):
            api_async("/api/parents/bedtime", {"enabled": on, "time": self.bed_time.get_text() or "20:00",
                      "wake": self.bed_wake.get_text() or "07:00"},
                      lambda r: self.parents_body_msg.set_label("Bedtime saved." if r.get("ok") else "Unlock with PIN first."))
        def show_visitors(self, visitors):
            self.clear_box(self.visitors_box)
            if not visitors:
                self.visitors_box.append(self.label("No visitors yet."))
            for v in visitors:
                row = Gtk.Box(spacing=10)
                lab = self.label(v); lab.set_hexpand(True); row.append(lab)
                b = Gtk.Button(label="Remove"); b.add_css_class("alt")
                b.connect("clicked", lambda *_, n=v: api_async("/api/parents/visitors",
                    {"name": n, "remove": True},
                    lambda r: self.show_visitors(r.get("visitors", []))))
                row.append(b); self.visitors_box.append(row)
        def add_visitor(self):
            def done(r):
                self.visitor_in.set_text("")
                if r.get("ok"):
                    self.show_visitors(r.get("visitors", []))
                    self.parents_body_msg.set_label("Visitor approved.")
                else:
                    self.parents_body_msg.set_label(r.get("error", "Try again"))
            api_async("/api/parents/visitors", {"name": self.visitor_in.get_text()}, done)
        def change_pin(self):
            api_async("/api/parents/pin", {"pin": self.pin_new.get_text()},
                      lambda r: (self.pin_new.set_text(""), self.parents_body_msg.set_label(r.get("message", "PIN saved.") if r.get("ok") else r.get("error", "Try again"))))
        def load_settings(self):
            s = self.status
            self.about.set_label(f"NookOS {s.get('version','')} • {s.get('storage_used_gb','?')} GB used of {s.get('storage_total_gb','?')} GB")
            self.set_name.set_text(s.get("kid_name", ""))
        def save_settings(self):
            api_async("/api/settings", {"kid_name": self.set_name.get_text()},
                      lambda r: self.set_msg.set_label("Saved! "if r.get("ok") else "Unlock Parents with PIN first."))
        def check_update(self):
            self.set_msg.set_label("Checking for updates...")
            self.update_spinner.start()
            def done(r):
                self.update_spinner.stop()
                if r.get("update_available"):
                    self.set_msg.set_label(f"Update {r.get('latest')} found. Nook is installing it by itself...")
                    api_async("/api/update/apply", {}, lambda r2: self.set_msg.set_label(
                        "Updated! Nook will restart its screen." if r2.get("ok") else "Update will try again by itself tonight."))
                elif r.get("ok"):
                    self.set_msg.set_label("Nook is up to date.")
                else:
                    self.set_msg.set_label("Could not reach GitHub yet. Nook will keep trying by itself.")
            api_async("/api/update/check", None, done)
        def restart_nook(self):
            api_async("/api/system/restart", {},
                      lambda r: self.set_msg.set_label("Restarting…"if r.get("ok") else "Unlock Parents with PIN first."))

def main():
    if not HAVE_GTK:
        raise SystemExit("GTK4 (python3-gi, gir1.2-gtk-4.0) is not installed")
    Nook().run()

if __name__ == "__main__":
    main()
