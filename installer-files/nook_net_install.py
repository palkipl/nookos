#!/usr/bin/env python3
"""NookOS net installer — runs as an autoinstall early-command in the
Jetson live installer environment, before NVIDIA's preseed.sh.

Flow (plain words on screen, no code/terminal text for the user):
  1. Find the NVMe SSD inside the Jetson, show it, warn it will be erased.
  2. Internet: cable if one is plugged in, otherwise Wi-Fi — scan,
     pick your network from a list, type its password on the Jetson.
     Get an address (DHCP) either way.
  3. Download the prebuilt NookOS system (whole-os.json parts),
     big percentage bar, verify every part (sha256).
  4. Copy it onto the SSD's existing APP + EFI partitions only
     (whole-OS copy mode, stub13; no subiquity autoinstall),
     fix startup IDs, restart into NookOS.
Never targets the USB stick: install target is the NVMe only, and we
refuse to continue if no NVMe is found.
"""
import binascii, email.utils, hashlib, json, os, re, socket, ssl, struct, subprocess, sys, time, urllib.request, uuid

MANIFEST_URL = "https://raw.githubusercontent.com/palkipl/nookos/main/installer.json"
WHOLE_OS_URL = "https://raw.githubusercontent.com/palkipl/nookos/main/whole-os.json"
STUB_URL = "https://raw.githubusercontent.com/palkipl/nookos/main/stub.json"
GRUB_URL = "https://raw.githubusercontent.com/palkipl/nookos/main/installer-files/grubaa64.efi"
GRUB_SHA256 = "771201318be24f496ac812d7c03aab536c36ddc5e7ee14becbb58c311de7981e"
GRUB_LOCAL_PATH = ""  # emulator tests point this at a local file
BOOT_CLEANUP = False  # toggle, OFF by default; user taps it on
LOG_SEND_URL = "https://nook.luminoai.pro/api/installer-logs"
INSTALLER_VERSION = "stub18"
TTY = "/dev/tty1"
WORK = "/run/nook-payload"

# ---------- pretty screen ----------
def out(s=""):
    if GUI is not None:
        replace = "\033[1A" in s
        if _gui_call(GUI.add_line, s, replace):
            return
    try:
        with open(TTY, "w") as f:
            f.write(s + "\n")
    except OSError:
        print(s)

def clear():
    out("\033[2J\033[H")

def banner(title, sub=""):
    if GUI is not None and _gui_call(GUI.set_screen, title, sub):
        return
    clear()
    out("\033[1;36m")
    out("   ╭──────────────────────────────────────────────╮")
    out("   │                                              │")
    out("   │            N o o k O S                       │")
    out("   │      Your own little corner of the internet  │")
    out("   │                                              │")
    out("   ╰──────────────────────────────────────────────╯\033[0m")
    out("")
    out(f"   \033[1m{title}\033[0m")
    if sub:
        out(f"   {sub}")
    out("")

def bar(pct, label=""):
    pct = max(0, min(100, pct))
    if GUI is not None and _gui_call(GUI.set_progress, pct, label):
        return
    filled = int(pct * 44 / 100)
    out("\033[1A\033[2K" if label else "", )
    line = f"   \033[36m{'█' * filled}\033[0m{'░' * (44 - filled)}  \033[1m{pct:5.1f}%\033[0m"
    try:
        with open(TTY, "w") as f:
            f.write("\r" + line + (f"   {label}" if label else "") + "   ")
    except OSError:
        print(line, label)

def wait_enter(msg):
    if GUI is not None:
        try:
            label = msg.replace("Press ENTER to ", "").replace("press ENTER", "continue")
            GUI.buttons = [("continue", "Tap: " + label[:1].upper() + label[1:], _C_TEAL)]
            GUI.footer = "Tap the big button" if GUI.has_touch else "Tap the big button, or press ENTER"
            GUI.draw()
            while True:
                ev = GUI.wait_event()
                if ev[0] == "tap" and GUI.hit_id(ev[1], ev[2]) == "continue":
                    break
                if ev == ("key", "enter"):
                    break
            GUI.buttons = []
            GUI.footer = ""
            return
        except Exception as e:
            _gui_fail_off(f"wait_enter {e}")
    out("")
    out(f"   {msg}")
    try:
        with open(TTY, "r") as f:
            f.readline()
    except OSError:
        pass

LOG = "/run/nook-net.log"
_FAIL_STAGE = "preparing"
def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write(str(msg) + "\n")
    except OSError:
        pass

def fail(msg, detail=""):
    log("FAIL: " + msg + " " + detail)
    if GUI is not None:
        try:
            GUI.set_screen("Something went wrong", msg)
            GUI.add_line("Nothing was installed. Your SSD was not erased yet unless the install had already started.")
            GUI.add_line("Check your internet connection, then turn the Jetson off and on to try again.")
            GUI.footer = "Turn the Jetson off and on to try again"
            GUI.buttons = [("sendlogs", "Send logs to Rainier", _C_TEAL), ("problems", "Show problems", _C_TEAL_D)]
            GUI.draw()
            # Details only if tapped; otherwise friendly screen stays.
            while True:
                ev = GUI.wait_event(timeout=3600)
                if ev[0] == "tap" and GUI.hit_id(ev[1], ev[2]) == "sendlogs":
                    _send_logs_screen(_FAIL_STAGE)
                    GUI.set_screen("Something went wrong", msg)
                    GUI.lines = ["Turn the Jetson off and on to try again."]
                    GUI.buttons = [("sendlogs", "Send logs to Rainier", _C_TEAL), ("problems", "Show problems", _C_TEAL_D)]
                    GUI.footer = ""
                    GUI.draw()
                elif ev[0] == "tap" and GUI.hit_id(ev[1], ev[2]) == "problems":
                    if detail: log("detail: "+detail)
                    _show_problems(_FAIL_STAGE)
                    GUI.set_screen("Something went wrong", msg)
                    GUI.lines = ["Turn the Jetson off and on to try again."]
                    GUI.buttons = [("sendlogs", "Send logs to Rainier", _C_TEAL), ("problems", "Show problems", _C_TEAL_D)]
                    GUI.footer = ""
                    GUI.draw()
                elif ev[0] is None:
                    break
            sys.exit(1)
        except SystemExit:
            raise
        except Exception as e:
            _gui_fail_off(f"fail screen {e}")
    banner("Something went wrong", msg)
    if detail:
        out(f"   ({detail})")
        out("")
    out("   Nothing was installed. Your SSD was not erased yet")
    out("   unless the install had already started.")
    out("")
    out("   Check your internet connection, then turn the Jetson")
    out("   off and on to try again.")
    try:
        tail = open(LOG).read().splitlines()[-6:]
        if tail:
            out("")
            out("   Details for Rainier:")
            for line in tail:
                out("   " + line[:100])
    except OSError:
        pass
    # Non-zero exit stops autoinstall instead of half-installing.
    sys.exit(1)

def sh(cmd, **kw):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, **kw)

# ---------- graphical installer UI (framebuffer, pure Python) ----------
# Draws straight to /dev/fb0 with a PSF console font. No PIL / GTK /
# Wayland in the installer layers, so this is deliberately tiny.
# ANY failure here turns the GUI off and the original text flow
# (banner/out/bar above) carries on unchanged.
GUI = None
_EMBEDDED_FONT_B85 = (
    "c-pmCJ#M5h6gEN%jTc&?c!w((O)-vk6t2Q(q)oF0Wr}FS0XRU49EJnT5mNX7DJUt>YTq+q_!(@>Y"
    "}TJN8q9ls&(H7A5b|}y$#odNpW~&x$F=hN6_O@thAWPr^|}XDRNueFMVuq<^Qa1H=glb)adH0^)j"
    "_4-!zN6^E#LAa-K3->CDOUXB{u+CeXDO@Z(rk@S33QJJSv6cDMHBaWsnCXD(>I2I?dE%met97R4m"
    "#4>H|!PbV?U=_LR;;c(4yQcS<6GN;4D{(zH}#NU#U2jVmt=Az0>152#<7mj-xBU$RVy^?r!w{snd"
    "!t&8@#vE)GcUmssuf)Ky~Xz!{20lL>({{!zAOoa&Jd;ZKn;?uU+(FeMxLWPcC7y)|y;H>f>|CZ}B"
    "K~U-W2l4@+Fe8FwtxtNySC1x(_WYy;^J=dKHubcuzmm8o&*Z~7xrIl4%0Bn4q|!4Cr_D)^q)N`xT"
    "MYy?$q#DKf5Ok%AdM~PujIFsGoG*<2V?uU(k^Fg&yTnJZGxfYaK-9cUtbf)dVWLv&iI>vU%$(165"
    "is(%E-6P0<*Gabh3<}GiPUqCHqC-Zy8JJp*c2>^ydJN?ARPWQdll&qQ?IG+sGNuaDDuY{XK-|ii="
    "SMu%u3G{Ey6FIetndFP!SzYs3ZURNBTrM6gWcWX9kNHvE?PyQ6J*W1l}RcRY7``t$RoC!O33q|t8"
    "RHz1q`R}ca^GHKAC!TDue#^pBOkq1cTd-&avZ623g!W-pHT7C<d&M&1Y&Dhia7mUZ#u{ah7n$BR^"
    "{sJoQ1KrVW5uf-6RO0<G3f9Em7z_S?QE%FKyTbow5uZc@@@tjmR>-$Kzp4KVg8jRF{U3LWOSc)D_"
    "*rNFo-RC(Zt5mQxFy2me^VSN`r+dVee!9K+1>1aoy=aETjGC}{$QB=uh)IJg1!9)UDiz1TaLd#29"
    "gppkj51Mm~4;^duHsNmA-hR!A`0pFv!2S_e`LZ4}D4LNk3z7`62&(46S(XIKFg55Q}Z(1<)~waX)"
    "C0e`j*RV*Q`Z1)~mNvHw3~sP#oZyGDLjMca&o{I#L}{c%3y1v~Gx`DY~Gq`#&Ux3Isl{tWf=;3l}"
    "b{&&?L#}h!)3*cZPsHQ88h*&7XER?t9T^^B$+~v1rC}Bo~+W6AxY_0#Kmc{rbX$H3ZYwf>Wix>QV"
    "S^lIS_y_+p-lPfHHoFG<H$m+C-<kbSx&ZV3-2w3K;gSpFPD8BXUsM0B^T)6c=sN&&{hyOR_Pq8Br"
    "Y*l<O!%26QD#@0Z2ix;e~T{xszR;&{zEFKa`WMNZ2*(=t4Ou}`?X#E-9Vmk$CMy#`0PS1+E`XlpG"
    "NdY5x?`AXL_o?GLqYX")

# Colours (R, G, B)
_C_BG_TOP = (13, 71, 92)
_C_BG_BOT = (10, 38, 64)
_C_CARD = (250, 248, 240)
_C_INK = (24, 42, 56)
_C_MUTED = (92, 110, 122)
_C_TEAL = (0, 150, 150)
_C_TEAL_D = (0, 110, 118)
_C_GREEN = (46, 176, 92)
_C_AMBER = (245, 176, 65)
_C_RED = (220, 72, 72)
_C_TRACK = (222, 228, 226)
_C_PILL = (224, 242, 240)
_C_WHITE = (255, 255, 255)

def _sanitize(s):
    s = re.sub(r"\033\[[0-9;]*[A-Za-z]", "", str(s))
    s = s.replace("\033", "")
    for a, b in (("✓", ""), ("•", "-"), ("…", "..."), ("—", "-"),
                 ("–", "-"), ("🔒", "(locked)"), ("’", "'"),
                 ("“", '"'), ("”", '"')):
        s = s.replace(a, b)
    return "".join(ch if 32 <= ord(ch) < 127 else " " for ch in s).strip()

class _Font:
    """PSF2 console font (e.g. Lat15-Terminus32x16.psf.gz, 16x32)."""
    def __init__(self, w, h, glyphs):
        self.w, self.h, self.glyphs = w, h, glyphs  # char -> row bytes
    def glyph(self, ch):
        return self.glyphs.get(ch) or self.glyphs.get("?") or \
            self.glyphs.get(" ")

def _load_psf(path):
    import gzip, struct
    with gzip.open(path, "rb") as f:
        d = f.read()
    if len(d) < 32 or d[:4] != b"\x72\xb5\x4a\x86":
        raise ValueError("not PSF2")
    _m, _v, hsize, flags, length, charsize, height, width = \
        struct.unpack("<IIIIIIII", d[:32])
    if not (4 <= width <= 32 and 8 <= height <= 64 and length >= 95):
        raise ValueError("odd PSF geometry")
    rowbytes = (width + 7) // 8
    glyphs = {}
    if flags & 1:  # unicode table: UTF-8 chars, 0xFF ends each glyph
        table = d[hsize + length * charsize:].split(b"\xff")
        for i, chunk in enumerate(table[:length]):
            try:
                chars = chunk.decode("utf-8")
            except UnicodeDecodeError:
                continue
            for ch in chars:
                if ch not in glyphs:
                    glyphs[ch] = d[hsize + i * charsize:
                                   hsize + i * charsize + rowbytes * height]
    for c in range(32, 127):  # ASCII slots are identity in Terminus
        glyphs.setdefault(chr(c), d[hsize + c * charsize:
                                    hsize + c * charsize + rowbytes * height])
    if "A" not in glyphs or " " not in glyphs:
        raise ValueError("PSF missing ASCII")
    return _Font(width, height, glyphs)

def _embedded_font():
    """Fallback: ASCII glyphs of Terminus32x16, zlib+base85 (~1.3 KB),
    used only if no PSF file on the system parses."""
    import base64, zlib
    raw = zlib.decompress(base64.b85decode(_EMBEDDED_FONT_B85))
    glyphs = {chr(c): raw[(c - 32) * 64:(c - 31) * 64]
              for c in range(32, 127)}
    return _Font(16, 32, glyphs)

def _load_font(screen_h=0):
    # Short screens (1024x600 panel) get a smaller font so the
    # erase warning and Wi-Fi list actually fit.
    if 0 < screen_h <= 700:
        names = ("Lat15-Terminus24x12.psf.gz", "Lat15-Terminus28x14.psf.gz",
                 "Lat15-Terminus32x16.psf.gz")
    else:
        names = ("Lat15-Terminus32x16.psf.gz", "Lat2-Terminus32x16.psf.gz",
                 "Uni2-Terminus32x16.psf.gz", "Lat15-Terminus28x14.psf.gz",
                 "Lat15-Terminus24x12.psf.gz")
    for name in names:
        try:
            return _load_psf("/usr/share/consolefonts/" + name)
        except Exception as e:
            log(f"font {name}: {e}")
    return _embedded_font()

