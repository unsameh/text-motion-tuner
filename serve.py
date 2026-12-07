#!/usr/bin/env python3
"""Local server for Text Motion Tuner.

Serves this folder, plus:
  /fonts.json        every font installed on this Mac (family, style, weight, Arabic support)
  /fontfile/<id>     that font as a single .ttf/.otf (faces inside .ttc collections are extracted)
  /presets.json      your saved presets, kept in presets/my-presets.json (GET reads it, PUT replaces it)
  /project.json      the clips you are working on, kept in projects/current.json (GET reads it, PUT replaces it)

Usage: python3 serve.py [port]     (then open http://localhost:<port>/)
"""
import http.server, json, mmap, os, struct, sys, urllib.parse

ROOT = os.path.dirname(os.path.abspath(__file__))                            # this project folder
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8790
FONT_DIRS = [
    os.path.join(ROOT, "assets/fonts"),        # fonts you add to this project
    os.path.expanduser("~/Library/Fonts"),
    "/Library/Fonts",
    "/System/Library/Fonts",
    "/System/Library/AssetsV2",          # fonts macOS downloads on demand
]
EXTS = (".ttf", ".otf", ".ttc", ".otc")
PRESETS = os.path.join(ROOT, "presets", "my-presets.json")
PROJECT = os.path.join(ROOT, "projects", "current.json")   # the clips, saved as you work, so they outlive the browser   # "My presets", so they live with the project, not only in one browser


def _names(buf, off):
    fmt, count, soff = struct.unpack(">HHH", buf[off:off + 6])
    best = {}
    for i in range(count):
        pid, eid, lid, nid, ln, so = struct.unpack(">HHHHHH", buf[off + 6 + 12 * i: off + 18 + 12 * i])
        if nid not in (1, 2, 4, 6, 16, 17):
            continue
        raw = bytes(buf[off + soff + so: off + soff + so + ln])
        if pid in (0, 3):
            try: s = raw.decode("utf-16-be")
            except UnicodeDecodeError: continue
            rank = 4 if (pid == 3 and lid == 0x409) else 2 if pid == 0 else 1     # English names first
        elif pid == 1 and lid == 0:
            s = raw.decode("mac_roman", "replace"); rank = 3
        else:
            continue
        if rank > best.get(nid, (0, ""))[0]:
            best[nid] = (rank, s.strip("\x00").strip())
    return {k: v[1] for k, v in best.items()}


def _has_char(buf, off, cp):
    """True if the font's cmap maps code point cp (formats 4 and 12)."""
    _v, n = struct.unpack(">HH", buf[off: off + 4])
    subs = [struct.unpack(">HHI", buf[off + 4 + 8 * i: off + 12 + 8 * i]) for i in range(n)]
    subs.sort(key=lambda s: {(3, 10): 0, (0, 4): 1, (3, 1): 2, (0, 3): 3}.get((s[0], s[1]), 9))
    for pid, eid, so in subs:
        if (pid, eid) not in ((3, 10), (0, 4), (3, 1), (0, 3), (0, 6)):
            continue
        t = off + so
        fmt = struct.unpack(">H", buf[t: t + 2])[0]
        if fmt == 4:
            segx2 = struct.unpack(">H", buf[t + 6: t + 8])[0]
            ends = struct.unpack(">%dH" % (segx2 // 2), buf[t + 14: t + 14 + segx2])
            starts = struct.unpack(">%dH" % (segx2 // 2), buf[t + 16 + segx2: t + 16 + 2 * segx2])
            return any(st <= cp <= en for st, en in zip(starts, ends) if en != 0xFFFF)
        if fmt == 12:
            ng = struct.unpack(">I", buf[t + 12: t + 16])[0]
            for i in range(ng):
                st, en, _g = struct.unpack(">III", buf[t + 16 + 12 * i: t + 28 + 12 * i])
                if st <= cp <= en:
                    return True
            return False
    return False


def _faces(path):
    with open(path, "rb") as f:
        buf = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            offs = [0]
            if buf[:4] in (b"ttcf",):
                n = struct.unpack(">I", buf[8:12])[0]
                offs = list(struct.unpack(">%dI" % n, buf[12:12 + 4 * n]))
            out = []
            for idx, off in enumerate(offs):
                nt = struct.unpack(">H", buf[off + 4: off + 6])[0]
                tables = {}
                for i in range(nt):
                    tag, _cs, to, tl = struct.unpack(">4sIII", buf[off + 12 + 16 * i: off + 28 + 16 * i])
                    tables[tag] = (to, tl)
                if b"name" not in tables:
                    continue
                nm = _names(buf, tables[b"name"][0])
                weight, arabic = 400, False
                if b"OS/2" in tables:
                    o = tables[b"OS/2"][0]
                    weight = struct.unpack(">H", buf[o + 4: o + 6])[0]
                if b"cmap" in tables:
                    arabic = _has_char(buf, tables[b"cmap"][0], 0x0628) and _has_char(buf, tables[b"cmap"][0], 0x0647)
                fam = nm.get(16) or nm.get(1)
                if not fam or fam.startswith("."):
                    continue                    # hidden system UI fonts
                out.append({"family": fam, "style": nm.get(17) or nm.get(2) or "Regular", "full": nm.get(4, fam),
                            "ps": nm.get(6, ""), "weight": weight, "arabic": arabic, "file": path, "index": idx})
            return out
        finally:
            buf.close()


def scan():
    faces, seen = [], set()
    for d in FONT_DIRS:
        for dp, _dn, fns in os.walk(d):
            for fn in fns:
                if not fn.lower().endswith(EXTS):
                    continue
                p = os.path.join(dp, fn)
                try:
                    for fc in _faces(p):
                        key = (fc["family"], fc["style"])
                        if key in seen:
                            continue
                        seen.add(key)
                        faces.append(fc)
                except Exception:
                    pass
    faces.sort(key=lambda f: (f["family"].lower(), f["weight"], f["style"]))
    for i, f in enumerate(faces):
        f["id"] = i
    return faces


def extract(path, index):
    """One face as a standalone sfnt: plain files are returned as they are; a face in a collection is rebuilt."""
    data = open(path, "rb").read()
    if data[:4] != b"ttcf":
        return data
    off = struct.unpack(">I", data[12 + 4 * index: 16 + 4 * index])[0]
    sfv, nt = struct.unpack(">IH", data[off: off + 6])
    recs = [struct.unpack(">4sIII", data[off + 12 + 16 * i: off + 28 + 16 * i]) for i in range(nt)]
    es = max(i for i in range(16) if (1 << i) <= nt)
    sr = (1 << es) * 16
    head = struct.pack(">IHHHH", sfv, nt, sr, es, nt * 16 - sr)
    pos = 12 + 16 * nt
    dirs, body = b"", b""
    for tag, cs, to, tl in recs:
        dirs += struct.pack(">4sIII", tag, cs, pos + len(body), tl)
        chunk = data[to: to + tl]
        body += chunk + b"\0" * ((4 - tl % 4) % 4)
    return head + dirs + body


FACES = scan()
print(f"{len(FACES)} font faces found ({sum(f['arabic'] for f in FACES)} with Arabic)", flush=True)
print(f"Text Motion Tuner → http://localhost:{PORT}/", flush=True)


class H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=ROOT, **k)

    def log_message(self, *a):
        pass

    def _send(self, body, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=3600")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = urllib.parse.urlparse(self.path).path
        if p in ("/presets.json", "/project.json"):
            try: body = open(PRESETS if p == "/presets.json" else PROJECT, "rb").read()
            except FileNotFoundError: body = b"{}" if p == "/presets.json" else b"null"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return self.wfile.write(body)
        if p == "/fonts.json":
            pub = [{k: f[k] for k in ("id", "family", "style", "full", "ps", "weight", "arabic", "file", "index")} for f in FACES]
            return self._send(json.dumps(pub).encode(), "application/json")
        if p.startswith("/fontfile/"):
            try:
                f = FACES[int(p.split("/")[2].split(".")[0])]
            except (ValueError, IndexError):
                return self.send_error(404)
            return self._send(extract(f["file"], f["index"]), "font/otf")
        return super().do_GET()

    def do_PUT(self):
        p = urllib.parse.urlparse(self.path).path
        if p not in ("/presets.json", "/project.json"):
            return self.send_error(404)
        origin = self.headers.get("Origin", "")                  # only this app's own page may write (not another website)
        host = origin.split("://", 1)[-1]
        if not origin or host not in (f"localhost:{PORT}", f"127.0.0.1:{PORT}"):
            return self.send_error(403)
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 20_000_000:
            return self.send_error(413)
        try:
            data = json.loads(self.rfile.read(n))
            if p == "/presets.json":                              # presets: names to settings
                ok = isinstance(data, dict) and all(isinstance(k, str) and isinstance(v, dict) for k, v in data.items())
            else:                                                 # a project: a list of clips, each with its settings
                ok = isinstance(data, dict) and isinstance(data.get("clips"), list) and all(isinstance(c, dict) and isinstance(c.get("s"), dict) for c in data["clips"])
            if not ok:
                raise ValueError
        except ValueError:
            return self.send_error(400)
        dest = PRESETS if p == "/presets.json" else PROJECT
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = dest + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, dest)                                     # whole file or nothing, never half written
        self.send_response(204)
        self.end_headers()


http.server.ThreadingHTTPServer.allow_reuse_address = True
http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