class _Canvas:
    """A pixel buffer: bytearray (back buffer / simulation) or an
    mmap of /dev/fb0. bpp 32 or 16, channel offsets from fb ioctls."""
    def __init__(self, buf, w, h, stride, bpp, shifts=((16, 8), (8, 8), (0, 8))):
        self.buf, self.w, self.h = buf, w, h
        self.stride, self.bpp, self.shifts = stride, bpp, shifts
        self.bytespp = bpp // 8
        self._pixcache = {}
    def _pix(self, color):
        p = self._pixcache.get(color)
        if p is None:
            v = 0
            for (off, ln), c in zip(self.shifts, color):
                v |= (c >> (8 - ln) if ln < 8 else c) << off
            p = v.to_bytes(self.bytespp, "little")
            self._pixcache[color] = p
        return p
    def fill_rect(self, x, y, w, h, color):
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(self.w, x + w), min(self.h, y + h)
        if x1 <= x0 or y1 <= y0:
            return
        row = self._pix(color) * (x1 - x0)
        n = len(row)
        for yy in range(y0, y1):
            o = yy * self.stride + x0 * self.bytespp
            self.buf[o:o + n] = row
    def rounded_rect(self, x, y, w, h, r, color):
        r = max(0, min(r, w // 2, h // 2))
        self.fill_rect(x + r, y, w - 2 * r, h, color)
        self.fill_rect(x, y + r, w, h - 2 * r, color)
        for dy in range(r):
            # corner inset from circle equation
            dx = r - int((r * r - (r - dy) ** 2) ** 0.5)
            self.fill_rect(x + dx, y + dy, w - 2 * dx, 1, color)
            self.fill_rect(x + dx, y + h - 1 - dy, w - 2 * dx, 1, color)
    def circle(self, cx, cy, r, color):
        for dy in range(-r, r + 1):
            half = int((r * r - dy * dy) ** 0.5)
            self.fill_rect(cx - half, cy + dy, 2 * half + 1, 1, color)
    def text(self, x, y, s, color, scale, font):
        rowbytes = (font.w + 7) // 8
        cx = x
        for ch in s:
            g = font.glyph(ch)
            if g:
                for row in range(font.h):
                    bits = g[row * rowbytes:(row + 1) * rowbytes]
                    run = None
                    for col in range(font.w + 1):
                        on = col < font.w and \
                            bits[col // 8] & (0x80 >> (col % 8))
                        if on and run is None:
                            run = col
                        elif not on and run is not None:
                            self.fill_rect(cx + run * scale,
                                           y + row * scale,
                                           (col - run) * scale, scale, color)
                            run = None
            cx += font.w * scale
        return cx
    def text_w(self, s, scale, font):
        return len(s) * font.w * scale

def _wrap(s, width):
    lines, cur = [], ""
    for word in s.split():
        if cur and len(cur) + 1 + len(word) > width:
            lines.append(cur)
            cur = word
        else:
            cur = (cur + " " + word) if cur else word
        while len(cur) > width:  # very long word (SSID, path)
            lines.append(cur[:width])
            cur = cur[width:]
    if cur:
        lines.append(cur)
    return lines or [""]

# ---------- touchscreen (Linux evdev, pure Python) ----------
# USB/I2C touch panels show up as /dev/input/event* with ABS_X/ABS_Y
# or ABS_MT_POSITION_X/Y plus BTN_TOUCH. We map the device's raw
# range (from EVIOCGABS) onto the framebuffer. Calibration is
# assumed full-range edge-to-edge, which is how these panels report;
# exact mapping on the real panel is unproven until tested there.
_EV_SYN, _EV_KEY, _EV_ABS = 0, 1, 3
_ABS_X, _ABS_Y = 0, 1
_ABS_MT_X, _ABS_MT_Y, _ABS_MT_TRACK = 53, 54, 57
_BTN_TOUCH = 330

def _ioc_read(nr, size):
    return (2 << 30) | (size << 16) | (ord("E") << 8) | nr

def _evdev_abs_range(fd, code):
    import array, fcntl
    buf = array.array("i", [0] * 6)  # value,min,max,fuzz,flat,res
    fcntl.ioctl(fd, _ioc_read(0x40 + code, 24), buf, True)
    return buf[1], buf[2]

def _evdev_has(fd, ev_type, code):
    import fcntl
    nbytes = code // 8 + 1
    buf = bytearray(nbytes)
    fcntl.ioctl(fd, _ioc_read(0x20 + ev_type, nbytes), buf, True)
    return bool(buf[code // 8] & (1 << (code % 8)))

class _TouchDev:
    def __init__(self, path, fd, xr, yr, mt):
        self.path, self.fd, self.xr, self.yr, self.mt = path, fd, xr, yr, mt
        self.raw_x = self.raw_y = None
        self.down = False
        self.buf = b""
    def feed(self, data, screen_w, screen_h):
        """Bytes of input_event (24 B each on arm64) -> list of
        ('press',x,y)/('tap',x,y) in framebuffer pixels."""
        import struct
        self.buf += data
        events = []
        while len(self.buf) >= 24:
            _s, _u, etype, code, value = struct.unpack_from("<qqHHi", self.buf)
            self.buf = self.buf[24:]
            if etype == _EV_ABS:
                if code in (_ABS_X, _ABS_MT_X):
                    self.raw_x = value
                elif code in (_ABS_Y, _ABS_MT_Y):
                    self.raw_y = value
                elif code == _ABS_MT_TRACK:
                    if value >= 0 and not self.down:
                        self.down = True
                        p = self._point(screen_w, screen_h)
                        if p: events.append(("press",) + p)
                    elif value < 0 and self.down:
                        self.down = False
                        p = self._point(screen_w, screen_h)
                        if p: events.append(("tap",) + p)
            elif etype == _EV_KEY and code == _BTN_TOUCH:
                if value and not self.down:
                    self.down = True
                    p = self._point(screen_w, screen_h)
                    if p: events.append(("press",) + p)
                elif not value and self.down:
                    self.down = False
                    p = self._point(screen_w, screen_h)
                    if p: events.append(("tap",) + p)
        return events
    def _point(self, screen_w, screen_h):
        if self.raw_x is None or self.raw_y is None:
            return None
        def scale(v, rng, size):
            lo, hi = rng
            if hi <= lo:
                return max(0, min(size - 1, v))
            return max(0, min(size - 1, int((v - lo) * size / (hi - lo + 1))))
        return (scale(self.raw_x, self.xr, screen_w),
                scale(self.raw_y, self.yr, screen_h))

def _scan_touch_devices():
    devs = []
    try:
        names = sorted(os.listdir("/dev/input"))
    except OSError:
        return devs
    for name in names:
        if not name.startswith("event"):
            continue
        path = "/dev/input/" + name
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            mt = _evdev_has(fd, _EV_ABS, _ABS_MT_X) and \
                _evdev_has(fd, _EV_ABS, _ABS_MT_Y)
            single = _evdev_has(fd, _EV_ABS, _ABS_X) and \
                _evdev_has(fd, _EV_ABS, _ABS_Y)
            touch = _evdev_has(fd, _EV_KEY, _BTN_TOUCH)
            if not (touch and (mt or single)):
                os.close(fd)
                continue
            if mt:
                xr = _evdev_abs_range(fd, _ABS_MT_X)
                yr = _evdev_abs_range(fd, _ABS_MT_Y)
            else:
                xr = _evdev_abs_range(fd, _ABS_X)
                yr = _evdev_abs_range(fd, _ABS_Y)
            devs.append(_TouchDev(path, fd, xr, yr, mt))
            log(f"touch device {path} mt={mt} x{xr} y{yr}")
        except Exception as e:
            log(f"touch scan {path}: {e}")
            try: os.close(fd)
            except OSError: pass
    return devs

class _Gui:
    def __init__(self, target, font, tty_fd=None, fb_fd=None):
        self.target, self.font = target, font
        self.tty_fd, self.fb_fd = tty_fd, fb_fd
        self.w, self.h = target.w, target.h
        self.back = _Canvas(bytearray(target.stride * target.h),
                            target.w, target.h, target.stride,
                            target.bpp, target.shifts)
        self.body_scale = 2 if self.w >= 1500 else 1
        self.title_scale = self.body_scale + 1
        self.title, self.sub, self.lines = "", "", []
        self.footer, self.progress, self.progress_label = "", None, ""
        self.extra = None       # callable(gui, x, y, w) -> height used
        self.buttons = []       # [(id, label, colour)] big tap targets
        self.compact = False    # skip header (password keyboard needs room)
        self.hit = []           # [(x,y,w,h,id)] rebuilt every draw()
        self.pressed_id = None
        self.touch_devs = []
        self._touch_scan_t = 0.0
        self._last_bar_t, self._last_bar_pct = 0.0, -10.0
        self._old_termios = None
    @property
    def has_touch(self):
        return bool(self.touch_devs)
    def hit_id(self, x, y):
        for hx, hy, hw, hh, hid in reversed(self.hit):
            if hx <= x < hx + hw and hy <= y < hy + hh:
                return hid
        return None
    def _ensure_touch(self):
        # Panels can enumerate late (USB); rescan until one appears.
        if self.touch_devs or time.time() - self._touch_scan_t < 2:
            return
        self._touch_scan_t = time.time()
        if not getattr(self, "_touch_modprobed", False):
            self._touch_modprobed = True
            sh("modprobe hid_multitouch 2>/dev/null; modprobe usbhid "
               "2>/dev/null; modprobe evdev 2>/dev/null; true")
        try:
            self.touch_devs = _scan_touch_devices()
        except Exception as e:
            log(f"touch scan failed {e}")
    # ----- layout / drawing -----
    def _layout(self):
        m = max(14, min(44, self.w // 20, self.h // 14))
        return m, m, self.w - 2 * m, self.h - 2 * m  # card x,y,w,h
    def draw(self):
        self.hit = []
        c, f = self.back, self.font
        # background: vertical gradient bands + soft circles
        bands = 24
        for i in range(bands):
            t = i / max(1, bands - 1)
            col = tuple(int(_C_BG_TOP[k] + (_C_BG_BOT[k] - _C_BG_TOP[k]) * t)
                        for k in range(3))
            c.fill_rect(0, self.h * i // bands, self.w,
                        self.h // bands + 1, col)
        c.circle(self.w - 40, 30, 90, (18, 92, 112))
        c.circle(30, self.h - 20, 70, (14, 64, 92))
        x, y, w, h = self._layout()
        c.rounded_rect(x + 6, y + 8, w, h, 28, (6, 30, 48))   # shadow
        c.rounded_rect(x, y, w, h, 28, _C_CARD)
        pad = max(20, w // 24)
        ix, iw = x + pad, w - 2 * pad
        cy = y + pad // 2
        if self.compact:
            cy = y + 10
        if not self.compact:
            # header: little house + NookOS
            hs = self.body_scale
            hx, hy = ix, cy + 6 * hs
            c.fill_rect(hx + 4 * hs, hy + 14 * hs, 24 * hs, 18 * hs, _C_TEAL)
            for i in range(14 * hs):  # roof, widening downwards
                half = (i + 1) * 16 * hs // (14 * hs)
                c.fill_rect(hx + 16 * hs - half, hy + i, 2 * half, 1, _C_TEAL_D)
            c.fill_rect(hx + 13 * hs, hy + 20 * hs, 6 * hs, 12 * hs, _C_CARD)
            tx = hx + 42 * hs
            c.text(tx, cy, "NookOS", _C_TEAL_D, self.title_scale, f)
            sub_y = cy + f.h * self.title_scale + 2
            if self.h >= 700:
                c.text(tx + 2, sub_y, "Your own little corner of the internet",
                       _C_MUTED, 1, f)
                cy = sub_y + f.h + 10
            else:
                cy = sub_y + 8
        c.fill_rect(ix, cy, iw, 3, _C_TRACK)
        cy += 16
        # title + subtitle
        chars = max(10, iw // (f.w * self.title_scale))
        for line in _wrap(_sanitize(self.title), chars)[:2]:
            c.text(ix, cy, line, _C_INK, self.title_scale, f)
            cy += f.h * self.title_scale + 4
        bchars = max(16, iw // (f.w * self.body_scale))
        if self.sub:
            for line in _wrap(_sanitize(self.sub), bchars)[:3]:
                c.text(ix, cy, line, _C_MUTED, self.body_scale, f)
                cy += f.h * self.body_scale + 2
            cy += 8
        # body lines (keep what fits above footer/progress)
        _fchars = max(10, (iw - 24) // (f.w * self.body_scale))
        _flines = _wrap(_sanitize(self.footer), _fchars)[:2] if self.footer else []
        footer_h = len(_flines) * (f.h * self.body_scale + 2) + 24 if _flines else 10
        prog_h = 92 if self.progress is not None else 0
        btn_h = 78 if self.buttons else 0
        avail = y + h - pad // 2 - footer_h - prog_h - btn_h - cy
        max_lines = max(0, avail // (f.h * self.body_scale + 4))
        shown = []
        for raw in self.lines:
            shown += _wrap(raw, bchars) if raw else [""]
        for line in shown[-max_lines:] if max_lines else []:
            if line:
                c.text(ix, cy, line, _C_INK, self.body_scale, f)
            cy += f.h * self.body_scale + 4
        if self.extra:
            cy += self.extra(self, ix, cy + 6, iw)
        # progress bar
        if self.progress is not None:
            pct = max(0.0, min(100.0, self.progress))
            by = y + h - pad // 2 - footer_h - btn_h - 64
            c.rounded_rect(ix, by, iw, 34, 17, _C_TRACK)
            if pct > 0:
                c.rounded_rect(ix, by, max(34, int(iw * pct / 100)), 34, 17,
                               _C_GREEN)
            label = f"{pct:.0f}%"
            if self.progress_label:
                label += "   " + _sanitize(self.progress_label)
            c.text(ix, by - f.h * self.body_scale - 6, label, _C_INK,
                   self.body_scale, f)
        # footer hint pill
        if _flines:
            fy = y + h - pad // 2 - footer_h - btn_h + 12
            c.rounded_rect(ix, fy, iw, footer_h - 12, 16, _C_PILL)
            for i, text in enumerate(_flines):
                tw = c.text_w(text, self.body_scale, f)
                c.text(ix + (iw - tw) // 2,
                       fy + 11 + i * (f.h * self.body_scale + 2),
                       text, _C_TEAL_D, self.body_scale, f)
        # big tappable buttons along the bottom of the card
        if self.buttons:
            by = y + h - pad // 2 - 66
            gap = 14
            bw = (iw - gap * (len(self.buttons) - 1)) // len(self.buttons)
            for i, (bid, label, colour) in enumerate(self.buttons):
                bx = ix + i * (bw + gap)
                pressed = bid == self.pressed_id
                col = tuple(max(0, v - 45) for v in colour) if pressed else colour
                c.rounded_rect(bx, by + (3 if pressed else 0), bw, 62, 18, col)
                label = _sanitize(label)
                maxc = max(4, (bw - 16) // (f.w * self.body_scale))
                label = label[:maxc]
                tw = c.text_w(label, self.body_scale, f)
                c.text(bx + (bw - tw) // 2,
                       by + (62 - f.h * self.body_scale) // 2 + (3 if pressed else 0),
                       label, _C_WHITE, self.body_scale, f)
                self.hit.append((bx, by, bw, 62, bid))
        self._present()
    def _present(self):
        if self.target.buf is self.back.buf:
            return
        n = self.target.stride * self.target.h
        self.target.buf[:n] = self.back.buf[:n]
    # ----- screen state -----
    def set_screen(self, title, sub=""):
        self.title, self.sub, self.lines = title, sub, []
        self.footer, self.progress, self.extra = "", None, None
        self.buttons, self.pressed_id = [], None
        self.compact = False
        self.draw()
    def add_line(self, s, replace_last=False):
        s = _sanitize(s)
        if not s:
            return
        if replace_last and self.lines:
            self.lines[-1] = s
        else:
            self.lines.append(s)
        self.lines = self.lines[-14:]
        self.draw()
    def set_progress(self, pct, label=""):
        now = time.time()
        if abs(pct - self._last_bar_pct) < 0.5 and \
                now - self._last_bar_t < 0.4 and pct < 100:
            return
        self._last_bar_t, self._last_bar_pct = now, pct
        self.progress, self.progress_label = pct, label
        self.draw()
    # ----- keyboard (raw tty1) -----
    def read_key(self, timeout=None):
        """-> 'enter'|'up'|'down'|'backspace'|'esc'|single char|None"""
        import select
        if self.tty_fd is None:
            if timeout:
                time.sleep(timeout)
            return None
        r, _, _ = select.select([self.tty_fd], [], [], timeout)
        if not r:
            return None
        data = os.read(self.tty_fd, 32)
        if not data:
            return None
        if data.startswith(b"\x1b[") or data.startswith(b"\x1bO"):
            return {b"A": "up", b"B": "down", b"C": "right",
                    b"D": "left"}.get(data[2:3], "esc")
        b0 = data[:1]
        if b0 in (b"\r", b"\n"):
            return "enter"
        if b0 in (b"\x7f", b"\x08"):
            return "backspace"
        if b0 == b"\x1b":
            return "esc"
        try:
            ch = data.decode("utf-8", "ignore")[:1]
        except Exception:
            ch = ""
        return ch if ch and ch >= " " else None
    # ----- touch + keyboard together -----
    def wait_event(self, timeout=None):
        """-> ('tap',x,y) | ('key',key) | (None,) on timeout.
        Finger-down shows pressed feedback and keeps waiting."""
        import select
        deadline = None if timeout is None else time.time() + timeout
        while True:
            self._ensure_touch()
            fds = {}
            if self.tty_fd is not None:
                fds[self.tty_fd] = "tty"
            for dev in self.touch_devs:
                fds[dev.fd] = dev
            wait = None
            if deadline is not None:
                wait = deadline - time.time()
                if wait <= 0:
                    return (None,)
            if not fds:
                time.sleep(min(0.2, wait) if wait else 0.2)
                if deadline is not None and time.time() >= deadline:
                    return (None,)
                continue
            # wake periodically so a late touch panel gets rescanned
            sel_wait = wait if self.touch_devs else \
                (0.5 if wait is None else min(wait, 0.5))
            r, _, _ = select.select(list(fds), [], [], sel_wait)
            if not r:
                if deadline is not None and time.time() >= deadline:
                    return (None,)
                continue
            for fd in r:
                if fds[fd] == "tty":
                    key = self.read_key(timeout=0)
                    if key:
                        return ("key", key)
                else:
                    dev = fds[fd]
                    try:
                        data = os.read(fd, 4096)
                    except OSError:
                        data = b""
                    if not data:
                        self.touch_devs.remove(dev)
                        continue
                    for ev in dev.feed(data, self.w, self.h):
                        if ev[0] == "press":
                            self.pressed_id = self.hit_id(ev[1], ev[2])
                            if self.pressed_id:
                                self.draw()
                        else:
                            self.pressed_id = None
                            return ev
            if deadline is not None and time.time() >= deadline:
                return (None,)

def _gui_fail_off(reason):
    """Turn GUI off, restore text console. Returns False."""
    global GUI
    log(f"gui off: {reason}")
    gui, GUI = GUI, None
    if gui is not None:
        try:
            import fcntl
            if gui.tty_fd is not None:
                fcntl.ioctl(gui.tty_fd, 0x4B3A, 0)  # KD_TEXT
        except Exception:
            pass
        try:
            import termios
            if gui.tty_fd is not None and gui._old_termios:
                termios.tcsetattr(gui.tty_fd, termios.TCSADRAIN,
                                  gui._old_termios)
        except Exception:
            pass
    return False

def init_gui():
    """Open /dev/fb0 + tty1 and show the welcome screen.
    False (text mode) on any problem — never blocks the install."""
    global GUI
    if os.environ.get("NOOK_NO_GUI"):
        return False
    try:
        import fcntl, mmap, struct, termios
        # Plymouth (splash) must let go of the display first.
        sh("plymouth quit 2>/dev/null; plymouth deactivate 2>/dev/null; true")
        fb_fd = os.open("/dev/fb0", os.O_RDWR)
        var = bytearray(160)
        fcntl.ioctl(fb_fd, 0x4600, var, True)   # FBIOGET_VSCREENINFO
        xres, yres = struct.unpack_from("<II", var, 0)
        bpp = struct.unpack_from("<I", var, 24)[0]
        shifts = []
        for off in (32, 44, 56):  # red, green, blue bitfields
            o, ln = struct.unpack_from("<II", var, off)
            shifts.append((o, ln or 8))
        fix = bytearray(80)
        fcntl.ioctl(fb_fd, 0x4602, fix, True)   # FBIOGET_FSCREENINFO
        smem_len = struct.unpack_from("<I", fix, 24)[0]
        line_length = struct.unpack_from("<I", fix, 52)[0]
        if not (320 <= xres <= 7680 and 240 <= yres <= 4320):
            raise ValueError(f"fb size {xres}x{yres}")
        if bpp not in (16, 32):
            raise ValueError(f"fb bpp {bpp}")
        stride = line_length if xres * bpp // 8 <= line_length <= \
            xres * bpp // 8 * 2 else xres * bpp // 8
        length = min(smem_len or stride * yres, stride * yres)
        if length < stride * yres:
            raise ValueError("fb too small")
        buf = mmap.mmap(fb_fd, length, mmap.MAP_SHARED,
                        mmap.PROT_READ | mmap.PROT_WRITE)
        tty_fd = os.open(TTY, os.O_RDWR)
        gui = _Gui(_Canvas(buf, xres, yres, stride, bpp, tuple(shifts)),
                   _load_font(yres), tty_fd=tty_fd, fb_fd=fb_fd)
        old = termios.tcgetattr(tty_fd)
        gui._old_termios = old
        new = termios.tcgetattr(tty_fd)
        new[3] = new[3] & ~(termios.ICANON | termios.ECHO)
        new[6][termios.VMIN] = 0
        new[6][termios.VTIME] = 0
        termios.tcsetattr(tty_fd, termios.TCSADRAIN, new)
        fcntl.ioctl(tty_fd, 0x4B3A, 1)          # KD_GRAPHICS
        GUI = gui
        gui._ensure_touch()
        log(f"gui on: {xres}x{yres} bpp={bpp} stride={stride} "
            f"touch={len(gui.touch_devs)}")
        gui.set_screen("Welcome to NookOS",
                       "Getting things ready...")
        return True
    except Exception as e:
        return _gui_fail_off(f"init {type(e).__name__}: {e}")

def close_gui():
    """Hand the screen back to the text installer stage."""
    if GUI is not None:
        _gui_fail_off("closed for next stage")

def _gui_call(fn, *args):
    """Run a GUI op; on any error fall back to text mode."""
    if GUI is None:
        return False
    try:
        fn(*args)
        return True
    except Exception as e:
        _gui_fail_off(f"{type(e).__name__}: {e}")
        return False


# ---------- hardware ----------
def list_nvmes():
    """All internal NVMe SSDs (never the USB installer)."""
    out=[]
    r = sh("lsblk -dn -o NAME,SIZE,TYPE,TRAN,MODEL 2>/dev/null")
    for line in r.stdout.splitlines():
        parts = line.split(None,4)
        if len(parts) >= 3 and parts[0].startswith("nvme") and parts[2] == "disk":
            model = parts[4].strip() if len(parts)>4 else ""
            out.append((parts[0], parts[1], model))
    return out

def find_nvme():
    disks=list_nvmes()
    return (disks[0][0], disks[0][1]) if disks else (None,None)

def gui_pick_ssd(disks):
    """Tap-select SSD when more than one is present."""
    GUI.set_screen("Which SSD should Nook use?",
                   "Tap the SSD to install NookOS on. It will be erased.")
    GUI.lines=[]
    GUI.buttons=[(name, f"{size} SSD" + (f" - {model}" if model else ""), _C_TEAL)
                 for name,size,model in disks]
    GUI.footer="The USB stick you booted from is not listed"
    GUI.draw()
    while True:
        ev=GUI.wait_event()
        if ev[0]=="tap":
            hid=GUI.hit_id(ev[1],ev[2])
            for name,size,model in disks:
                if hid==name:
                    GUI.buttons=[]
                    return name,size
        if ev==("key","enter"):
            GUI.buttons=[]
            return disks[0][0],disks[0][1]

def boot_device():
    r = sh("findmnt -no SOURCE /cdrom 2>/dev/null || findmnt -no SOURCE /isodevice 2>/dev/null")
    return r.stdout.strip()

def wired_ifaces():
    """All wired ethernet interfaces (skip lo, wifi, bridges, usb gadget)."""
    names = []
    try:
        entries = sorted(os.listdir("/sys/class/net"))
    except OSError:
        return names
    for name in entries:
        if name == "lo" or name.startswith(("wl", "l4tbr", "docker", "virbr")):
            continue
        base = f"/sys/class/net/{name}"
        try:
            with open(f"{base}/type") as f:
                if f.read().strip() != "1":  # ethernet only
                    continue
        except OSError:
            continue
        if os.path.isdir(f"{base}/wireless") or os.path.isdir(f"{base}/bridge"):
            continue
        names.append(name)
    # Real port first: eth*/en* before usb gadget style names.
    names.sort(key=lambda n: (0 if n.startswith(("eth", "en")) else 1, n))
    return names

def carrier(iface):
    # NOTE: carrier reads 0 / errors while the interface is admin-down,
    # so callers must `ip link set up` BEFORE checking carrier.
    try:
        with open(f"/sys/class/net/{iface}/carrier") as f:
            return f.read().strip() == "1"
    except OSError:
        return False

def has_ipv4(iface):
    r = sh(f"ip -4 -o addr show dev {iface} scope global 2>/dev/null")
    return "inet " in r.stdout

def iface_ipv4(iface):
    r = sh(f"ip -4 -o addr show dev {iface} scope global 2>/dev/null")
    m = re.search(r"inet (\d+\.\d+\.\d+\.\d+/\d+)", r.stdout)
    return m.group(1) if m else ""

def default_gateway():
    r = sh("ip -4 route show default 2>/dev/null")
    m = re.search(r"default via (\d+\.\d+\.\d+\.\d+)(?: dev (\S+))?", r.stdout)
    return (m.group(1), m.group(2) or "") if m else ("", "")

def run_log(cmd, timeout=60):
    """Run a DHCP client, capture why it failed into the log tail."""
    log(f"run: {cmd}")
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True,
                           text=True, timeout=timeout)
        tail = (r.stderr or r.stdout or "").strip().splitlines()
        log(f"rc={r.returncode} " + (tail[-1][:90] if tail else ""))
        return r.returncode
    except subprocess.TimeoutExpired:
        log(f"rc=timeout after {timeout}s: {cmd[:70]}")
        return 124
    except OSError as e:
        log(f"rc=error {e}")
        return 1

def dump_net(tag):
    for cmd in ("ip -br link", "ip -4 -br addr", "ip -4 route"):
        r = sh(cmd + " 2>/dev/null")
        for line in r.stdout.splitlines():
            log(f"{tag} {cmd}: {line[:95]}")

def internet_ok(iface):
    """Lease is not enough: need gateway + DNS + TCP to download host."""
    gw, dev = default_gateway()
    log(f"addr={iface_ipv4(iface)} gateway={gw or 'none'} dev={dev}")
    if not gw:
        return False, "got an address but no gateway"
    r = sh(f"ping -c 2 -W 2 -I {iface} {gw} 2>/dev/null")
    log(f"ping gateway {gw} rc={r.returncode}")
    ensure_dns()
    for host in ("raw.githubusercontent.com", "github.com"):
        try:
            with socket.create_connection((host, 443), timeout=8):
                log(f"tcp {host}:443 ok")
                return True, ""
        except OSError as e:
            log(f"tcp {host}:443 fail {e}")
    return False, "address and gateway OK, but internet/DNS unreachable"

UDHCPC_SCRIPT = """#!/bin/sh
case "$1" in
  deconfig) ip addr flush dev "$interface" ;;
  bound|renew)
    ip addr add "$ip/$mask" dev "$interface" 2>/dev/null || ip addr add "$ip/24" dev "$interface"
    ip link set dev "$interface" up
    [ -n "$router" ] && ip route add default via $router dev "$interface" 2>/dev/null
    if [ -n "$dns" ]; then : > /etc/resolv.conf; for d in $dns; do echo "nameserver $d" >> /etc/resolv.conf; done; fi
    ;;
esac
exit 0
"""

def dhcp_round(iface, attempt):
    """One round: dhcpcd, then systemd-networkd, then busybox udhcpc.
    Only one manager at a time so they do not fight over the lease."""
    sh(f"ip link set dev {iface} up 2>/dev/null")
    # 1) dhcpcd one-shot (ships in the minimal Ubuntu layer)
    run_log("systemctl stop systemd-networkd 2>/dev/null", timeout=15)
    run_log(f"dhcpcd -4 -1 -t 45 --noarp {iface}", timeout=55)
    if has_ipv4(iface):
        return True
    run_log(f"dhcpcd -x {iface} 2>/dev/null", timeout=15)
    # 2) systemd-networkd, pinned to this interface only
    sh("mkdir -p /run/systemd/network")
    try:
        with open("/run/systemd/network/99-nook.network", "w") as f:
            f.write(f"[Match]\nName={iface}\n[Network]\nDHCP=ipv4\n"
                    "[DHCPv4]\nUseDNS=yes\n")
    except OSError as e:
        log(f"networkd config write fail {e}")
    run_log("systemctl restart systemd-networkd", timeout=20)
    for _ in range(30):
        if has_ipv4(iface):
            return True
        time.sleep(1)
    run_log("systemctl stop systemd-networkd 2>/dev/null", timeout=15)
    sh(f"ip addr flush dev {iface} scope global 2>/dev/null; "
       f"ip link set dev {iface} up 2>/dev/null")
    # 3) busybox udhcpc with our own lease script
    try:
        with open("/run/nook-udhcpc.script", "w") as f:
            f.write(UDHCPC_SCRIPT)
        os.chmod("/run/nook-udhcpc.script", 0o755)
    except OSError as e:
        log(f"udhcpc script write fail {e}")
        return False
    run_log(f"busybox udhcpc -i {iface} -n -q -t 12 -T 3 "
            f"-s /run/nook-udhcpc.script", timeout=50)
    return has_ipv4(iface)

def wait_ethernet():
    banner("Plug in the internet cable",
           "Nook needs a wired internet connection to download.")
    # Realtek GbE on Orin Nano: load drivers before looking for carrier.
    run_log("modprobe r8168 2>/dev/null; modprobe r8126 2>/dev/null; "
            "modprobe r8169 2>/dev/null; true", timeout=20)
    waited = 0
    live = []
    while waited < 180:
        ifaces = wired_ifaces()
        for iface in ifaces:
            sh(f"ip link set dev {iface} up 2>/dev/null")
        time.sleep(2)
        waited += 2
        live = [i for i in ifaces if carrier(i)]
        got = [i for i in ifaces if has_ipv4(i)]
        log(f"carrier wait {waited}s ifaces={ifaces} carrier={live} addr={got}")
        if live or got:
            live = live or got
            break
        dots = "." * (1 + (waited // 2) % 3)
        out(f"\033[1A\033[2K   Waiting for the ethernet cable{dots}  "
            "(plug it into the Jetson and the router)")
        if waited % 20 == 0:
            run_log("modprobe r8168 2>/dev/null; modprobe r8169 2>/dev/null; true",
                    timeout=20)
    if not live:
        dump_net("no-carrier")
        fail("No ethernet cable signal was found. Plug the cable into "
             "the Jetson and the router, check the light by the port, "
             "then turn the Jetson off and on.")
    banner("Connecting…", "Cable found. Getting an internet address.")
    dump_net("start")
    last_reason = "no DHCP lease arrived"
    # ~5 minutes of rounds across every wired port with carrier.
    for attempt in range(1, 7):
        candidates = [i for i in wired_ifaces() if carrier(i)] or live
        for iface in candidates:
            out(f"\033[1A\033[2K   Getting an internet address… "
                f"(try {attempt}, port {iface})")
            if has_ipv4(iface) or dhcp_round(iface, attempt):
                ok, reason = internet_ok(iface)
                if ok:
                    banner("Connected ✓",
                           f"Internet address {iface_ipv4(iface)} on {iface}.")
                    time.sleep(1)
                    return iface
                last_reason = reason
                log(f"lease but not usable on {iface}: {reason}")
            else:
                last_reason = f"no DHCP lease arrived on {iface}"
            dump_net(f"try{attempt}")
        time.sleep(3)
    fail(f"The cable is plugged in, but {last_reason}. "
         "Try a different router port or cable, then turn the "
         "Jetson off and on.", last_reason)

# ---------- Wi-Fi ----------
# The Orin Nano Super devkit's pre-installed wireless module is a
# Realtek RTL8822CE. Its driver (rtl8822ce.ko, NVIDIA OOT) and
# firmware (rtw88/rtw8822c_fw.bin) are already in the installer
# layers, as are wpa_supplicant / wpa_cli / iwlist / rfkill
# (NVIDIA layer) and dhcpcd (minimal layer). No nmcli needed.
def wifi_ifaces():
    names = []
    try:
        entries = sorted(os.listdir("/sys/class/net"))
    except OSError:
        return names
    for name in entries:
        base = f"/sys/class/net/{name}"
        if os.path.isdir(f"{base}/wireless") or \
                os.path.exists(f"{base}/phy80211") or \
                name.startswith("wl"):
            names.append(name)
    return names

def load_wifi_drivers():
    run_log("modprobe cfg80211 2>/dev/null; modprobe rfkill 2>/dev/null; "
            "modprobe rtl8822ce 2>/dev/null; modprobe rtl8852ce 2>/dev/null; "
            "true", timeout=30)
    sh("rfkill unblock wifi 2>/dev/null; rfkill unblock all 2>/dev/null; true")

def read_line_tty(prompt=""):
    if GUI is not None:
        try:
            return gui_read_line(prompt)
        except Exception as e:
            _gui_fail_off(f"read_line {e}")
    out(prompt)
    try:
        with open(TTY, "r") as f:
            return f.readline().strip()
    except OSError:
        try:
            return input().strip()
        except EOFError:
            return ""

def read_password_tty(prompt):
    """Read a password from the Jetson screen with echo off.
    It is typed on the Jetson only, never sent anywhere except
    to wpa_supplicant on this machine."""
    if GUI is not None:
        try:
            ssid = prompt.strip().removeprefix("Password for ").rstrip(": ").strip()
            return gui_read_password(ssid)
        except Exception as e:
            _gui_fail_off(f"read_password {e}")
    import termios
    try:
        fd = os.open(TTY, os.O_RDWR)
    except OSError:
        import getpass
        return getpass.getpass(prompt)
    try:
        os.write(fd, prompt.encode())
        old = termios.tcgetattr(fd)
        new = termios.tcgetattr(fd)
        new[3] = new[3] & ~termios.ECHO
        termios.tcsetattr(fd, termios.TCSADRAIN, new)
        try:
            data = b""
            while not data.endswith(b"\n"):
                chunk = os.read(fd, 1)
                if not chunk:
                    break
                data += chunk
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
            os.write(fd, b"\n")
        return data.decode(errors="replace").strip("\r\n")
    finally:
        os.close(fd)

def wpa_cli(iface, *args, timeout=20):
    try:
        r = subprocess.run(["wpa_cli", "-i", iface, "-p", "/run/wpa_supplicant",
                            *args], capture_output=True, text=True,
                           timeout=timeout)
        return r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        log(f"wpa_cli {args} fail {e}")
        return ""

def start_wpa(iface):
    sh("pkill wpa_supplicant 2>/dev/null; sleep 1; true")
    sh("mkdir -p /run/wpa_supplicant")
    try:
        with open("/run/nook-wpa.conf", "w") as f:
            f.write("ctrl_interface=/run/wpa_supplicant\n"
                    "update_config=1\ncountry=US\n")
        os.chmod("/run/nook-wpa.conf", 0o600)
    except OSError as e:
        log(f"wpa conf write fail {e}")
        return False
    sh(f"ip link set dev {iface} up 2>/dev/null")
    rc = run_log(f"wpa_supplicant -B -i {iface} -c /run/nook-wpa.conf "
                 f"-C /run/wpa_supplicant", timeout=20)
    for _ in range(10):
        if wpa_cli(iface, "ping") == "PONG":
            return True
        time.sleep(1)
    log(f"wpa_supplicant start rc={rc}, no PONG")
    return False

def parse_scan_results(text):
    """wpa_cli scan_results -> [{ssid, signal, flags}] deduped by
    SSID (strongest wins), strongest first. Hidden SSIDs skipped."""
    best = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 5 or parts[0] == "bssid":
            continue
        ssid = parts[4].strip()
        if not ssid:
            continue
        try:
            signal = int(parts[2])
        except ValueError:
            signal = -100
        if ssid not in best or signal > best[ssid]["signal"]:
            best[ssid] = {"ssid": ssid, "signal": signal,
                          "flags": parts[3]}
    return sorted(best.values(), key=lambda n: -n["signal"])

def scan_wifi(iface):
    wpa_cli(iface, "scan")
    for _ in range(15):
        time.sleep(1)
        results = parse_scan_results(wpa_cli(iface, "scan_results"))
        if results:
            return results
    return parse_scan_results(wpa_cli(iface, "scan_results"))

def wifi_security(flags):
    """-> 'open' | 'wep' | 'psk' | 'sae' | 'psk-sae'"""
    f = flags.upper()
    if "SAE" in f and "PSK" in f:
        return "psk-sae"
    if "SAE" in f:
        return "sae"
    if "PSK" in f or "EAP" in f:
        return "psk"
    if "WEP" in f:
        return "wep"
    return "open"

def wpa_quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'

def connect_wifi(iface, net, password):
    """Configure one network in wpa_supplicant and wait for
    association. Returns True when wpa_state=COMPLETED."""
    sec = wifi_security(net["flags"])
    for nid in wpa_cli(iface, "list_networks").splitlines()[1:]:
        old = nid.split("\t")[0].strip()
        if old.isdigit():
            wpa_cli(iface, "remove_network", old)
    nid = wpa_cli(iface, "add_network")
    if not nid.isdigit():
        log(f"add_network returned {nid!r}")
        return False
    wpa_cli(iface, "set_network", nid, "ssid", wpa_quote(net["ssid"]))
    if sec == "open":
        wpa_cli(iface, "set_network", nid, "key_mgmt", "NONE")
    elif sec == "wep":
        wpa_cli(iface, "set_network", nid, "key_mgmt", "NONE")
        wpa_cli(iface, "set_network", nid, "wep_key0", wpa_quote(password))
        wpa_cli(iface, "set_network", nid, "auth_alg", "OPEN SHARED")
    elif sec == "sae":
        wpa_cli(iface, "set_network", nid, "key_mgmt", "SAE")
        wpa_cli(iface, "set_network", nid, "sae_password",
                wpa_quote(password))
        wpa_cli(iface, "set_network", nid, "ieee80211w", "2")
    elif sec == "psk-sae":
        wpa_cli(iface, "set_network", nid, "key_mgmt", "WPA-PSK SAE")
        wpa_cli(iface, "set_network", nid, "psk", wpa_quote(password))
        wpa_cli(iface, "set_network", nid, "sae_password",
                wpa_quote(password))
        wpa_cli(iface, "set_network", nid, "ieee80211w", "1")
    else:
        wpa_cli(iface, "set_network", nid, "key_mgmt", "WPA-PSK")
        wpa_cli(iface, "set_network", nid, "psk", wpa_quote(password))
    wpa_cli(iface, "enable_network", nid)
    wpa_cli(iface, "select_network", nid)
    for _ in range(35):
        time.sleep(1)
        status = wpa_cli(iface, "status")
        if "wpa_state=COMPLETED" in status:
            log(f"wifi associated ssid={net['ssid']!r} sec={sec}")
            return True
    log(f"wifi associate timeout ssid={net['ssid']!r} sec={sec} "
        f"status={wpa_cli(iface, 'status')[:200]}")
    return False

def signal_bars(signal):
    if signal >= -50:
        return "▂▄▆█"
    if signal >= -60:
        return "▂▄▆ "
    if signal >= -70:
        return "▂▄  "
    return "▂   "

def wifi_flow():
    """Pick a network, type its password, connect, DHCP, verify.
    Returns iface on success, 'cable' if the user asks for the
    cable instead, or None if no Wi-Fi hardware showed up."""
    load_wifi_drivers()
    iface = None
    for _ in range(15):
        found = wifi_ifaces()
        if found:
            iface = found[0]
            break
        time.sleep(2)
        load_wifi_drivers()
    if not iface:
        log("no wifi interface found")
        return None
    banner("Connect to Wi-Fi", "Looking for Wi-Fi networks…")
    if not start_wpa(iface):
        log("wpa_supplicant would not start")
        return None
    while True:
        nets = scan_wifi(iface)[:15]
        if GUI is not None:
            try:
                choice = gui_pick_wifi(nets)
            except Exception as e:
                _gui_fail_off(f"wifi picker {e}")
                choice = None
            if choice == "cable":
                return "cable"
            # choice None (GUI failed) -> text picker below
        else:
            choice = None
        if choice is None:
            banner("Pick your Wi-Fi network",
                   "Type its number and press ENTER.")
            out("")
            if not nets:
                out("   No networks found yet.")
            for i, net in enumerate(nets, 1):
                lock = "" if wifi_security(net["flags"]) == "open" else " 🔒"
                out(f"   {i:2}. {signal_bars(net['signal'])}  "
                    f"{net['ssid']}{lock}")
            out("")
            out("    R.  Look again")
            out("    E.  Use an internet cable instead")
            choice = read_line_tty("   Your choice: ").strip().lower()
        if choice in ("r", ""):
            banner("Connect to Wi-Fi", "Looking again…")
            continue
        if choice == "e":
            return "cable"
        if not choice.isdigit() or not (1 <= int(choice) <= len(nets)):
            continue
        net = nets[int(choice) - 1]
        sec = wifi_security(net["flags"])
        for attempt in range(3):
            password = ""
            if sec != "open":
                password = read_password_tty(
                    f"   Password for {net['ssid']}: ")
                if not password:
                    break
            banner("Connecting…", f"Joining {net['ssid']}…")
            if not connect_wifi(iface, net, password):
                banner("Could not join that network",
                       "The password may be wrong. Try again.")
                time.sleep(2)
                continue
            out("   Getting an internet address…")
            if has_ipv4(iface) or dhcp_round(iface, 1):
                ok, reason = internet_ok(iface)
                if ok:
                    banner("Connected ✓",
                           f"Wi-Fi {net['ssid']}  •  "
                           f"internet address {iface_ipv4(iface)}")
                    time.sleep(1)
                    return iface
                log(f"wifi lease but not usable: {reason}")
                banner("Joined Wi-Fi, but no internet",
                       "That network did not give internet access.")
                time.sleep(2)
                break
            banner("Joined Wi-Fi, but no address",
                   "The router did not give an internet address.")
            time.sleep(2)
            break

def connect_network():
    """Cable first if one is already plugged in and works;
    otherwise Wi-Fi. Cable remains the fallback either way."""
    run_log("modprobe r8168 2>/dev/null; modprobe r8126 2>/dev/null; "
            "modprobe r8169 2>/dev/null; true", timeout=20)
    for iface in wired_ifaces() + wifi_ifaces():
        if has_ipv4(iface):
            ok, _ = internet_ok(iface)
            if ok:
                log(f"already online on {iface}")
                return iface
    wired = wired_ifaces()
    for iface in wired:
        sh(f"ip link set dev {iface} up 2>/dev/null")
    time.sleep(4)
    live = [i for i in wired if carrier(i) or has_ipv4(i)]
    if live:
        banner("Connecting…", "Cable found. Getting an internet address.")
        for iface in live:
            if has_ipv4(iface) or dhcp_round(iface, 1):
                ok, reason = internet_ok(iface)
                if ok:
                    banner("Connected ✓",
                           f"Internet address {iface_ipv4(iface)} "
                           f"on {iface}.")
                    time.sleep(1)
                    return iface
                log(f"cable lease but not usable on {iface}: {reason}")
        log("cable present but not working, trying Wi-Fi")
    result = wifi_flow()
    if result and result != "cable":
        return result
    # No Wi-Fi hardware, wpa failed, or user picked the cable:
    # the original wired flow, unchanged.
    return wait_ethernet()

# ---------- download ----------
def ensure_dns():
    """resolv.conf points at systemd-resolved stub; if that is not
    answering (dhcpcd does not feed it), fall back to public DNS."""
    for host in ("raw.githubusercontent.com", "github.com"):
        try:
            socket.getaddrinfo(host, 443)
            return
        except OSError as e:
            log(f"dns fail {host}: {e}")
    log("writing fallback resolv.conf")
    try:
        if os.path.islink("/etc/resolv.conf"):
            os.unlink("/etc/resolv.conf")
        with open("/etc/resolv.conf", "w") as f:
            f.write("nameserver 1.1.1.1\nnameserver 8.8.8.8\n")
    except OSError as e:
        log(f"resolv.conf write failed: {e}")

CA_CANDIDATES = [
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "ca-certificates.crt"),
    "/ai/ca-certificates.crt",
    "/etc/ssl/certs/ca-certificates.crt",
    "/usr/lib/python3/dist-packages/certifi/cacert.pem",
]
def ca_file():
    for c in CA_CANDIDATES:
        if os.path.isfile(c) and os.path.getsize(c) > 10000:
            return c
    return None

def ssl_context():
    cafile = ca_file()
    log(f"ssl cafile={cafile}")
    if cafile:
        os.environ["SSL_CERT_FILE"] = cafile
        return ssl.create_default_context(cafile=cafile)
    return ssl.create_default_context()

def _set_clock(epoch, source):
    now = time.time()
    log(f"clock check source={source} network={epoch:.0f} local={now:.0f} diff={epoch-now:.0f}s "
        f"local_date={time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(now))}Z")
    if abs(epoch - now) < 120:
        return True
    r = sh(f"date -u -s @{int(epoch)}")
    log(f"clock set rc={r.returncode} {r.stdout.strip()} {r.stderr.strip()}")
    sh("hwclock --systohc 2>/dev/null; true")
    return abs(time.time() - epoch) < 300

def _ntp_epoch(host):
    # SNTP (RFC 4330): 48-byte UDP packet, transmit timestamp at offset 40.
    pkt = b"\x1b" + 47 * b"\0"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(5)
        sock.sendto(pkt, (host, 123))
        data, _ = sock.recvfrom(512)
    if len(data) < 48:
        raise OSError("short NTP reply")
    secs, frac = struct.unpack("!II", data[40:48])
    return secs - 2208988800 + frac / 2**32  # NTP epoch 1900 -> Unix 1970

def _http_date_epoch():
    # Raw plain-HTTP HEAD (no redirect following: the redirect target is
    # HTTPS, which is exactly what a wrong clock breaks). Only the Date
    # header is read, to set the clock so TLS verification can work.
    for host in ("github.com", "example.com", "neverssl.com"):
        try:
            with socket.create_connection((host, 80), timeout=8) as sock:
                sock.sendall(f"HEAD / HTTP/1.1\r\nHost: {host}\r\n"
                             "Connection: close\r\n\r\n".encode())
                data = b""
                while b"\r\n\r\n" not in data and len(data) < 8192:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
            for line in data.decode(errors="replace").splitlines():
                if line.lower().startswith("date:"):
                    dt = email.utils.parsedate_to_datetime(line[5:].strip())
                    if dt:
                        return dt.timestamp()
        except Exception as e:
            log(f"http date {host}: {e}")
    return None

def sync_time():
    """Find and set the correct time over the network (Ethernet/Wi-Fi)
    before any HTTPS download. A Jetson with a flat/no RTC battery can
    boot with a wrong clock, which makes every TLS certificate look
    invalid (CERTIFICATE_VERIFY_FAILED) even on a good connection.
    Tries NTP first, then the HTTP Date header, then timesyncd.
    Certificate verification stays ON either way."""
    ensure_dns()
    for host in ("pool.ntp.org", "time.cloudflare.com", "time.google.com", "time.nist.gov"):
        try:
            epoch = _ntp_epoch(host)
            if _set_clock(epoch, f"ntp:{host}"):
                log("clock synced via NTP")
                return True
        except Exception as e:
            log(f"ntp {host}: {e}")
    epoch = _http_date_epoch()
    if epoch and _set_clock(epoch, "http-date"):
        log("clock synced via HTTP Date")
        return True
    sh("systemctl restart systemd-timesyncd 2>/dev/null; "
       "timedatectl set-ntp true 2>/dev/null; true")
    for _ in range(6):
        time.sleep(2)
        r = sh("timedatectl show -p NTPSynchronized --value 2>/dev/null")
        if "yes" in r.stdout:
            log("clock synced via systemd-timesyncd")
            return True
    log(f"clock sync failed; local_date={time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())}Z")
    return False

def fetch_manifest(url=MANIFEST_URL):
    ensure_dns()
    sync_time()
    confirm_time()
    ctx = ssl_context()
    last = ""
    for attempt in range(10):
        try:
            with urllib.request.urlopen(url, timeout=20, context=ctx) as r:
                return json.load(r)
        except Exception as e:
            last = str(e)
            log(f"manifest attempt {attempt}: {e} "
                f"local_date={time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())}Z")
            if "CERTIFICATE_VERIFY_FAILED" in last:
                # Wrong clock is the usual cause: re-sync and retry.
                sync_time()
                ctx = ssl_context()
            if attempt == 4:
                ensure_dns()
            time.sleep(3)
    fail("Could not reach the download server. Check your internet and try again.",
         last[:90])

def prepare_work():
    """Payload is ~3.1 GB. /run is a small tmpfs (RAM), so mount a
    dedicated big tmpfs and stream-extract into it: only ONE copy
    (the unpacked files) is ever held in RAM."""
    os.makedirs(WORK, exist_ok=True)
    r = sh(f"mount -t tmpfs -o size=75%,mode=755 tmpfs {WORK}")
    log(f"tmpfs mount rc={r.returncode} {r.stderr.strip()}")
    root = os.path.join(WORK, "root")
    os.makedirs(root, exist_ok=True)
    return root

def download_and_unpack(manifest):
    parts = manifest["parts"]
    total = sum(p["size"] for p in parts)
    ensure_dns()
    log(f"date={time.strftime('%Y-%m-%d %H:%M:%S')} total={total}")
    for attempt in range(3):
        root = prepare_work()
        banner("Downloading NookOS",
               f"Version {manifest['version']}  \u2022  {total/1e9:.1f} GB  \u2022  keep the power plugged in")
        out("")
        if attempt:
            out(f"   Trying again (try {attempt + 1})\u2026")
            out("")
        tar = subprocess.Popen(["tar", "-xf", "-", "-C", root],
                               stdin=subprocess.PIPE,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.PIPE)
        done = 0
        ok = True
        detail = ""
        for p in parts:
            h = hashlib.sha256()
            got = 0
            curl_cmd = ["curl", "-fL", "--retry", "5", "--retry-delay", "3",
                        "--connect-timeout", "20"]
            cafile = ca_file()
            if cafile:
                curl_cmd += ["--cacert", cafile]
            curl_cmd.append(p["url"])
            proc = subprocess.Popen(curl_cmd,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                while True:
                    chunk = proc.stdout.read(1 << 20)
                    if not chunk:
                        break
                    h.update(chunk)
                    got += len(chunk)
                    tar.stdin.write(chunk)
                    bar((done + got) * 100 / total,
                        f"{(done+got)/1e9:.2f} / {total/1e9:.2f} GB")
            except (BrokenPipeError, OSError) as e:
                detail = f"unpacking stopped: {e}"
                ok = False
            err = proc.stderr.read().decode(errors="replace").strip()
            proc.wait()
            log(f"part {p['file']} got={got} want={p['size']} "
                f"curl_rc={proc.returncode} err={err[-200:]}")
            if proc.returncode != 0 or got != p["size"]:
                detail = detail or (err.splitlines()[-1][:90] if err
                                    else f"got {got} of {p['size']} bytes")
                ok = False
                break
            if h.hexdigest() != p["sha256"]:
                detail = "downloaded files did not match their checksum"
                log(f"sha mismatch {p['file']}")
                ok = False
                break
            done += p["size"]
        try:
            tar.stdin.close()
        except OSError:
            pass
        tar_err = tar.stderr.read().decode(errors="replace").strip()
        tar.wait()
        log(f"tar rc={tar.returncode} err={tar_err[-200:]}")
        if ok and tar.returncode == 0:
            out("")
            return root
        if ok and tar.returncode != 0:
            detail = "the downloaded files did not unpack correctly"
        sh(f"umount {WORK} 2>/dev/null")
        time.sleep(3)
    fail("The download kept failing. Check your internet and try again.", detail)

def mount_payload(root):
    banner("Getting everything ready\u2026", "Preparing NookOS for the installer.")
    # The downloaded payload (pool/ + dists/ + generic-hwe layer) must
    # appear as part of /cdrom. Do NOT bind-mount pool/dists/casper
    # over /cdrom subdirs: subiquity bind-mounts /cdrom into the
    # install overlay with a plain (non-recursive) bind, so submounts
    # vanish there, apt sees empty dists/, and "apt-get update"
    # against file:///cdrom fails (real Jetson, decoz7m5).
    # Instead mount ONE overlay over /cdrom merging payload + disc.
    # A plain bind of an overlay replicates the whole merged tree.
    for d in ("pool", "dists"):
        if not os.path.isdir(os.path.join(root, d)):
            fail("An installer file is missing.", d)
    layer = os.path.join(root, "casper",
                         "ubuntu-server-minimal.ubuntu-server.installer.generic-hwe.squashfs")
    if not os.path.exists(layer):
        fail("An installer file is missing.",
             "ubuntu-server-minimal.ubuntu-server.installer.generic-hwe.squashfs")
    run_log("modprobe overlay 2>/dev/null; true", timeout=20)
    sh("mkdir -p /run/nook-cdrom-orig /run/nook-overlay")
    r = sh("mount -t tmpfs -o size=64M,mode=755 tmpfs /run/nook-overlay")
    log(f"overlay tmpfs rc={r.returncode} {r.stderr.strip()}")
    sh("mkdir -p /run/nook-overlay/upper /run/nook-overlay/work")
    r = sh("mount --bind /cdrom /run/nook-cdrom-orig")
    if r.returncode != 0:
        fail("Could not prepare the installer files.", r.stderr.strip()[:90])
    # Private, so mounting over /cdrom cannot propagate back into
    # the orig bind and loop (the decoz7m5 casper ELOOP lesson).
    sh("mount --make-private /run/nook-cdrom-orig")
    opts = (f"lowerdir={root}:/run/nook-cdrom-orig,"
            "upperdir=/run/nook-overlay/upper,"
            "workdir=/run/nook-overlay/work,index=off,metacopy=off")
    r = sh(f"mount -t overlay overlay -o {opts} /cdrom")
    if r.returncode != 0:
        log(f"overlay mount rc={r.returncode} {r.stderr.strip()}")
        opts2 = (f"lowerdir={root}:/run/nook-cdrom-orig,"
                 "upperdir=/run/nook-overlay/upper,"
                 "workdir=/run/nook-overlay/work")
        r = sh(f"mount -t overlay overlay -o {opts2} /cdrom")
    if r.returncode != 0:
        fail("Could not prepare the installer files.", r.stderr.strip()[:90])
    sh("mount --make-private /cdrom")
    # Prove every layer subiquity needs resolves before it tries,
    # plus the apt repo files its apt-get update will read.
    expected = [
        "casper/ubuntu-server-minimal.squashfs",
        "casper/ubuntu-server-minimal.ubuntu-server.squashfs",
        "casper/ubuntu-server-minimal.ubuntu-server.installer.squashfs",
        "casper/ubuntu-server-minimal.ubuntu-server.installer.kernel.squashfs",
        "casper/ubuntu-server-minimal.ubuntu-server.installer.kernel.nvidia.squashfs",
        "casper/ubuntu-server-minimal.ubuntu-server.installer.generic-hwe.squashfs",
        "dists/noble/InRelease",
        "dists/noble/main/binary-arm64/Packages.gz",
        "nookos/nookos-jetson-install.sh",
    ]
    for f in expected:
        p = f"/cdrom/{f}"
        try:
            ok = os.path.isfile(p) and os.access(p, os.R_OK) \
                and os.path.getsize(p) > 0
        except OSError:
            ok = False
        log(f"cdrom file {f} readable={ok}")
        if not ok:
            fail("An installer file is missing.", f[:90])
    # Prove the exact thing subiquity does next: a plain bind of
    # /cdrom must still contain pool/dists/casper.
    sh("mkdir -p /run/nook-bindtest")
    r = sh("mount --bind /cdrom /run/nook-bindtest")
    bind_ok = r.returncode == 0 and all(
        os.path.isfile(f"/run/nook-bindtest/{f}") for f in expected)
    log(f"plain-bind cdrom test ok={bind_ok}")
    sh("umount /run/nook-bindtest 2>/dev/null")
    if not bind_ok:
        fail("Could not prepare the installer files.",
             "installer files not visible to the next stage")

def memory_headroom():
    """Payload lives in RAM tmpfs (~3.1 GB of 8 GB). Give the live
    system headroom: zram compressed swap if available, drop caches.
    All fail-soft. (es6sggnc: preseed died silently mid-run, likely
    memory pressure.)"""
    run_log("modprobe zram num_devices=1 2>/dev/null; true", timeout=20)
    sh("echo zstd > /sys/block/zram0/comp_algorithm 2>/dev/null; "
       "echo 3G > /sys/block/zram0/disksize 2>/dev/null; "
       "mkswap /dev/zram0 >/dev/null 2>&1 && swapon -p 100 /dev/zram0 2>/dev/null; true")
    sh("sync; echo 3 > /proc/sys/vm/drop_caches 2>/dev/null; true")
    r = sh("free -m 2>/dev/null | head -3")
    log("memory: " + " | ".join(r.stdout.splitlines()))


# ---------- whole-OS copy install (stub13) ----------
# Instead of subiquity autoinstall: download a prebuilt NookOS
# rootfs (tar.zst, split into parts) + ESP tar from a GitHub
# release, format ONLY p1 (APP, ext4) and p10 (EFI, fat32) of the
# existing L4T partition layout, stream-extract onto them, point
# extlinux/fstab at the real UUIDs, reset machine-id, reboot.
# L4T partitions p2-p9 and p11-p15 are never touched; if the
# layout is missing/wrong we fail plainly and create nothing.
# Manifest: whole-os.json in the repo root:
#   {"channel": "whole-os", "version": "13.0.0",
#    "rootfs_tar_zstd": {"uncompressed_size": N, "parts": [
#        {"file": "...part-00", "size": N, "sha256": "...",
#         "url": "https://github.com/.../releases/download/..."}]},
#    "esp_tar": {"format": "tar.zst", "uncompressed_size": N,
#                "parts": [ ... same part shape ... ]}}
# Parts concatenate in order into ONE tar stream each. esp_tar may
# also be a single part object ({"file":...,"format":"tar"}).

class CopyFail(Exception):
    """Plain-words failure + technical detail for the log only."""
    def __init__(self, plain, detail=""):
        super().__init__(plain)
        self.plain = plain
        self.detail = detail

TARGET_MNT = "/run/nook-target"
ESP_MNT = "/run/nook-esp"
_L4T_PARTS = list(range(1, 16))  # p1 APP ... p10 esp ... p15

def _parse_parts(raw, what):
    if isinstance(raw, dict) and "file" in raw:
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{what}: no parts")
    parts = []
    for p in raw:
        if not isinstance(p, dict):
            raise ValueError(f"{what}: part is not an object")
        name = str(p.get("file", ""))
        size = p.get("size")
        sha = str(p.get("sha256", "")).lower()
        url = str(p.get("url", ""))
        if not name or "/" in name or name in (".", ".."):
            raise ValueError(f"{what}: bad part file name {name!r}")
        if not isinstance(size, int) or size <= 0:
            raise ValueError(f"{what}: bad size for {name}")
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError(f"{what}: bad sha256 for {name}")
        if not url.startswith("https://"):
            raise ValueError(f"{what}: url for {name} is not https")
        parts.append({"file": name, "size": size, "sha256": sha,
                      "url": url})
    return parts

def parse_whole_os_manifest(m):
    """Validate whole-os.json -> normalized dict. Raises ValueError
    with a technical message (log only, never shown as-is)."""
    if not isinstance(m, dict):
        raise ValueError("manifest is not an object")
    if m.get("channel") not in (None, "whole-os"):
        raise ValueError(f"wrong channel {m.get('channel')!r}")
    version = str(m.get("version", "")).strip()
    if not version:
        raise ValueError("manifest has no version")
    root = m.get("rootfs_tar_zstd")
    if not isinstance(root, dict):
        raise ValueError("manifest has no rootfs_tar_zstd")
    rparts = _parse_parts(root.get("parts"), "rootfs")
    runcomp = root.get("uncompressed_size")
    if not isinstance(runcomp, int) or runcomp <= 0:
        raise ValueError("rootfs uncompressed_size missing/invalid")
    esp = m.get("esp_tar")
    if not isinstance(esp, dict):
        raise ValueError("manifest has no esp_tar")
    fmt = str(esp.get("format", "tar.zst")).lower()
    if fmt not in ("tar.zst", "tar"):
        raise ValueError(f"esp format {fmt!r} not supported")
    eparts = _parse_parts(esp.get("parts", esp), "esp")
    euncomp = esp.get("uncompressed_size") or 0
    if not isinstance(euncomp, int) or euncomp < 0:
        raise ValueError("esp uncompressed_size invalid")
    return {"version": version,
            "rootfs": {"parts": rparts,
                       "total": sum(p["size"] for p in rparts),
                       "uncompressed_size": runcomp},
            "esp": {"parts": eparts, "format": fmt,
                    "total": sum(p["size"] for p in eparts),
                    "uncompressed_size": euncomp}}

def parse_lsblk_layout(text):
    """lsblk -J output -> {partnum: {name,partlabel,partuuid,size}}"""
    data = json.loads(text)
    layout = {}
    def walk(nodes):
        for n in nodes or []:
            partn = n.get("partn")
            if partn is not None:
                try:
                    num = int(partn)
                except (TypeError, ValueError):
                    num = None
                if num:
                    layout[num] = {
                        "name": n.get("name", ""),
                        "partlabel": (n.get("partlabel") or "").strip(),
                        "partuuid": (n.get("partuuid") or "").strip(),
                        "size": int(n.get("size") or 0)}
            walk(n.get("children"))
    walk(data.get("blockdevices"))
    return layout

def validate_partition_layout(layout):
    """-> list of technical problems ([] = safe to copy onto).
    Requires the full existing L4T layout; we create nothing."""
    problems = []
    for num in _L4T_PARTS:
        if num not in layout:
            problems.append(f"partition p{num} missing")
    if problems:
        return problems
    p1, p10 = layout[1], layout[10]
    if p1["partlabel"].upper() != "APP":
        problems.append(f"p1 label is {p1['partlabel']!r}, want APP")
    if p10["partlabel"].upper() not in ("ESP", "EFI"):
        problems.append(f"p10 label is {p10['partlabel']!r}, want esp/EFI")
    for num in (1, 10):
        if not re.fullmatch(r"[0-9a-fA-F-]{36}",
                            layout[num]["partuuid"] or ""):
            problems.append(f"p{num} has no PARTUUID")
        if layout[num]["size"] <= 0:
            problems.append(f"p{num} size unknown")
    if 0 < p10["size"] < 64 * 1024 * 1024:
        problems.append(f"p10 too small for fat32 ESP: {p10['size']}")
    return problems

def rewrite_extlinux(text, partuuid):
    """Point every root= at the real p1 PARTUUID. Raises ValueError
    if there is no APPEND line to carry it."""
    want = "root=PARTUUID=" + partuuid
    out_lines, saw_append = [], False
    for line in text.splitlines():
        if re.match(r"\s*APPEND\b", line, re.I):
            saw_append = True
            if re.search(r"\broot=\S+", line):
                line = re.sub(r"\broot=\S+", want, line)
            else:
                line = line.rstrip() + " " + want
        out_lines.append(line)
    if not saw_append:
        raise ValueError("extlinux.conf has no APPEND line")
    return "\n".join(out_lines) + "\n"

def extlinux_referenced_files(text):
    """Kernel/initrd paths named by LINUX/KERNEL/INITRD lines."""
    refs = []
    for line in text.splitlines():
        m = re.match(r"\s*(?:LINUX|KERNEL|INITRD|FDT)\s+(\S+)", line, re.I)
        if m:
            refs.append(m.group(1).lstrip("/"))
    return refs

def rewrite_fstab(text, root_uuid, esp_uuid):
    """Set / and /boot/efi to the real filesystem UUIDs, preserving
    comments and any other lines; append lines that are missing."""
    out_lines, saw_root, saw_esp = [], False, False
    for line in text.splitlines():
        stripped = line.strip()
        fields = stripped.split()
        if stripped and not stripped.startswith("#") and len(fields) >= 2:
            if fields[1] == "/":
                line = f"UUID={root_uuid} / ext4 defaults,noatime 0 1"
                saw_root = True
            elif fields[1] == "/boot/efi":
                line = f"UUID={esp_uuid} /boot/efi vfat umask=0077 0 1"
                saw_esp = True
        out_lines.append(line)
    if not saw_root:
        out_lines.append(f"UUID={root_uuid} / ext4 defaults,noatime 0 1")
    if not saw_esp:
        out_lines.append(f"UUID={esp_uuid} /boot/efi vfat umask=0077 0 1")
    return "\n".join(out_lines) + "\n"

def rewrite_grub_cfg(text, root_uuid, partuuid):
    """Best-effort: if a grub.cfg rode along in the ESP/rootfs,
    point its root search at the real p1 too."""
    text = re.sub(r"(--fs-uuid(?:\s+--set=\S+)?\s+)[0-9a-fA-F-]{36}",
                  r"\g<1>" + root_uuid, text)
    text = re.sub(r"\broot=(?:UUID|PARTUUID)=\S+",
                  "root=PARTUUID=" + partuuid, text)
    return text

def _rescan_partitions(disk):
    for cmd in (f"partprobe /dev/{disk} 2>/dev/null",
                f"blockdev --rereadpt /dev/{disk} 2>/dev/null",
                "udevadm settle --timeout=10 2>/dev/null"):
        r = sh(cmd + "; true")
        log(f"rescan {cmd.split()[0]} rc={r.returncode}")
    time.sleep(1)

def read_partition_layout(disk, rescan=False):
    if rescan:
        _rescan_partitions(disk)
    r = sh(f"lsblk -J -b -o NAME,PARTN,PARTLABEL,PARTUUID,SIZE,TYPE "
           f"/dev/{disk} 2>/dev/null")
    log(f"layout lsblk rc={r.returncode}")
    if not r.stdout.strip() or '"children"' not in r.stdout:
        # ZJGWPY: disk found, zero partitions seen. Log raw state so
        # the next log shows whether GPT is gone or just unprobed.
        log("layout raw lsblk: " + (r.stdout.strip()[:600] or "(empty)"))
        rr = sh("cat /proc/partitions 2>/dev/null")
        log("proc partitions: " + " | ".join(rr.stdout.splitlines()[:25]))
        rr = sh(f"blkid /dev/{disk} 2>/dev/null; true")
        log("blkid disk: " + (rr.stdout.strip() or "(none)"))
    if r.returncode == 0 and r.stdout.strip():
        try:
            layout = parse_lsblk_layout(r.stdout)
            if layout:
                return layout
        except Exception as e:
            log(f"layout lsblk parse failed: {e}")
    # Fallback: ask blkid about each partition directly.
    layout = {}
    for num in _L4T_PARTS:
        dev = f"/dev/{disk}p{num}"
        if not os.path.exists(dev):
            continue
        entry = {"name": f"{disk}p{num}", "partlabel": "",
                 "partuuid": "", "size": 0}
        for key, field in (("PARTLABEL", "partlabel"),
                           ("PARTUUID", "partuuid")):
            rr = sh(f"blkid -s {key} -o value {dev} 2>/dev/null")
            entry[field] = rr.stdout.strip()
        rr = sh(f"blockdev --getsize64 {dev} 2>/dev/null")
        try:
            entry["size"] = int(rr.stdout.strip())
        except ValueError:
            pass
        layout[num] = entry
    return layout


# L4T partition specs (label, size bytes) p2..p15, from the real
# SSD layout in log XR7C3C. p1 APP takes everything else.
_L4T_SMALL = [
    (2, "A_kernel", 134217728), (3, "A_kernel-dtb", 786432),
    (4, "reserved_for_chain_A_user", 33161216),
    (5, "B_kernel", 134217728), (6, "B_kernel-dtb", 786432),
    (7, "reserved_for_chain_B_user", 33161216),
    (8, "recovery", 104857600), (9, "recovery-dtb", 524288),
    (10, "esp", 67108864), (11, "recovery_alt", 104857600),
    (12, "recovery-dtb_alt", 524288), (13, "esp_alt", 67108864),
    (14, "UDA", 419430400), (15, "reserved", 502792192),
]
_GPT_ESP = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"
_GPT_LINUX = "0FC63DAF-8483-4772-8E79-3D69D8477DE4"
_GPT_BASIC = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"

def plan_l4t_layout(disk_size, sector=512):
    """-> [(num,label,start_lba,end_lba,type_guid,partuuid)].
    Pure math, no I/O: p1 APP first (rest of disk), then p2..p15
    at the end, 1 MiB aligned. Raises ValueError if disk too small."""
    align = 1048576 // sector
    total = disk_size // sector
    # GPT: protective MBR + header + 32 entry sectors at each end.
    first_usable = 34
    last_usable = total - 34
    small = []
    for num, label, size in _L4T_SMALL:
        sectors = -(-size // sector)
        sectors = -(-sectors // align) * align
        small.append((num, label, sectors))
    small_total = sum(x[2] for x in small)
    app_start = align
    app_sectors = (last_usable + 1 - small_total) - app_start
    app_sectors = app_sectors // align * align
    if app_sectors * sector < 8 * 1024**3:
        raise ValueError(f"disk too small: {disk_size}")
    parts = [(1, "APP", app_start, app_start + app_sectors - 1,
              _GPT_LINUX, str(uuid.uuid4()))]
    cur = app_start + app_sectors
    for num, label, sectors in small:
        typ = _GPT_ESP if num in (10, 13) else _GPT_BASIC
        parts.append((num, label, cur, cur + sectors - 1, typ,
                      str(uuid.uuid4())))
        cur += sectors
    if cur - 1 > last_usable:
        raise ValueError("layout overflows disk")
    return parts

def _gpt_bytes(parts, disk_size, sector=512):
    """-> (head_bytes, tail_bytes, tail_offset): protective MBR +
    GPT header/entries, and backup entries/header. Pure python so
    we never depend on sfdisk/sgdisk existing in the live env."""
    total = disk_size // sector
    entries = b""
    for num in range(1, 129):
        match = [x for x in parts if x[0] == num]
        if not match:
            entries += b"\0" * 128
            continue
        _, label, start, end, typ, puuid = match[0]
        name = label.encode("utf-16-le")[:72].ljust(72, b"\0")
        entries += (uuid.UUID(typ).bytes_le + uuid.UUID(puuid).bytes_le
                    + struct.pack("<QQQ", start, end, 0) + name)
    entries_crc = binascii.crc32(entries) & 0xFFFFFFFF
    disk_guid = uuid.uuid4().bytes_le
    def header(current, backup, entries_lba):
        h = struct.pack("<8sIIIIQQQQ16sQIII", b"EFI PART", 0x00010000,
                        92, 0, 0, current, backup, 34, total - 34,
                        disk_guid, entries_lba, 128, 128, entries_crc)
        crc = binascii.crc32(h) & 0xFFFFFFFF
        h = h[:16] + struct.pack("<I", crc) + h[20:]
        return h.ljust(sector, b"\0")
    mbr = bytearray(sector)
    mbr[446:462] = struct.pack("<B3sB3sII", 0, b"\0\x02\0", 0xEE,
                               b"\xff\xff\xff", 1,
                               min(total - 1, 0xFFFFFFFF))
    mbr[510:512] = b"\x55\xaa"
    head = bytes(mbr) + header(1, total - 1, 2) + entries
    tail = entries + header(total - 1, 1, total - 33)
    return head, tail, (total - 33) * sector

def create_l4t_layout(disk, dev=None):
    """Recreate the L4T GPT layout on /dev/<disk> (log ZJGWPY: the
    SSD's partition table was gone, installer refused). Only ever
    called after erase confirmation + download preflight.
    Returns the new layout dict. Raises CopyFail on any problem.
    dev override = file-backed fake drive for emulator tests."""
    dev = dev or f"/dev/{disk}"
    if dev.startswith("/dev/"):
        for num in _L4T_PARTS:
            sh(f"umount {dev}p{num} 2>/dev/null; true")
    r = sh(f"blockdev --getsize64 {dev} 2>/dev/null")
    try:
        disk_size = int(r.stdout.strip())
    except ValueError:
        disk_size = 0
    if disk_size <= 0:
        try:
            with open(dev, "rb") as f:
                disk_size = f.seek(0, 2)
        except OSError:
            disk_size = 0
    log(f"create layout: {dev} size={disk_size}")
    try:
        parts = plan_l4t_layout(disk_size)
    except ValueError as e:
        raise CopyFail("This SSD is too small for NookOS.", str(e))
    head, tail, tail_off = _gpt_bytes(parts, disk_size)
    try:
        with open(dev, "r+b") as f:
            f.seek(0); f.write(head)
            f.seek(tail_off); f.write(tail)
            f.flush(); os.fsync(f.fileno())
    except OSError as e:
        raise CopyFail("The SSD could not be set up. Turn the Nook "
                       "off and on to try again.", f"gpt write {e}")
    log("create layout: GPT written, rescanning")
    if not dev.startswith("/dev/"):
        return {num: {"name": f"{disk}p{num}", "partlabel": label,
                      "partuuid": puuid,
                      "size": (end - start + 1) * 512}
                for num, label, start, end, typ, puuid in parts}
    for attempt in range(5):
        layout = read_partition_layout(disk, rescan=True)
        log(f"create layout attempt {attempt + 1}: "
            + json.dumps(layout, sort_keys=True)[:400])
        if not validate_partition_layout(layout):
            return layout
        time.sleep(2)
    raise CopyFail("The SSD could not be set up. Send logs to "
                   "Rainier.", "layout still invalid after GPT write")

def _run(argv, timeout=600):
    """Run a command, log it (never shown), return CompletedProcess."""
    log("run: " + " ".join(argv))
    try:
        r = subprocess.run(argv, capture_output=True, text=True,
                           timeout=timeout)
    except Exception as e:
        log(f"run failed to start: {e}")
        raise CopyFail("Something went wrong while preparing the SSD.",
                       f"{argv[0]}: {e}")
    tail = (r.stderr or r.stdout or "").strip()[-300:]
    log(f"run rc={r.returncode} {tail}")
    return r

def _blkid_value(dev, key):
    r = sh(f"blkid -s {key} -o value {dev} 2>/dev/null")
    return r.stdout.strip()

def _is_mounted(dev):
    try:
        with open("/proc/mounts") as f:
            return any(line.split()[0] == dev for line in f if line.split())
    except OSError:
        return False

def stream_parts_to_tar(parts, dest, fmt, pct_from, pct_to, label,
                        fat=False):
    """Download parts in order over the cable, sha256 each part as
    it streams, feed the concatenated tar stream to tar extracting
    into dest. Plain % bar only; details go to the log."""
    total = sum(p["size"] for p in parts)
    tar_cmd = ["tar", "-xf", "-", "-C", dest]
    if fmt == "tar.zst":
        tar_cmd.insert(1, "--zstd")
    if fat:
        # fat32 has no owners/permissions to restore.
        tar_cmd += ["--no-same-owner", "--no-same-permissions"]
    else:
        tar_cmd += ["--same-owner", "--same-permissions",
                    "--acls", "--xattrs", "--sparse"]
    log("extract: " + " ".join(tar_cmd))
    tar = subprocess.Popen(tar_cmd, stdin=subprocess.PIPE,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE)
    done = 0
    pending = None
    try:
        for p in parts:
            h = hashlib.sha256()
            got = 0
            curl_cmd = ["curl", "-fL", "--retry", "5", "--retry-delay",
                        "3", "--connect-timeout", "20"]
            cafile = ca_file()
            if cafile:
                curl_cmd += ["--cacert", cafile]
            curl_cmd.append(p["url"])
            proc = subprocess.Popen(curl_cmd, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
            try:
                while True:
                    chunk = proc.stdout.read(1 << 20)
                    if not chunk:
                        break
                    h.update(chunk)
                    got += len(chunk)
                    tar.stdin.write(chunk)
                    pct = pct_from + (pct_to - pct_from) * (done + got) / total
                    bar(pct, f"{label} {(done + got) / 1e9:.2f} / "
                             f"{total / 1e9:.2f} GB")
            except (BrokenPipeError, OSError) as e:
                proc.kill()
                raise CopyFail("Copying NookOS onto the SSD stopped. "
                               "Check the cable and power, then try again.",
                               f"extract pipe: {e}")
            err = proc.stderr.read().decode(errors="replace").strip()
            proc.wait()
            log(f"part {p['file']} got={got} want={p['size']} "
                f"curl_rc={proc.returncode} err={err[-200:]}")
            if proc.returncode != 0 or got != p["size"]:
                raise CopyFail("The download did not finish. Check the "
                               "internet cable, then try again.",
                               f"{p['file']}: got {got} of {p['size']}, "
                               f"curl rc={proc.returncode} {err[-120:]}")
            if h.hexdigest() != p["sha256"]:
                raise CopyFail("The download was damaged on the way. "
                               "Check the internet cable, then try again.",
                               f"sha256 mismatch {p['file']}")
            done += p["size"]
    except CopyFail as e:
        pending = e
    finally:
        try:
            tar.stdin.close()
        except OSError:
            pass
    tar_err = tar.stderr.read().decode(errors="replace").strip()
    tar.wait()
    log(f"tar rc={tar.returncode} err={tar_err[-300:]}")
    if pending is not None:
        raise pending
    if tar.returncode != 0:
        raise CopyFail("Copying NookOS onto the SSD stopped. "
                       "Turn the Nook off and on to try again.",
                       f"tar rc={tar.returncode} {tar_err[-200:]}")

def preflight_parts(manifest):
    """Probe every part URL (1 KB range GET) BEFORE anything is
    erased. Log XR7C3C: the whole-os release was still a draft, so
    every part 404'd -- but only after mkfs had already wiped p1/p10.
    Never format first and discover the download is missing after."""
    parts = (manifest["rootfs"]["parts"] + manifest["esp"]["parts"])
    banner("Checking the download",
           "Making sure NookOS is ready before erasing anything.")
    for i, p in enumerate(parts):
        bar(1, f"Checking the download ({i + 1} of {len(parts)})")
        ok = False
        last = ""
        for attempt in range(3):
            cmd = ["curl", "-fsL", "-r", "0-1023", "-o", "/dev/null",
                   "--connect-timeout", "20", "--max-time", "60"]
            cafile = ca_file()
            if cafile:
                cmd += ["--cacert", cafile]
            cmd.append(p["url"])
            r = subprocess.run(cmd, capture_output=True, text=True)
            log(f"preflight {p['file']} attempt {attempt + 1} "
                f"rc={r.returncode} {(r.stderr or '').strip()[-160:]}")
            if r.returncode == 0:
                ok = True
                break
            last = (r.stderr or "").strip()[-160:]
            time.sleep(3)
        if not ok:
            fail("NookOS could not be downloaded, so nothing was "
                 "erased. Check the internet cable, then try again. "
                 "If it keeps happening, send logs to Rainier.",
                 f"preflight {p['file']} failed: {last}")
    log("preflight: all parts reachable")

def _copy_attempt(disk, layout, manifest):
    """One format+copy pass. Raises CopyFail; caller may retry."""
    global _FAIL_STAGE
    p1 = f"/dev/{disk}p1"
    p10 = f"/dev/{disk}p10"
    root, esp = manifest["rootfs"], manifest["esp"]

    _FAIL_STAGE = "preparing the SSD"
    banner("Preparing the SSD", "Getting it ready for NookOS.")
    bar(1, "Preparing the SSD")
    for dev in (p1, p10):
        sh(f"umount {dev} 2>/dev/null; true")
        if _is_mounted(dev):
            raise CopyFail("The SSD is busy. Turn the Nook off and "
                           "on to try again.", f"{dev} still mounted")
    r = _run(["mkfs.ext4", "-F", "-q", "-L", "APP", "-m", "1", p1])
    if r.returncode != 0:
        raise CopyFail("The SSD could not be prepared. Turn the "
                       "Nook off and on to try again.",
                       f"mkfs.ext4 rc={r.returncode}")
    r = _run(["mkfs.vfat", "-F", "32", "-n", "EFI", p10])
    if r.returncode != 0:
        raise CopyFail("The SSD could not be prepared. Turn the "
                       "Nook off and on to try again.",
                       f"mkfs.vfat rc={r.returncode}")
    os.makedirs(TARGET_MNT, exist_ok=True)
    os.makedirs(ESP_MNT, exist_ok=True)
    r = _run(["mount", "-o", "noatime", p1, TARGET_MNT])
    if r.returncode != 0:
        raise CopyFail("The SSD could not be prepared.",
                       f"mount p1 rc={r.returncode}")
    try:
        r = _run(["mount", p10, ESP_MNT])
        if r.returncode != 0:
            raise CopyFail("The SSD could not be prepared.",
                           f"mount p10 rc={r.returncode}")
        try:
            _FAIL_STAGE = "downloading NookOS"
            banner("Copying NookOS onto the SSD",
                   f"Version {manifest['version']}  •  "
                   f"{(root['total'] + esp['total']) / 1e9:.1f} GB  •  "
                   "keep the power and cable plugged in")
            out("")
            stream_parts_to_tar(root["parts"], TARGET_MNT, "tar.zst",
                                2, 90, "Copying NookOS")
            _FAIL_STAGE = "setting up startup"
            bar(91, "Setting up startup")
            stream_parts_to_tar(esp["parts"], ESP_MNT, esp["format"],
                                91, 95, "Setting up startup", fat=True)
            _finish_target(disk, layout)
            mirror_esp_alt(disk)
        finally:
            sh("sync")
            _run(["umount", ESP_MNT], timeout=120)
    finally:
        sh("sync")
        _run(["umount", TARGET_MNT], timeout=120)


def parse_efibootmgr(text):
    """efibootmgr -v output -> {bootnum: line} for Boot#### entries."""
    entries={}
    for line in text.splitlines():
        m=re.match(r"Boot([0-9A-Fa-f]{4})\*?\s+(.*)",line)
        if m: entries[m.group(1).upper()]=m.group(2)
    return entries

def grub_cfg_text(partuuid):
    """GRUB config on APP: boot the NookOS kernel directly,
    bypassing L4TLauncher (stub17: selecting NookOS bounced
    straight back to the boot selector on the real Jetson)."""
    return (
        "set timeout=3\n"
        "set default=0\n"
        "insmod part_gpt\ninsmod ext2\ninsmod fat\n"
        "search --label APP --set=root\n"
        "menuentry 'NookOS' {\n"
        "  echo Starting NookOS\n"
        "  linux /boot/Image root=PARTUUID=" + partuuid +
        " rw rootwait rootfstype=ext4 console=ttyTCU0,115200"
        " console=tty0 fbcon=map:0 net.ifnames=0 quiet splash\n"
        "  initrd /boot/initrd\n"
        "  devicetree /boot/dtb/"
        "kernel_tegra234-p3768-0000+p3767-0005-nv-super.dtb\n"
        "}\n")

def download_grub():
    """-> bytes of standalone GRUB arm64 EFI, sha-verified."""
    if GRUB_LOCAL_PATH and os.path.isfile(GRUB_LOCAL_PATH):
        data = open(GRUB_LOCAL_PATH, "rb").read()
    else:
        ctx = ssl_context()
        with urllib.request.urlopen(GRUB_URL, timeout=120,
                                    context=ctx) as r:
            data = r.read()
    if _sha256_bytes(data) != GRUB_SHA256:
        raise CopyFail("The startup file download was damaged. "
                       "Check the internet cable, then try again.",
                       "grub sha256 mismatch")
    log(f"grub ok {len(data)} bytes")
    return data

def install_grub_boot(partuuid):
    """Write GRUB onto the mounted ESP + grub.cfg onto APP.
    ESP EFI/BOOT/BOOTAA64.efi becomes GRUB too, so even the
    generic SSD entry boots NookOS; the old L4TLauncher is
    kept as L4TLauncher.efi."""
    grub = download_grub()
    boot_dir = os.path.join(ESP_MNT, "EFI/BOOT")
    os.makedirs(boot_dir, exist_ok=True)
    old = os.path.join(boot_dir, "BOOTAA64.efi")
    keep = os.path.join(boot_dir, "L4TLauncher.efi")
    if os.path.isfile(old) and not os.path.isfile(keep):
        try:
            with open(old, "rb") as f:
                prev = f.read()
            if _sha256_bytes(prev) != GRUB_SHA256:
                with open(keep, "wb") as f:
                    f.write(prev)
                log("kept old BOOTAA64 as L4TLauncher.efi")
        except OSError as e:
            log(f"L4TLauncher keep: {e}")
    for name in ("grubaa64.efi", "BOOTAA64.efi"):
        with open(os.path.join(boot_dir, name), "wb") as f:
            f.write(grub)
    log("grub written to ESP EFI/BOOT")
    grub_dir = os.path.join(TARGET_MNT, "boot/grub")
    os.makedirs(grub_dir, exist_ok=True)
    with open(os.path.join(grub_dir, "grub.cfg"), "w") as f:
        f.write(grub_cfg_text(partuuid))
    log("grub.cfg written on APP")


def _norm_label(line):
    return re.sub(r"[^a-z0-9]", "", line.lower())

def is_nookos_entry(line):
    """Old NookOS boot option, any spelling: NookOS / Nook OS /
    nookos / NOOKOS, or a loader path naming Nook/GRUB-on-Nook."""
    low = line.lower()
    return ("nookos" in _norm_label(line)
            or "grubaa64" in low or "l4tlauncher" in low)

def is_stale_nookos_entry(line, keep_partuuids):
    """An old NookOS entry: named NookOS (any case/spacing), or
    pointing at the fallback/GRUB loader on a partition GUID
    that is NOT the current SSD ESP (old ESP after a GPT
    recreation) and is not the USB stick / SD card."""
    if is_nookos_entry(line):
        return True
    low = line.lower()
    if any(k in low for k in ("usb", "sandisk", "sd card",
                              "mmc", "http", "pxe", "network")):
        return False
    if not any(p in low for p in ("\\efi\\boot\\bootaa64.efi",
                                  "\\efi\\boot\\grubaa64.efi",
                                  "/efi/boot/bootaa64.efi")):
        return False
    guids = re.findall(r"gpt,([0-9a-f-]{8,})", low)
    if not guids:
        return False
    keep = [u.lower() for u in keep_partuuids if u]
    return not any(g in keep for g in guids)

def classify_boot_entries(entries, keep_partuuids):
    """entries {num: line} -> (keep, delete) lists of nums.
    User final direction 2027-01-02: installer deletes every
    boot option except USB stick, NookOS, and the SSD, so it
    never falls through to HTTP boot."""
    keep, delete = [], []
    for num, line in entries.items():
        low = line.lower()
        if ("nookos" in _norm_label(line) or "nvme" in low
                or "usb" in low or "sandisk" in low
                or any(u and u.lower() in low
                       for u in keep_partuuids)):
            keep.append(num)
        else:
            delete.append(num)
    return keep, delete

def _efibootmgr(args):
    r = subprocess.run(["efibootmgr"] + args, capture_output=True,
                       text=True, timeout=60)
    return r

def ensure_efi_boot_entry(disk, layout=None):
    """Fresh NookOS UEFI entry -> GRUB on the NVMe ESP, first
    in BootOrder; delete every other boot option except the
    SSD and USB stick (user final direction). Fail-soft."""
    try:
        r = sh("command -v efibootmgr")
        if r.returncode != 0:
            log("efibootmgr missing; boot entry not set"); return
        r = _efibootmgr(["-v"])
        log(f"efibootmgr rc={r.returncode}")
        if r.returncode != 0:
            log("efivars unavailable; boot entry not set"); return
        log("efibootmgr before: " + " | ".join(r.stdout.splitlines()))
        keep_uuids = []
        if layout:
            keep_uuids = [layout[n]["partuuid"]
                          for n in (1, 10, 13) if layout.get(n)]
        # ALWAYS remove the OLD NookOS boot option(s) first --
        # both Fix startup and full install, regardless of the
        # Clean-up toggle (user 2027-01-02). Any spelling
        # (NookOS/Nook OS/nookos) and entries pointing at an
        # old ESP GUID. Verify by re-listing; retry survivors.
        for attempt in range(2):
            entries = parse_efibootmgr(_efibootmgr(["-v"]).stdout)
            stale = [n for n, line in entries.items()
                     if is_stale_nookos_entry(line, keep_uuids)]
            if not stale:
                break
            for num in stale:
                rr = _efibootmgr(["-b", num, "-B"])
                log(f"deleted old NookOS Boot{num} "
                    f"({entries[num][:80]}) rc={rr.returncode}")
        entries = parse_efibootmgr(_efibootmgr(["-v"]).stdout)
        survivors = [n for n, line in entries.items()
                     if is_stale_nookos_entry(line, keep_uuids)]
        log(f"old NookOS entries remaining: {survivors}")
        # A stale BootNext would override BootOrder once.
        rr = _efibootmgr(["-N"])
        log(f"cleared BootNext rc={rr.returncode}")
        r = _efibootmgr(["-c", "-d", f"/dev/{disk}", "-p", "10",
                         "-L", "NookOS",
                         "-l", "\\EFI\\BOOT\\grubaa64.efi"])
        log(f"efibootmgr create rc={r.returncode} "
            f"{(r.stderr or '').strip()[-200:]}")
        entries = parse_efibootmgr(
            _efibootmgr(["-v"]).stdout or r.stdout)
        # Pick the FRESH entry: current ESP GUID + GRUB loader.
        # Never the first NookOS-looking line (could be a stale
        # survivor). Delete any other NookOS entry again so
        # exactly one remains.
        esp_pu = (layout[10]["partuuid"].lower()
                  if layout and layout.get(10) else "")
        num = None
        for n, line in entries.items():
            low = line.lower()
            if (is_nookos_entry(line) and "grubaa64" in low
                    and (not esp_pu or esp_pu in low)):
                num = n
                break
        if num is None:
            for n, line in entries.items():
                if is_nookos_entry(line) and n not in survivors:
                    num = n
                    break
        if num:
            log(f"fresh NookOS entry Boot{num}: {entries[num]}")
            for n, line in list(entries.items()):
                if n != num and is_stale_nookos_entry(
                        line, keep_uuids):
                    rr = _efibootmgr(["-b", n, "-B"])
                    log(f"deleted duplicate old NookOS Boot{n} "
                        f"rc={rr.returncode}")
                    del entries[n]
        keep, delete = classify_boot_entries(entries, keep_uuids)
        log(f"boot cleanup toggle: {BOOT_CLEANUP}")
        if not BOOT_CLEANUP:
            delete = []
        for n in delete:
            if n == num:
                continue
            rr = _efibootmgr(["-b", n, "-B"])
            log(f"deleted boot entry Boot{n} ({entries[n][:80]}) "
                f"rc={rr.returncode}")
        log(f"boot entries kept={keep} deleted={delete}")
        if num:
            if not BOOT_CLEANUP:
                keep = list(entries)
            ssd = [n for n in keep if n != num
                   and ("nvme" in entries[n].lower()
                        or any(u.lower() in entries[n].lower()
                               for u in keep_uuids))]
            usb = [n for n in keep if n != num and n not in ssd]
            order = [num] + ssd + usb
            r = _efibootmgr(["-o", ",".join(order)])
            log(f"BootOrder {order} rc={r.returncode}")
        r = _efibootmgr(["-v"])
        log("efibootmgr after: " + " | ".join(r.stdout.splitlines()))
    except Exception as e:
        log(f"ensure_efi_boot_entry: {e}")

def mirror_esp_alt(disk):
    """Copy ESP contents to esp_alt p13 too (best effort)."""
    try:
        p13 = f"/dev/{disk}p13"
        if not os.path.exists(p13):
            return
        sh(f"umount {p13} 2>/dev/null; true")
        r = _run(["mkfs.vfat", "-F", "32", "-n", "EFI", p13])
        if r.returncode != 0:
            log("esp_alt mkfs failed"); return
        os.makedirs("/run/nook-esp-alt", exist_ok=True)
        r = _run(["mount", p13, "/run/nook-esp-alt"])
        if r.returncode != 0:
            log("esp_alt mount failed"); return
        try:
            sh(f"cp -r {ESP_MNT}/. /run/nook-esp-alt/ 2>/dev/null; true")
            sh("sync")
            log("esp_alt mirrored")
        finally:
            _run(["umount", "/run/nook-esp-alt"], timeout=120)
    except Exception as e:
        log(f"mirror_esp_alt: {e}")

def _finish_target(disk, layout):
    """UUID fixups + machine-id reset on the mounted target."""
    global _FAIL_STAGE
    _FAIL_STAGE = "finishing touches"
    bar(96, "Finishing touches")
    p1, p10 = f"/dev/{disk}p1", f"/dev/{disk}p10"
    root_uuid = _blkid_value(p1, "UUID")
    esp_uuid = _blkid_value(p10, "UUID")
    partuuid = layout[1]["partuuid"]
    log(f"ids root_uuid={root_uuid} esp_uuid={esp_uuid} "
        f"partuuid={partuuid} labels="
        f"{_blkid_value(p1, 'LABEL')}/{_blkid_value(p10, 'LABEL')}")
    if not root_uuid or not esp_uuid:
        raise CopyFail("Finishing touches failed. Turn the Nook "
                       "off and on to try again.",
                       "missing fs UUID after mkfs")

    extlinux = os.path.join(TARGET_MNT, "boot/extlinux/extlinux.conf")
    if not os.path.isfile(extlinux):
        raise CopyFail("The downloaded NookOS is missing its startup "
                       "file. Send logs to Rainier.",
                       "no boot/extlinux/extlinux.conf in rootfs")
    with open(extlinux) as f:
        text = f.read()
    try:
        text = rewrite_extlinux(text, partuuid)
    except ValueError as e:
        raise CopyFail("The downloaded NookOS startup file is not "
                       "right. Send logs to Rainier.", str(e))
    for ref in extlinux_referenced_files(text):
        if not os.path.isfile(os.path.join(TARGET_MNT, ref)):
            raise CopyFail("The downloaded NookOS is missing a "
                           "startup file. Send logs to Rainier.",
                           f"extlinux references missing {ref}")
    with open(extlinux, "w") as f:
        f.write(text)
    log("extlinux root=PARTUUID set")
    # Boot chain verification + perms: root must be traversable
    # (rootfs tar ./ was 0700), boot files readable, ESP loader
    # present. Missing any -> plain fail, never reboot into the
    # recovery-partition fallback.
    for d in (TARGET_MNT, os.path.join(TARGET_MNT,"boot"),
              os.path.join(TARGET_MNT,"boot/extlinux")):
        try: os.chmod(d,0o755)
        except OSError as e: log(f"chmod {d}: {e}")
    for rel in ("boot/Image","boot/initrd",
                "boot/extlinux/extlinux.conf"):
        fp=os.path.join(TARGET_MNT,rel)
        if not os.path.isfile(fp) or os.path.getsize(fp)==0:
            raise CopyFail("The downloaded NookOS is missing a "
                           "startup file. Send logs to Rainier.",
                           f"missing/empty {rel}")
        try: os.chmod(fp,0o644)
        except OSError: pass
        log(f"boot file ok {rel} {os.path.getsize(fp)}")
    esp_efi=os.path.join(ESP_MNT,"EFI/BOOT/BOOTAA64.efi")
    if not os.path.isfile(esp_efi) or os.path.getsize(esp_efi)==0:
        raise CopyFail("The downloaded NookOS is missing its "
                       "startup loader. Send logs to Rainier.",
                       "no EFI/BOOT/BOOTAA64.efi on ESP")
    log(f"boot file ok EFI/BOOT/BOOTAA64.efi {os.path.getsize(esp_efi)}")
    # Extra extlinux copy on ESP (some L4TLauncher builds look
    # there first); harmless if ignored.
    try:
        esp_ext=os.path.join(ESP_MNT,"extlinux")
        os.makedirs(esp_ext,exist_ok=True)
        with open(os.path.join(esp_ext,"extlinux.conf"),"w") as f:
            f.write(text)
        log("extlinux also copied to ESP")
    except OSError as e:
        log(f"ESP extlinux copy: {e}")
    install_grub_boot(partuuid)
    ensure_efi_boot_entry(disk, layout)

    os.makedirs(os.path.join(TARGET_MNT, "boot/efi"), exist_ok=True)
    fstab = os.path.join(TARGET_MNT, "etc/fstab")
    old = ""
    if os.path.isfile(fstab):
        with open(fstab) as f:
            old = f.read()
    with open(fstab, "w") as f:
        f.write(rewrite_fstab(old, root_uuid, esp_uuid))
    log("fstab UUIDs set")

    for base in (ESP_MNT, TARGET_MNT):
        for rel in ("EFI/BOOT/grub.cfg", "boot/grub/grub.cfg",
                    "grub/grub.cfg"):
            path = os.path.join(base, rel)
            if os.path.isfile(path):
                with open(path) as f:
                    cfg = f.read()
                fixed = rewrite_grub_cfg(cfg, root_uuid, partuuid)
                if fixed != cfg:
                    with open(path, "w") as f:
                        f.write(fixed)
                    log(f"grub.cfg root fixed: {path}")

    # Fresh identity on first boot (systemd regenerates an empty
    # machine-id; dbus follows it).
    mid = os.path.join(TARGET_MNT, "etc/machine-id")
    with open(mid, "w") as f:
        f.write("")
    dbus_mid = os.path.join(TARGET_MNT, "var/lib/dbus/machine-id")
    try:
        if os.path.islink(dbus_mid) or os.path.exists(dbus_mid):
            os.unlink(dbus_mid)
    except OSError as e:
        log(f"dbus machine-id reset: {e}")
    bar(99, "Finishing touches")

def _reboot_now():
    sh("sync")
    os.system("sync; reboot -f || reboot")
    time.sleep(3600)  # never fall through to subiquity


def detect_existing_nookos(disk, layout):
    """True if p1 already holds an installed NookOS (so we can
    repair startup without erasing/recopying everything)."""
    if validate_partition_layout(layout):
        return False
    p1 = f"/dev/{disk}p1"
    os.makedirs(TARGET_MNT, exist_ok=True)
    sh(f"umount {TARGET_MNT} 2>/dev/null; true")
    r = sh(f"mount -o ro {p1} {TARGET_MNT} 2>/dev/null")
    if r.returncode != 0:
        log("detect existing: p1 mount ro failed")
        return False
    try:
        ok = (os.path.isfile(os.path.join(TARGET_MNT, "boot/Image"))
              and os.path.isfile(os.path.join(
                  TARGET_MNT, "etc/nookos/VERSION")))
        log(f"detect existing NookOS: {ok}")
        return ok
    finally:
        sh(f"umount {TARGET_MNT} 2>/dev/null; true")

def repair_boot(disk, layout):
    """Fix startup on an already-installed NookOS. No erase,
    no recopy: rewrite extlinux/fstab/grub, fresh NookOS boot
    entry, mirror esp_alt, reboot.
    Never returns."""
    global _FAIL_STAGE
    _FAIL_STAGE = "fixing startup"
    banner("Fixing startup",
           "Keeping everything on the SSD. One moment.")
    bar(10, "Fixing startup")
    p1, p10 = f"/dev/{disk}p1", f"/dev/{disk}p10"
    os.makedirs(TARGET_MNT, exist_ok=True)
    os.makedirs(ESP_MNT, exist_ok=True)
    for dev in (p1, p10):
        sh(f"umount {dev} 2>/dev/null; true")
    r = _run(["mount", "-o", "noatime", p1, TARGET_MNT])
    if r.returncode != 0:
        fail("The SSD could not be opened. Send logs to Rainier.",
             "repair mount p1 failed")
    try:
        r = _run(["mount", p10, ESP_MNT])
        if r.returncode != 0:
            # ESP filesystem itself is broken: reformat ONLY the
            # small startup partition, never the SSD data.
            log("repair: ESP mount failed, reformatting p10 only")
            r = _run(["mkfs.vfat", "-F", "32", "-n", "EFI", p10])
            r = _run(["mount", p10, ESP_MNT])
            if r.returncode != 0:
                fail("Startup could not be fixed. "
                     "Send logs to Rainier.",
                     "repair mount p10 failed after mkfs")
        try:
            bar(50, "Fixing startup")
            _finish_target(disk, layout)
            mirror_esp_alt(disk)
        except CopyFail as e:
            fail(e.plain, e.detail)
        finally:
            sh("sync")
            _run(["umount", ESP_MNT], timeout=120)
    finally:
        sh("sync")
        _run(["umount", TARGET_MNT], timeout=120)
    banner("Startup fixed",
           "Pull the USB stick out. Restarting into NookOS now.")
    bar(100, "Startup fixed")
    time.sleep(3)
    _reboot_now()

def copy_install(disk, raw_manifest):
    """Whole-OS copy mode. Never returns: reboots on success,
    plain fail screen (+ Send logs) on any failure."""
    global _FAIL_STAGE
    _FAIL_STAGE = "checking the SSD"
    try:
        manifest = parse_whole_os_manifest(raw_manifest)
    except ValueError as e:
        log(f"whole-os manifest invalid: {e}")
        fail("The NookOS download list is not right. "
             "Send logs to Rainier, then try again later.", str(e))
    log(f"whole-os version={manifest['version']} "
        f"rootfs_parts={len(manifest['rootfs']['parts'])} "
        f"rootfs_total={manifest['rootfs']['total']} "
        f"esp_parts={len(manifest['esp']['parts'])}")
    for tool in ("curl", "tar", "zstd", "mkfs.ext4", "mkfs.vfat",
                 "blkid", "lsblk", "mount", "umount"):
        r = sh(f"command -v {tool}")
        log(f"tool {tool}: {r.stdout.strip() or 'MISSING'}")
        if r.returncode != 0:
            fail("This installer stick is missing a tool it needs. "
                 "Send logs to Rainier.", f"missing {tool}")
    layout = read_partition_layout(disk, rescan=True)
    log("layout: " + json.dumps(layout, sort_keys=True))
    problems = validate_partition_layout(layout)
    root, esp = manifest["rootfs"], manifest["esp"]
    ensure_dns()
    preflight_parts(manifest)  # before anything erased: XR7C3C
    if problems:
        # ZJGWPY: partition table gone entirely. Erase was already
        # confirmed and the download is proven reachable, so
        # recreate the L4T layout instead of refusing.
        log("layout invalid (" + "; ".join(problems[:4])
            + "); recreating")
        banner("Setting up the SSD",
               "Preparing it for NookOS.")
        try:
            layout = create_l4t_layout(disk)
        except CopyFail as e:
            fail(e.plain, e.detail)
        problems = validate_partition_layout(layout)
    if not problems:
        if root["uncompressed_size"] > layout[1]["size"] * 0.95:
            problems.append(
                f"rootfs {root['uncompressed_size']} does not fit "
                f"p1 {layout[1]['size']}")
        if esp["uncompressed_size"] > layout[10]["size"]:
            problems.append(
                f"esp {esp['uncompressed_size']} does not fit "
                f"p10 {layout[10]['size']}")
    if problems:
        fail("This SSD is not set up the way NookOS needs, so "
             "nothing was erased. Send logs to Rainier.",
             "; ".join(problems))
    last = None
    for attempt in range(3):
        try:
            if attempt:
                banner("Trying again",
                       f"Try {attempt + 1} of 3. Keep the power "
                       "and cable plugged in.")
                time.sleep(2)
            _copy_attempt(disk, layout, manifest)
            break
        except CopyFail as e:
            last = e
            log(f"copy attempt {attempt + 1} failed: {e.plain} "
                f"[{e.detail}]")
            sh(f"umount {ESP_MNT} 2>/dev/null; "
               f"umount {TARGET_MNT} 2>/dev/null; true")
            time.sleep(3)
        except Exception as e:
            import traceback
            log("copy unexpected:\n" + traceback.format_exc())
            fail("Something went wrong while copying NookOS. "
                 "Turn the Nook off and on to try again.", str(e)[:200])
    else:
        fail(last.plain if last else "Copying NookOS failed.",
             last.detail if last else "")
    bar(100, "Done")
    banner("Done! Restarting your Nook", "NookOS is installed.")
    if GUI is not None:
        GUI.lines = ["Your Nook should start up by itself.",
                     "Leave the power plugged in.",
                     "You can take the USB stick out now."]
        GUI.buttons = []
        GUI.footer = ""
        GUI.draw()
    else:
        out("   Your Nook should start up by itself.")
        out("   You can take the USB stick out now.")
    time.sleep(5)
    _reboot_now()


# ---------- USB microphone test ----------
# Kernel has CONFIG_SND_USB_AUDIO=y; arecord + libasound (noble
# arm64) are added to the installer layer for this. The installed
# system already gets alsa-utils via jetsoniso-pkgs. This test is
# friendly-only: it never blocks or fails the install.
def find_mic():
    """-> (card, device, label) of a capture device, USB first,
    or None. Uses arecord -l, falls back to /proc/asound."""
    cands = []
    try:
        r = subprocess.run(["arecord", "-l"], capture_output=True,
                           text=True, timeout=10)
        for line in r.stdout.splitlines():
            m = re.match(r"card (\d+): (\S+) \[([^\]]*)\], device (\d+):"
                         r" ([^\[]*)\[([^\]]*)\]", line)
            if m:
                label = (m.group(3) + " " + m.group(6)).strip()
                cands.append((int(m.group(1)), int(m.group(4)), label))
    except (OSError, subprocess.TimeoutExpired) as e:
        log(f"arecord -l fail {e}")
    if not cands:
        try:
            for name in sorted(os.listdir("/dev/snd")):
                m = re.match(r"pcmC(\d+)D(\d+)c$", name)
                if m:
                    cands.append((int(m.group(1)), int(m.group(2)),
                                  "microphone"))
        except OSError:
            pass
    if not cands:
        return None
    def is_usb(c):
        if "usb" in c[2].lower():
            return True
        try:
            real = os.path.realpath(f"/sys/class/sound/card{c[0]}/device")
            return "/usb" in real
        except OSError:
            return False
    cands.sort(key=lambda c: (0 if is_usb(c) else 1, c[0], c[1]))
    log(f"mic candidates={cands}")
    return cands[0]

def pcm_level(chunk):
    """S16_LE mono chunk -> (rms, level 0..1 on a -60..0 dB scale)."""
    import math, struct
    n = len(chunk) // 2
    if n == 0:
        return 0.0, 0.0
    samples = struct.unpack(f"<{n}h", chunk[:n * 2])
    rms = math.sqrt(sum(s * s for s in samples) / n)
    if rms <= 1:
        return rms, 0.0
    db = 20 * math.log10(rms / 32768.0)
    return rms, max(0.0, min(1.0, (db + 60) / 60))

def _mic_meter_draw(level, peak):
    def draw(gui, x, y, w):
        c, f = gui.back, gui.font
        c.rounded_rect(x, y, w, 44, 22, _C_TRACK)
        if level > 0.01:
            col = _C_GREEN if level < 0.75 else \
                (_C_AMBER if level < 0.92 else _C_RED)
            c.rounded_rect(x, y, max(44, int(w * level)), 44, 22, col)
        px = x + int(w * max(0.0, min(1.0, peak)))
        c.fill_rect(min(px, x + w - 5), y - 6, 5, 56, _C_INK)
        return 58
    return draw

def mic_test(seconds=8):
    """Friendly mic check. Auto-continues; ENTER/S skips. Any
    problem at all -> log it and carry on with the install."""
    # libasound was added to the installer layer after ld.so.cache
    # was built; make sure arecord can find it.
    os.environ["LD_LIBRARY_PATH"] = "/usr/lib/aarch64-linux-gnu" + \
        (":" + os.environ["LD_LIBRARY_PATH"]
         if os.environ.get("LD_LIBRARY_PATH") else "")
    try:
        _mic_test(seconds)
    except Exception as e:
        log(f"mic test skipped ({type(e).__name__}: {e})")

def _mic_test(seconds):
    import select
    deadline = time.time() + seconds
    mic = find_mic()
    proc = None
    level = peak = 0.0
    heard = False
    while time.time() < deadline:
        left = max(0, int(deadline - time.time() + 0.99))
        if mic is None:
            if GUI is not None:
                GUI.title = "Microphone"
                GUI.sub = ("No microphone found yet. Plug in a USB "
                           "microphone, or tap Skip - "
                           "you can add one later.")
                GUI.lines = []
                GUI.extra = _mic_meter_draw(0.0, 0.0)
                GUI.buttons = [("skip", "Skip", _C_TEAL)]
                GUI.footer = f"Continuing by itself in {left}s"
                GUI.progress = None
                GUI.draw()
            else:
                out("\033[1A\033[2K   No microphone found. Plug in a USB "
                    f"mic, or press ENTER to skip ({left}s)")
            if GUI is not None:
                ev = GUI.wait_event(timeout=0.5)
                key = ev[1] if ev[0] == "key" else None
                if ev[0] == "tap" and GUI.hit_id(ev[1], ev[2]) == "skip":
                    GUI.buttons = []
                    return
            else:
                key = _text_key(timeout=0.5)
            if key in ("enter", "s", "S"):
                if GUI is not None: GUI.buttons = []
                return
            mic = find_mic()
            continue
        if proc is None:
            card, dev, label = mic
            log(f"mic test on hw:{card},{dev} {label}")
            try:
                proc = subprocess.Popen(
                    ["arecord", "-D", f"hw:{card},{dev}", "-f", "S16_LE",
                     "-r", "16000", "-c", "1", "-t", "raw", "-q"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError as e:
                log(f"arecord start fail {e}")
                return
            if GUI is None:
                banner("Microphone test",
                       f"Found: {label}. Say something!")
                out("   Press ENTER when you are done.")
        # read ~0.1 s of audio without blocking the keyboard
        r, _, _ = select.select([proc.stdout], [], [], 0.15)
        if r:
            chunk = os.read(proc.stdout.fileno(), 6400)
            if chunk:
                _rms, level = pcm_level(chunk)
                peak = max(peak * 0.98, level)
                heard = heard or level > 0.25
            elif proc.poll() is not None:
                log(f"arecord exited rc={proc.returncode}")
                break
        if GUI is not None:
            GUI.title = "Microphone test"
            GUI.sub = "Say something - the bar should move!"
            GUI.lines = [f"Found: {mic[2]}"] if mic[2] else []
            if heard:
                GUI.lines.append("We can hear you. Nice!")
            GUI.extra = _mic_meter_draw(level, peak)
            GUI.buttons = [("skip", "Done", _C_TEAL)]
            GUI.footer = f"Continuing by itself in {left}s"
            GUI.progress = None
            GUI.draw()
            ev = GUI.wait_event(timeout=0.05)
            key = ev[1] if ev[0] == "key" else None
            if ev[0] == "tap" and GUI.hit_id(ev[1], ev[2]) == "skip":
                key = "enter"
        else:
            filled = int(level * 40)
            try:
                with open(TTY, "w") as f:
                    f.write("\r   [" + "#" * filled + "-" * (40 - filled)
                            + f"] {left}s   ")
            except OSError:
                pass
            key = _text_key(timeout=0.05)
        if key in ("enter", "s", "S"):
            break
    if proc is not None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    if GUI is not None:
        GUI.buttons = []
    log(f"mic test done heard={heard} peak={peak:.2f}")
    if mic is not None:
        msg = "Microphone works!" if heard else \
            "Microphone found (we did not hear much, that is OK)."
        if GUI is not None:
            GUI.set_screen("Microphone", msg)
            GUI.footer = "Continuing..."
            GUI.draw()
            time.sleep(1.2)
        else:
            banner("Microphone", msg)
            time.sleep(1)

def _text_key(timeout=0.2):
    """One keypress from tty1 in text mode (raw, restored after)."""
    import select, termios
    try:
        fd = os.open(TTY, os.O_RDWR)
    except OSError:
        time.sleep(timeout)
        return None
    old = termios.tcgetattr(fd)
    try:
        new = termios.tcgetattr(fd)
        new[3] = new[3] & ~(termios.ICANON | termios.ECHO)
        new[6][termios.VMIN] = 0
        new[6][termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSADRAIN, new)
        r, _, _ = select.select([fd], [], [], timeout)
        if not r:
            return None
        data = os.read(fd, 8)
        if data[:1] in (b"\r", b"\n"):
            return "enter"
        return data.decode("utf-8", "ignore")[:1] or None
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        os.close(fd)

# ---------- graphical Wi-Fi picker / inputs (touch first) ----------
def gui_pick_wifi(nets):
    """Tap a network row (or arrow keys + ENTER). Big Look again /
    Use a cable buttons. Returns the same choice strings the text
    flow uses."""
    sel, typed = 0, ""
    while True:
        def draw_list(gui, x, y, w, sel=sel):
            c, f = gui.back, gui.font
            row_h = max(52, f.h * gui.body_scale + 18)
            max_rows = max(3, (gui.h - y - 120) // (row_h + 6))
            start = min(max(0, sel - max_rows + 1),
                        max(0, len(nets) - max_rows))
            cy = y
            if not nets:
                c.text(x, cy, "No networks found yet.", _C_MUTED,
                       gui.body_scale, f)
                cy += row_h
            for i in range(start, min(len(nets), start + max_rows)):
                net = nets[i]
                pressed = gui.pressed_id == f"net:{i}"
                c.rounded_rect(x, cy, w, row_h, 16,
                               _C_TEAL if pressed else
                               _C_PILL if i == sel else _C_TRACK)
                lock = "" if wifi_security(net["flags"]) == "open" \
                    else " (locked)"
                label = f"{_sanitize(net['ssid'])}{lock}"
                maxc = max(8, (w - 140) // (f.w * gui.body_scale))
                c.text(x + 20, cy + (row_h - f.h * gui.body_scale) // 2,
                       label[:maxc], _C_WHITE if pressed else _C_INK,
                       gui.body_scale, f)
                bars = 4 if net["signal"] >= -50 else \
                    3 if net["signal"] >= -60 else \
                    2 if net["signal"] >= -70 else 1
                bx = x + w - 100
                for b in range(4):
                    bh = 8 + b * 8
                    c.fill_rect(bx + b * 20, cy + row_h - 12 - bh, 13, bh,
                                _C_WHITE if pressed else
                                _C_TEAL if b < bars else _C_MUTED)
                gui.hit.append((x, cy, w, row_h, f"net:{i}"))
                cy += row_h + 6
            return cy - y
        GUI.title = "Tap your Wi-Fi network"
        GUI.sub = "Tap the name of your home Wi-Fi."
        GUI.lines = []
        GUI.progress = None
        GUI.extra = draw_list
        GUI.buttons = [("rescan", "Look again", _C_TEAL_D),
                       ("cable", "Use a cable", _C_MUTED)]
        GUI.footer = "" if GUI.has_touch else "Keyboard: arrows + ENTER, or tap"
        GUI.draw()
        ev = GUI.wait_event()
        if ev[0] == "tap":
            hid = GUI.hit_id(ev[1], ev[2])
            if hid == "rescan":
                GUI.buttons = []
                return "r"
            if hid == "cable":
                GUI.buttons = []
                return "cable"
            if hid and hid.startswith("net:"):
                GUI.buttons = []
                return str(int(hid[4:]) + 1)
            continue
        key = ev[1] if ev[0] == "key" else None
        if key == "up":
            sel = (sel - 1) % max(1, len(nets)); typed = ""
        elif key == "down":
            sel = (sel + 1) % max(1, len(nets)); typed = ""
        elif key == "enter":
            GUI.buttons = []
            if typed.isdigit() and 1 <= int(typed) <= len(nets):
                return typed
            return str(sel + 1) if nets else "r"
        elif key in ("r", "R"):
            GUI.buttons = []
            return "r"
        elif key in ("e", "E"):
            GUI.buttons = []
            return "cable"
        elif key and key.isdigit():
            typed = (typed + key)[-2:]
            if typed.isdigit() and 1 <= int(typed) <= len(nets):
                sel = int(typed) - 1
        elif key == "backspace":
            typed = typed[:-1]

def gui_read_line(prompt):
    text = ""
    while True:
        GUI.footer = _sanitize(prompt) + " " + text + "_"
        GUI.draw()
        ev = GUI.wait_event()
        key = ev[1] if ev[0] == "key" else None
        if key == "enter":
            return text.strip()
        if key == "backspace":
            text = text[:-1]
        elif key and len(key) == 1 and key >= " ":
            text += key

_KB_ROWS = {
    "abc": ["qwertyuiop", "asdfghjkl", "zxcvbnm"],
    "ABC": ["QWERTYUIOP", "ASDFGHJKL", "ZXCVBNM"],
    "123": ["1234567890", "-_+=/\\|~`", ".,:;!?@#", "$%^&*()[]"],
}

def gui_read_password(ssid):
    """On-screen keyboard with big keys; physical keyboard also works.
    Password shows as dots unless Show is tapped. Never saved."""
    text, mode, show = "", "abc", False
    while True:
        def draw_kb(gui, x, y, w, text=text, mode=mode, show=show):
            c, f = gui.back, gui.font
            # password field
            c.rounded_rect(x, y, w, 46, 14, _C_PILL)
            shown = text if show else "*" * len(text)
            if not text:
                c.text(x + 18, y + 12, "Tap the password...", _C_MUTED,
                       gui.body_scale, f)
            else:
                maxc = max(8, (w - 36) // (f.w * gui.body_scale))
                c.text(x + 18, y + 12, shown[-maxc:], _C_INK,
                       gui.body_scale, f)
            cy = y + 54
            rows = _KB_ROWS[mode]
            key_h = max(32, min(54, (gui.h - cy - 140) // (len(rows) + 1)))
            for row in rows:
                kw = w // 10
                start_x = x + (w - kw * len(row)) // 2
                for i, ch in enumerate(row):
                    kx = start_x + i * kw
                    pressed = gui.pressed_id == "key:" + ch
                    c.rounded_rect(kx + 3, cy, kw - 6, key_h - 6, 12,
                                   _C_TEAL if pressed else _C_TRACK)
                    tw = c.text_w(ch, gui.body_scale, f)
                    c.text(kx + (kw - tw) // 2,
                           cy + (key_h - 6 - f.h * gui.body_scale) // 2,
                           ch, _C_WHITE if pressed else _C_INK,
                           gui.body_scale, f)
                    gui.hit.append((kx, cy, kw, key_h, "key:" + ch))
                cy += key_h
            # bottom key row: shift / symbols / space / delete
            specials = [("shift", "ABC" if mode == "abc" else "abc"),
                        ("symbols", "123" if mode != "123" else "abc"),
                        ("space", "space"), ("delete", "Delete")]
            widths = [0.18, 0.18, 0.40, 0.24]
            kx = x
            for (sid, label), frac in zip(specials, widths):
                kw = int(w * frac)
                pressed = gui.pressed_id == sid
                c.rounded_rect(kx + 3, cy, kw - 6, key_h - 6, 12,
                               _C_TEAL if pressed else _C_PILL)
                tw = c.text_w(label, gui.body_scale, f)
                c.text(kx + (kw - tw) // 2,
                       cy + (key_h - 6 - f.h * gui.body_scale) // 2,
                       label, _C_WHITE if pressed else _C_TEAL_D,
                       gui.body_scale, f)
                gui.hit.append((kx, cy, kw, key_h, sid))
                kx += kw
            return cy + key_h - y
        GUI.compact = True
        GUI.title = "Wi-Fi password"
        GUI.sub = f"Password for {_sanitize(ssid)} - tap the keys"
        GUI.lines = []
        GUI.progress = None
        GUI.extra = draw_kb
        GUI.buttons = [("back", "Back", _C_MUTED),
                       ("show", "Hide" if show else "Show", _C_TEAL_D),
                       ("connect", "Connect", _C_GREEN)]
        GUI.footer = ""
        GUI.draw()
        ev = GUI.wait_event()
        if ev[0] == "tap":
            hid = GUI.hit_id(ev[1], ev[2])
            if hid == "connect":
                GUI.buttons = []; GUI.compact = False
                return text
            if hid == "back":
                GUI.buttons = []; GUI.compact = False
                return ""
            if hid == "show":
                show = not show
            elif hid == "shift":
                mode = "ABC" if mode == "abc" else "abc"
            elif hid == "symbols":
                mode = "123" if mode != "123" else "abc"
            elif hid == "space":
                text += " "
            elif hid == "delete":
                text = text[:-1]
            elif hid and hid.startswith("key:"):
                text += hid[4:]
            continue
        key = ev[1] if ev[0] == "key" else None
        if key == "enter":
            GUI.buttons = []; GUI.compact = False
            return text
        if key == "esc":
            GUI.buttons = []; GUI.compact = False
            return ""
        if key == "backspace":
            text = text[:-1]
        elif key and len(key) == 1 and key >= " ":
            text += key

def confirm_time():
    """Show the date/time found over the network and ask the user to
    confirm it before downloading. 'Not correct' re-syncs over NTP/HTTP
    and asks again; after that, Continue anyway avoids a dead end."""
    for attempt in range(3):
        # Clock stays UTC internally (certificates); display Pacific.
        try:
            from zoneinfo import ZoneInfo
            import datetime
            pac = datetime.datetime.now(datetime.timezone.utc).astimezone(
                ZoneInfo("America/Los_Angeles"))
            shown = pac.strftime("%A, %B %d, %Y")
            shown_time = pac.strftime("%I:%M %p Pacific").lstrip("0")
        except Exception:
            shown = time.strftime("%A, %B %d, %Y", time.gmtime())
            shown_time = time.strftime("%I:%M %p Pacific", time.gmtime()).lstrip("0")
        log(f"time confirm attempt {attempt}: {shown} {shown_time}")
        if GUI is not None:
            try:
                GUI.set_screen("Is this date and time correct?",
                               "Found over the network")
                GUI.lines = [shown, shown_time, "",
                             "Pacific time, wherever you are."]
                GUI.buttons = [("wrong", "Not correct", _C_MUTED),
                               ("right", "Yes, that's right", _C_GREEN)]
                if attempt == 2:
                    GUI.buttons = [("wrong", "Try again", _C_MUTED),
                                   ("right", "Continue anyway", _C_GREEN)]
                GUI.footer = "Tap Yes to start downloading"
                GUI.draw()
                while True:
                    ev = GUI.wait_event()
                    if ev[0] == "tap":
                        hid = GUI.hit_id(ev[1], ev[2])
                        if hid in ("right", "wrong"):
                            GUI.buttons = []; GUI.footer = ""
                            if hid == "right":
                                return True
                            break
                    if ev == ("key", "enter"):
                        GUI.buttons = []; GUI.footer = ""
                        return True
                    if ev == ("key", "esc"):
                        GUI.buttons = []; GUI.footer = ""
                        break
            except Exception as e:
                _gui_fail_off(f"time confirm {e}")
        else:
            banner("Is this date and time correct?",
                   f"{shown}  {shown_time} (found over the network)")
            out("   Pacific time, wherever you are.")
            try:
                with open(TTY, "r") as f:
                    out("   Press ENTER if correct, or type n and ENTER if not:")
                    ans = f.readline().strip().lower()
            except OSError:
                return True
            if ans != "n":
                return True
        sync_time()
    return True

def gui_welcome():
    GUI.set_screen("Welcome to NookOS",
                   "Let's set up your Nook. This takes a few minutes.")
    GUI.lines = ["You will tap your Wi-Fi, type its password,",
                 "and NookOS will download and install itself."]
    GUI.buttons = [("start", "Tap to start", _C_TEAL)]
    GUI.footer = "Touchscreen ready - just tap"
    GUI.draw()
    while True:
        ev = GUI.wait_event()
        if ev[0] == "tap" and GUI.hit_id(ev[1], ev[2]) == "start":
            break
        if ev == ("key", "enter"):
            break
    GUI.buttons = []


def _cleanup_button():
    return ("cleanup",
            "Clean up boot menu: " + ("ON" if BOOT_CLEANUP else "OFF"),
            _C_TEAL if BOOT_CLEANUP else _C_MUTED)

def gui_confirm_erase(size, name):
    """True = erase and install, False = cancelled."""
    GUI.set_screen("Install NookOS on this SSD?",
                   f"Found inside your Nook: {size} SSD ({name})")
    GUI.lines = ["Everything on that SSD will be erased.",
                 "Clean up boot menu removes other boot options,",
                 "keeping only NookOS, the SSD and this USB stick."]
    GUI.footer = "Tap Erase and install only if you are sure"
    while True:
        GUI.buttons = [("cancel", "Cancel", _C_MUTED),
                       _cleanup_button(),
                       ("erase", "Erase and install", _C_RED)]
        GUI.draw()
        ev = GUI.wait_event()
        if ev[0] == "tap":
            hid = GUI.hit_id(ev[1], ev[2])
            if hid == "cleanup":
                globals().__setitem__("BOOT_CLEANUP", not BOOT_CLEANUP)
                log(f"boot cleanup toggle -> {BOOT_CLEANUP}")
                continue
            if hid in ("erase", "cancel"):
                GUI.buttons = []
                return hid == "erase"
        if ev == ("key", "enter"):
            GUI.buttons = []
            return True
        if ev == ("key", "esc"):
            GUI.buttons = []
            return False



def gui_repair_or_erase(size, name):
    """'repair' = fix startup keep everything, 'erase' = reinstall,
    None = cancelled."""
    GUI.set_screen("NookOS is already on this SSD",
                   f"Found inside your Nook: {size} SSD ({name})")
    GUI.lines = ["Fix startup keeps everything and just repairs",
                 "the boot menu. Erase installs NookOS again.",
                 "Clean up boot menu removes other boot options."]
    GUI.footer = "Tap Fix startup to keep everything"
    while True:
        GUI.buttons = [("cancel", "Cancel", _C_MUTED),
                       _cleanup_button(),
                       ("erase", "Erase and reinstall", _C_RED),
                       ("repair", "Fix startup", _C_TEAL)]
        GUI.draw()
        ev = GUI.wait_event()
        if ev[0] == "tap":
            hid = GUI.hit_id(ev[1], ev[2])
            if hid == "cleanup":
                globals().__setitem__("BOOT_CLEANUP", not BOOT_CLEANUP)
                log(f"boot cleanup toggle -> {BOOT_CLEANUP}")
                continue
            if hid in ("repair", "erase", "cancel"):
                GUI.buttons = []
                return None if hid == "cancel" else hid
        if ev == ("key", "enter"):
            GUI.buttons = []
            return "repair"
        if ev == ("key", "esc"):
            GUI.buttons = []
            return None

# ---------- flash-once stub: fetch newest installer code ----------
# The USB stick is flashed ONCE. Every boot, after connecting
# (cable first, then Wi-Fi), the stub checks stub.json on GitHub,
# downloads any newer installer files, verifies sha256, and runs
# the newest one. Fixes ship by updating stub.json + files in the
# repo -- no reflashing. Any failure falls back to the bundled
# installer, so the stick always works offline-ish.
_STUB_FILES = {
    "nook_net_install.py": "/ai/nook_net_install.py",
    "nook_preseed_wrap.sh": "/ai/nook_preseed_wrap.sh",
    "nookos-jetson-install.sh": "/cdrom/nookos/nookos-jetson-install.sh",
}
def _sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()
def _file_sha(path):
    try:
        return _sha256_bytes(open(path, "rb").read())
    except OSError:
        return ""
def connect_cable_quick():
    """Stub update check is cable-only (user: just do cable so it
    doesn't take too long). No Wi-Fi picker for the update check;
    if no cable, skip the check and use the bundled installer.
    The install itself still offers Wi-Fi later via connect_network."""
    run_log("modprobe r8168 2>/dev/null; modprobe r8126 2>/dev/null; "
            "modprobe r8169 2>/dev/null; true", timeout=20)
    wired = wired_ifaces()
    log(f"stub: wired ifaces={wired}")
    for iface in wired:
        sh(f"ip link set dev {iface} up 2>/dev/null")
    # Realtek link negotiation can take well over 3s; the old 3s
    # wait saw no carrier and silently skipped the whole check
    # (2026-12-30: user never saw the checking screen).
    for _ in range(20):
        if any(carrier(i) or has_ipv4(i) for i in wired):
            break
        time.sleep(1)
    for iface in wired:
        if not (carrier(iface) or has_ipv4(iface)):
            continue
        if has_ipv4(iface) or dhcp_round(iface, 1):
            ok, reason = internet_ok(iface)
            if ok:
                log(f"stub: cable online on {iface}")
                return iface
            log(f"stub: cable not usable on {iface}: {reason}")
    log("stub: no working cable, skipping update check")
    return None

def self_update():
    if os.environ.get("NOOK_STUB_UPDATED"):
        log("stub: already running newest installer")
        return
    # Always show this screen, even if the cable check then
    # fails: silently skipping hid the whole stub check.
    banner("Checking for the newest installer",
           "Plug in the internet cable. One moment - "
           "making sure you have the latest fix.")
    time.sleep(2)
    if not connect_cable_quick():
        banner("Using the installer on this stick",
               "No cable internet found for the update check. "
               "Continuing anyway.")
        time.sleep(3)
        return
    try:
        ensure_dns(); sync_time()
        ctx = ssl_context()
        with urllib.request.urlopen(STUB_URL, timeout=20, context=ctx) as r:
            stub = json.load(r)
        log(f"stub: manifest version={stub.get('version')}")
        os.makedirs("/run/nook-latest", exist_ok=True)
        changed_main = False
        for entry in stub.get("files", []):
            name = entry.get("file", "")
            if name not in _STUB_FILES:
                continue
            want = entry.get("sha256", "")
            if want and _file_sha(_STUB_FILES[name]) == want:
                log(f"stub: {name} already newest")
                continue
            with urllib.request.urlopen(entry["url"], timeout=60, context=ctx) as r:
                data = r.read()
            if _sha256_bytes(data) != want:
                log(f"stub: {name} sha mismatch, keeping bundled")
                continue
            dest = "/run/nook-latest/" + name
            with open(dest, "wb") as f:
                f.write(data)
            os.chmod(dest, 0o755)
            log(f"stub: downloaded newest {name} ({len(data)} bytes)")
            # Point the fixed paths at the newest copy (bind mount;
            # /ai and /cdrom may be read-only layers).
            target = _STUB_FILES[name]
            try:
                if os.path.exists(target):
                    r = sh(f"mount --bind {dest} {target}")
                    log(f"stub: bind {name} rc={r.returncode}")
            except Exception as e:
                log(f"stub: bind {name} failed {e}")
            if name == "nook_net_install.py":
                changed_main = True
        if changed_main:
            banner("Newest installer found",
                   "Starting it now. No need to flash again.")
            time.sleep(2)
            os.environ["NOOK_STUB_UPDATED"] = "1"
            close_gui()
            os.execv(sys.executable,
                     [sys.executable, "/run/nook-latest/nook_net_install.py"])
        banner("Installer is up to date",
               "You have the newest installer. Continuing.")
        time.sleep(2)
    except Exception as e:
        log(f"stub: check failed, using bundled installer: {e}")
        banner("Using the installer on this stick",
               "Could not check for a newer one. Continuing anyway.")
        time.sleep(3)


def main():
    init_gui()
    if GUI is not None and not os.environ.get("NOOK_STUB_UPDATED"):
        try:
            gui_welcome()
        except Exception as e:
            _gui_fail_off(f"welcome {e}")
    self_update()
    memory_headroom()
    disks = list_nvmes()
    if GUI is not None and len(disks) > 1:
        try:
            name, size = gui_pick_ssd(disks)
        except Exception as e:
            _gui_fail_off(f"ssd pick {e}")
            name, size = find_nvme()
    else:
        name, size = find_nvme()
    if name:
        try:
            open("/run/nook-target-disk","w").write(name+"\n")
        except OSError:
            pass
    if not name:
        fail("No SSD was found inside the Jetson. "
             "Check the SSD is pushed in all the way, then try again.")
    boot = boot_device()
    if boot and name in boot:
        fail("The installer stick looks like the SSD. Stopping to be safe.")
    # Copy mode needs the existing L4T layout (p1 APP, p10 esp,
    # p2-p9/p11-p15 preserved). Check before asking to erase;
    # copy_install re-checks (with sizes) before formatting.
    _layout = read_partition_layout(name, rescan=True)
    log("layout (pre-confirm): " + json.dumps(_layout, sort_keys=True))
    _problems = validate_partition_layout(_layout)
    if _problems:
        # ZJGWPY: layout gone. Not fatal: after erase confirmation
        # + download preflight, copy_install recreates it.
        log("layout will be recreated after confirm: "
            + "; ".join(_problems[:4]))
    existing = detect_existing_nookos(name, _layout)
    if existing and GUI is not None:
        try:
            choice = gui_repair_or_erase(size, name)
        except Exception as e:
            _gui_fail_off(f"repair choice {e}")
            choice = None
        if choice is None and GUI is not None:
            GUI.set_screen("Cancelled",
                           "Nothing was changed. Turn the Nook off, "
                           "or turn it off and on to start again.")
            sys.exit(1)
        if choice == "repair":
            connect_network()
            repair_boot(name, _layout)
            fail("Fixing startup stopped. Send logs to Rainier.",
                 "repair_boot returned unexpectedly")
    elif existing and GUI is None:
        banner("NookOS is already on this SSD",
               "Fixing startup and keeping everything.")
        connect_network()
        repair_boot(name, _layout)
        fail("Fixing startup stopped. Send logs to Rainier.",
             "repair_boot returned unexpectedly")
    if GUI is not None:
        try:
            confirmed = gui_confirm_erase(size, name)
        except Exception as e:
            _gui_fail_off(f"erase confirm {e}")
            confirmed = None
        if confirmed is False:
            GUI.set_screen("Cancelled",
                           "Nothing was erased. Turn the Nook off, "
                           "or turn it off and on to start again.")
            sys.exit(1)
    if GUI is None:
        banner("Install NookOS on this SSD?",
               f"Found inside your Jetson:  {size} SSD  ({name})")
        out("   \033[1;33mEverything on that SSD will be erased.\033[0m")
        out("   The USB stick you booted from will not be touched.")
        out("   or turn the Jetson off now to cancel.")
        wait_enter("Press ENTER to erase and install")
    connect_network()
    # Whole-OS copy mode (stub13): fetch_manifest syncs + confirms
    # the time, then copy_install downloads, verifies, copies onto
    # p1/p10 only, and reboots. It never returns; the fail() below
    # guarantees subiquity autoinstall can never start by accident.
    manifest = fetch_manifest(WHOLE_OS_URL)
    copy_install(name, manifest)
    fail("Installing stopped. Turn the Nook off and on to try again.",
         "copy_install returned unexpectedly")

def _crash_files():
    try:
        import glob
        return set(glob.glob("/var/crash/*.crash"))
    except Exception:
        return set()

def _subiquity_running():
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit() or int(pid) == os.getpid():
                continue
            try:
                cmd = open(f"/proc/{pid}/cmdline", "rb").read().replace(
                    b"\0", b" ").decode(errors="replace")
            except OSError:
                continue
            if "subiquity" in cmd and "--cover" not in cmd:
                return True
    except OSError:
        pass
    return False

def _cover_failure_confirmed(signal, fatal, first_seen, now,
                             subiquity_running, log_idle, work_active=False, done=False):
    """Never false-alarm over a running install (02kg4lni preparing,
    f2ehrier installing): a crash file alone is NOT a failure while
    subiquity is still running — non-fatal controllers (timezone)
    leave crash reports and the install carries on behind the cover.
    Confirm only when subiquity is gone, or an explicit fatal log
    line has been seen AND the logs have stopped growing."""
    if done:
        # 5EUD6P: state DONE reached, then copy_logs systemd-run
        # failure flipped to ERROR. Install completed; never fail.
        return False
    if work_active:
        # AGFK4G (2027-01-01): apt/dpkg actively configuring at
        # send time, no fatal marker -- never show fail screen
        # while installer child work is running.
        return False
    if not signal and not fatal:
        return False
    if not subiquity_running:
        return first_seen is not None and (now - first_seen) >= 10
    return fatal and log_idle >= 45

def _problems_lines(stage, friendly=""):
    """ALL relevant problems/logs, shown ONLY on 'Show problems' tap.
    8v0udazo photo showed only early net-log lines: curtin log was not
    included, installer logs were missing at the guessed paths, an
    error-keyword filter hid the tail, and lines[-16:] truncated the
    rest. Now: every log tail raw, error lines, running installer
    processes, paged by _show_problems so nothing is cut off."""
    import glob as _glob
    lines=[f"stage: {stage}"]
    if friendly: lines.append(f"step: {friendly}")
    try:
        st=open("/run/nook-stage").read().strip()
        if st and st!=stage: lines.append(f"stage file: {st}")
    except OSError: pass
    for cf in sorted(_crash_files()):
        lines.append("crash: "+os.path.basename(cf))
    # what is actually running (hang diagnosis)
    lines.append("--- running installer processes")
    found=False
    try:
        for pid in sorted(os.listdir("/proc"), key=lambda x: int(x) if x.isdigit() else 0):
            if not pid.isdigit() or int(pid)==os.getpid(): continue
            try:
                cmd=open(f"/proc/{pid}/cmdline","rb").read().replace(b"\0",b" ").decode(errors="replace").strip()
                stat=open(f"/proc/{pid}/stat").read().split()
                state=stat[2] if len(stat)>2 else "?"
            except OSError: continue
            if any(k in cmd for k in ("subiquity","curtin","apt","dpkg","preseed","nookos-jetson","nv-update","efibootmgr","cloud-init")) and "--cover" not in cmd:
                lines.append(f"{pid} {state} {cmd.splitlines()[0][:100] if cmd.splitlines() else chr(39)+chr(39)}"); found=True
    except OSError: pass
    if not found: lines.append("(none found)")
    # every plausible installer log, installer logs first, net log last
    paths=[]
    for pat in ("/var/log/installer/subiquity-server-debug.log",
                "/var/log/installer/subiquity-client-debug.log",
                "/var/log/installer/curtin-install.log",
                "/var/log/installer/*.log",
                "/var/log/curtin/*.log",
                "/run/nook-preseed.log",
                "/var/log/cloud-init*.log",
                "/run/nook-net.log"):
        for lp in sorted(_glob.glob(pat)):
            if lp not in paths: paths.append(lp)
    if not any("installer" in x for x in paths):
        lines.append("--- /var/log/installer (no logs there)")
        try: lines.append(" ".join(sorted(os.listdir("/var/log/installer"))[:20]) or "(empty)")
        except OSError as e: lines.append(f"(cannot list: {e})")
    for lp in paths:
        try:
            age=int(time.time()-os.path.getmtime(lp))
            with open(lp,errors="replace") as f: tail=f.read().splitlines()[-20:]
        except OSError: continue
        lines.append(f"--- {lp} (changed {age}s ago)")
        if not tail: lines.append("(empty)")
        for t in tail: lines.append(t.strip()[:110])
    return lines


# ---------- send logs to Rainier (tap only, never automatic) ----------
_SECRET_PATTERNS = [
    (re.compile(r'(?im)^(.*authorization\s*[:=]\s*).*$'), r'\1[removed]'),
    (re.compile(r'(?i)(Bearer\s+)\S+'), r'\1[removed]'),
    # key=value / key: value / "key": "value" for secret-ish keys
    (re.compile(r'(?i)((?:wifi[_-]?)?(?:password|passwd|psk|passphrase|secret|token|api[_-]?key|authorization|auth|credential|private[_-]?key)\s*["\']?\s*[:=]\s*)("[^"]*"|\'[^\']*\'|\S+)'), r'\1"[removed]"'),
    (re.compile(r'(?i)(psk=)[0-9a-f]{32,}'), r'\1[removed]'),
    # wpa_supplicant / netplan style blocks: drop whole secret lines
    (re.compile(r'(?im)^.*\b(?:psk|password|passphrase)\b.*$'), '[removed secret line]'),
]
def _scrub_secrets(text):
    """Remove Wi-Fi passwords and other secrets before logs leave
    the Nook. Conservative: whole lines naming a password/psk go."""
    out = text
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out

def _collect_log_text(stage, friendly=""):
    import glob as _glob
    parts = [f"installer: {INSTALLER_VERSION}",
             f"stage: {stage}", f"step: {friendly}",
             "sent: " + time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())]
    parts += _problems_lines(stage, friendly)
    # fuller tails than the photo pages (last 2000 lines each)
    paths = []
    for pat in ("/var/log/installer/subiquity-server-debug.log",
                "/var/log/installer/subiquity-client-debug.log",
                "/var/log/installer/curtin-install.log",
                "/var/log/installer/*.log", "/var/log/curtin/*.log",
                "/run/nook-preseed.log", "/run/nook-hook.log",
                "/var/log/cloud-init*.log", "/run/nook-net.log",
                "/target/var/log/apt/term.log",
                "/target/var/log/apt/history.log",
                "/target/var/log/dpkg.log"):
        for lp in sorted(_glob.glob(pat)):
            if lp not in paths: paths.append(lp)
    for lp in paths:
        try:
            with open(lp, errors="replace") as f:
                tail = f.read().splitlines()[-2000:]
        except OSError:
            continue
        parts.append(f"\n===== {lp} (last {len(tail)} lines) =====")
        parts += tail
    for cf in sorted(_crash_files()):
        parts.append("crash file: " + os.path.basename(cf))
        try:
            with open(cf, errors="replace") as f:
                parts += f.read().splitlines()[-200:]
        except OSError:
            pass
    return _scrub_secrets("\n".join(parts))

def _send_logs(stage, friendly=""):
    """POST gzipped scrubbed logs; returns 6-char code. Raises on failure."""
    import gzip
    payload = gzip.compress(_collect_log_text(stage, friendly).encode("utf-8", "replace"))
    if len(payload) > 5 * 1024 * 1024:
        payload = gzip.compress(_collect_log_text(stage, friendly)[-2000000:].encode("utf-8", "replace"))
    req = urllib.request.Request(LOG_SEND_URL, data=payload, method="POST",
        headers={"Content-Type": "application/gzip",
                 "User-Agent": "NookOS-installer/" + INSTALLER_VERSION})
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    code = str(data.get("code", "")).strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{6}", code):
        raise ValueError("bad code from server")
    return code

def _send_logs_screen(stage, friendly=""):
    """Plain-words send flow. Only ever called from a tap."""
    while True:
        GUI.set_screen("Send logs to Rainier",
                       "Sends installer logs to your server. No Wi-Fi password.")
        GUI.lines = ["Rainier can read them, then delete them.",
                     "They are deleted by themselves after a day.",
                     "Tap Send when you are ready."]
        GUI.buttons = [("send", "Send logs", _C_TEAL), ("back", "Back", _C_TEAL_D)]
        GUI.footer = ""; GUI.draw()
        ev = GUI.wait_event(timeout=3600)
        hid = GUI.hit_id(ev[1], ev[2]) if ev[0] == "tap" else None
        if hid == "back" or ev[0] is None or (ev[0] == "key" and ev[1] in ("q", "Q")):
            return
        if hid != "send" and ev != ("key", "enter"):
            continue
        GUI.set_screen("Sending logs", "One moment...")
        GUI.lines = ["Keep the cable and power plugged in."]
        GUI.buttons = []; GUI.footer = ""; GUI.draw()
        try:
            code = _send_logs(stage, friendly)
        except Exception as e:
            log(f"send logs failed: {e}")
            GUI.set_screen("Logs did not send",
                           "Check the cable is plugged in, then try again.")
            GUI.lines = ["Nothing was sent."]
            GUI.buttons = [("retry", "Try again", _C_TEAL), ("back", "Back", _C_TEAL_D)]
            GUI.footer = ""; GUI.draw()
            ev = GUI.wait_event(timeout=3600)
            hid = GUI.hit_id(ev[1], ev[2]) if ev[0] == "tap" else None
            if hid == "retry":
                continue
            return
        GUI.set_screen("Sent", f"Tell Rainier code {code}")
        GUI.lines = [f"Code: {code}",
                     "Rainier will read the logs, then delete them."]
        GUI.buttons = [("back", "Back", _C_TEAL)]
        GUI.footer = ""; GUI.draw()
        GUI.wait_event(timeout=3600)
        return

def _show_problems(stage, friendly=""):
    """Paged problems viewer: Back / Prev / Next, nothing truncated.
    Keyboard: n=next b=prev q=back."""
    lines=_problems_lines(stage, friendly)
    per=9
    pages=max(1,(len(lines)+per-1)//per)
    page=0
    while True:
        GUI.set_screen(f"Problems {page+1}/{pages}",
                       "Tap Send logs, or take a photo of each page.")
        GUI.lines=lines[page*per:(page+1)*per]
        GUI.buttons=[("back","Back",_C_TEAL),("sendlogs","Send logs",_C_TEAL)]
        if page>0: GUI.buttons.append(("prev","Prev page",_C_TEAL_D))
        if page<pages-1: GUI.buttons.append(("next","Next page",_C_TEAL_D))
        GUI.footer=""; GUI.draw()
        ev=GUI.wait_event(timeout=3600)
        if ev[0]=="tap":
            hid=GUI.hit_id(ev[1],ev[2])
            if hid=="next" and page<pages-1: page+=1; continue
            if hid=="prev" and page>0: page-=1; continue
            if hid=="sendlogs": _send_logs_screen(stage, friendly); continue
            if hid=="back": return
        elif ev[0]=="key":
            if ev[1] in ("n","N") and page<pages-1: page+=1; continue
            if ev[1] in ("b","B") and page>0: page-=1; continue
            return
        elif ev[0] is None:
            return

def _error_screen(stage, friendly=""):
    """Friendly error by default; details only on tap."""
    while True:
        GUI.set_screen("Something went wrong",
                       "Installing stopped. Nothing else will happen.")
        GUI.lines=["Turn your Nook off and on to try again.",
                   f"It stopped while {stage}."]
        if friendly: GUI.lines.append(f"Step: {friendly}")
        GUI.buttons=[("sendlogs","Send logs to Rainier",_C_TEAL),("problems","Show problems",_C_TEAL_D)]
        GUI.footer=""; GUI.draw()
        ev=GUI.wait_event(timeout=3600)
        if ev[0]=="tap" and GUI.hit_id(ev[1],ev[2])=="sendlogs":
            _send_logs_screen(stage, friendly)
        elif (ev[0]=="tap" and GUI.hit_id(ev[1],ev[2])=="problems") or (ev[0]=="key" and ev[1] in ("p","P")):
            _show_problems(stage, friendly)

_STEP_NAMES={1:"Getting the installer ready",2:"Preparing the system",
 3:"Checking the package lists",4:"Setting up startup",
 5:"Installing the system packages",6:"Tidying the system",
 7:"Setting up startup",8:"Setting up startup",9:"Updating startup",
 10:"Preparing the system",11:"Setting up services",
 12:"Finishing touches",13:"Finishing touches"}
def _friendly_stage(fresh, cur):
    # Logger lines 'Step N/13 ...' are the ground truth. The old map
    # matched the bare word 'reboot' (in the autoinstall config from
    # minute zero) -> 'Almost done' for the whole install (8v0udazo).
    import re as _re
    steps=_re.findall(r"Step (\d+)/13", fresh)
    cur_n=0
    _m=_re.match(r"(\d+) of 13:", cur or "")
    if _m: cur_n=int(_m.group(1))
    if steps:
        n=max(cur_n,int(steps[-1]))  # monotonic: never go backward
        return f"{n} of 13: {_STEP_NAMES.get(n,'Installing')}"
    if cur_n:
        # AGFK4G: header lagged at Step 4 while Step 5 apt ran
        # (Step 5 logger line fell out of the truncated fresh
        # chunk). Apt/dpkg activity means at least Step 5.
        low0=fresh.lower()
        if cur_n<5 and any(k in low0 for k in
                ("installing many packages","apt-get install","dpkg")):
            return f"5 of 13: {_STEP_NAMES[5]}"
        return cur
    low=fresh.lower()
    # Last keyword in log order wins (2027-01-01: tuple order let
    # an early 'partition' mention stick as "Preparing the SSD"
    # for 20 min while the install was actually dead on network).
    best_pos=-1
    for k,v in (("installing many packages","Installing the system packages"),
      ("extracting","Copying NookOS onto the SSD"),("curtin extract","Copying NookOS onto the SSD"),
      ("partition","Preparing the SSD"),("mkfs","Preparing the SSD"),
      ("apt-get","Installing the system packages"),("dpkg","Installing the system packages"),
      ("bootloader","Setting up startup"),("grub","Setting up startup"),
      ("late-command","Finishing touches")):
        pos=low.rfind(k)
        if pos>best_pos: best_pos,cur=pos,v
    return cur

# Log lines that mean the install itself died, even though
# subiquity keeps running/logging afterwards (2027-01-01: netplan
# apply exit 1 -> state ERROR, then 20+ min of network debug spam
# behind a "Working..." cover). "An error occurred" alone missed it.
_FATAL_MARKERS=("An error occurred","AutoinstallValidationError",
  '"state": "ERROR"',"'state': 'ERROR'",
  "['netplan', 'apply']","netplan apply\" returned")
def _is_progress_log(path):
    # Stall/idle must track install progress, not any log growth:
    # subiquity server/client debug logs grow forever on network
    # addr_change/udev spam while nothing installs. Curtin,
    # preseed and hook logs only grow when work happens; Step
    # lines in the server log are handled separately in cover_mode.
    return any(k in path for k in ("curtin","nook-preseed","nook-hook","dpkg.log","apt/term.log","apt/history.log"))

def _installer_work_active(proc_root="/proc"):
    """True while apt/dpkg/curtin/hook child work is running.

    Step 5 (2027-01-01 log 4HP7GH) apt-get unpacks for many
    minutes writing only to target apt/dpkg logs; server log
    growth is network spam, so idle timers alone would falsely
    stall/fail a healthy install. Active child = progress."""
    import glob as _glob
    needles=("apt-get install","apt-get update","apt update",
             "/usr/bin/dpkg","curtin in-target",
             "nookos-jetson-install.sh","nv-update-initrd")
    for cf in _glob.glob(proc_root+"/*/cmdline"):
        try:
            cmd=open(cf,"rb").read().replace(b"\0",b" ").decode("utf-8","replace")
        except OSError:
            continue
        if "nook_net_install" in cmd or "--cover" in cmd:
            continue
        if any(n in cmd for n in needles):
            return True
    return False

def cover_mode():
    """Friendly cover with real progress: friendly stage parsed from
    installer logs, elapsed time, Show problems button during install,
    and stall detection. zp52j4u4 sat 3h with no info: cover timed out
    at 90min leaving a frozen frame, and a hung apt/curtin stage (or a
    hidden prompt) was invisible. Now: no timeout, stall screen after
    10 min without log growth, auto-returns if logs move again."""
    init_gui()
    if GUI is None:
        return
    start=time.time(); dots=0
    baseline_crashes=_crash_files()
    log_paths=("/var/log/installer/subiquity-server-debug.log",
               "/var/log/installer/subiquity-client-debug.log",
               "/var/log/installer/curtin-install.log",
               "/run/nook-preseed.log","/run/nook-hook.log",
               "/target/var/log/dpkg.log",
               "/target/var/log/apt/term.log")
    log_offsets={}
    for lp in log_paths:
        try: log_offsets[lp]=os.path.getsize(lp)
        except OSError: log_offsets[lp]=0
    signal_since=None; fatal=False; last_progress=time.time(); snooze_until=0
    done_since=None
    friendly="Getting the installer ready"; stalled=False
    while True:
        stage="installing"
        try: stage=open("/run/nook-stage").read().strip() or stage
        except OSError: pass
        signal=bool(_crash_files()-baseline_crashes)
        for lp in log_paths:
            try:
                size=os.path.getsize(lp)
                grew=size!=log_offsets[lp]
                with open(lp,errors="replace") as f:
                    if size<log_offsets[lp]: log_offsets[lp]=0
                    f.seek(log_offsets[lp]); fresh=f.read()
                log_offsets[lp]=size
                if '"state": "DONE"' in fresh and done_since is None:
                    done_since=time.time(); last_progress=time.time()
                if done_since is None and any(m in fresh for m in _FATAL_MARKERS): fatal=True
                new_friendly=_friendly_stage(fresh,friendly)
                # Progress = curtin/preseed/hook growth, a Step
                # line, or the friendly stage actually advancing.
                # Server/client debug spam alone is NOT progress.
                if grew and (_is_progress_log(lp)
                             or "Step " in fresh and "/13" in fresh
                             or new_friendly!=friendly):
                    last_progress=time.time(); stalled=False
                friendly=new_friendly
            except OSError: pass
        now=time.time()
        work_active=_installer_work_active()
        if work_active:
            last_progress=now; stalled=False
            # apt/dpkg running = Step 5 at least (AGFK4G lag)
            friendly=_friendly_stage("apt-get install dpkg",friendly)
        signal_since=now if (signal or fatal) and signal_since is None else (signal_since if (signal or fatal) else None)
        if _cover_failure_confirmed(signal,fatal,signal_since,now,_subiquity_running(),now-last_progress,work_active,done_since is not None):
            _error_screen(stage, friendly); return
        if done_since is not None and now-done_since>=60:
            # Install DONE but subiquity did not reboot (5EUD6P
            # copy_logs failure). Restart into installed system.
            GUI.set_screen("Done! Restarting your Nook",
                "NookOS is installed.")
            GUI.lines=["Your Nook should start up by itself.",
                       "Leave the power plugged in."]
            GUI.buttons=[]; GUI.footer=""; GUI.draw()
            time.sleep(3)
            os.system("sync; reboot -f || reboot")
            time.sleep(3600)
        elapsed=int(now-start); idle=int(now-last_progress)
        if idle>=600 and now>=snooze_until: stalled=True
        # 2026-12-31: a8c60r8m sat at Step 12 for 5-6h. Never again:
        # final steps idle 45min -> restart into the installed system;
        # any step idle 90min -> fail screen instead of hanging.
        step_num=0
        try: step_num=int(friendly.split(" of 13")[0])
        except Exception: pass
        if idle>=2700 and step_num>=12:
            GUI.set_screen("Restarting your Nook",
                "Finishing took too long, so we are restarting.")
            GUI.lines=["Your Nook should start up by itself.",
                       "Leave the power plugged in."]
            GUI.buttons=[]; GUI.footer=""; GUI.draw()
            time.sleep(3)
            os.system("sync; reboot -f || reboot")
            time.sleep(3600)
        # Bounded even before late-commands (2027-01-01 network
        # ERROR sat 20+ min with no stall/fail screen): 45 min
        # with zero install progress -> fail screen, any step.
        # Keep-waiting snooze defers this too.
        if idle>=2700 and now>=snooze_until and not work_active:
            _error_screen(stage, friendly); return
        dots=(dots+1)%4
        if stalled:
            GUI.set_screen("This is taking too long",
                "Nothing has moved for 10 minutes. It may be stuck.")
            GUI.lines=[f"Step: {friendly}",f"Time so far: {elapsed//60} minutes",
                       f"No movement for {idle//60} minutes.",
                       "Tap Show problems and take a photo,",
                       "keep waiting, or restart the Nook."]
            GUI.buttons=[("problems","Show problems",_C_TEAL_D),
                         ("wait","Keep waiting",_C_TEAL),
                         ("restart","Restart Nook",_C_RED)]
        else:
            GUI.set_screen("Installing NookOS"+"."*dots,
                "Keep the power plugged in.")
            GUI.lines=[f"Step: {friendly}",
                       f"Time so far: {elapsed//60}:{elapsed%60:02d}",
                       f"Last movement: {idle//60} min ago",
                       "Your Nook will restart by itself when it is done."]
            GUI.buttons=[("problems","Show problems",_C_TEAL_D)]
        GUI.footer=""; GUI.draw()
        ev=GUI.wait_event(timeout=1)
        hid=GUI.hit_id(ev[1],ev[2]) if ev[0]=="tap" else None
        if hid=="problems" or (ev[0]=="key" and ev[1] in ("p","P")):
            _show_problems(stage, friendly)
        elif hid=="wait":
            snooze_until=time.time()+1800; stalled=False
        elif hid=="restart":
            GUI.set_screen("Restarting your Nook","Leave the power plugged in.")
            GUI.lines=[]; GUI.buttons=[]; GUI.footer=""; GUI.draw()
            time.sleep(2); os.system("sync; reboot -f || reboot"); time.sleep(3600)

if __name__ == "__main__":
    if "--cover" in sys.argv:
        cover_mode()
    else:
        main()
