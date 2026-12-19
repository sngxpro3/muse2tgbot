#!/usr/bin/env python3
"""频道横幅生成器：图标主视觉 + 版式轮换。
用法见 make_banner()；图标来源优先级由调用方决定后传入 icon_img 或 file_type。
"""
import colorsys, hashlib, io, struct, zipfile, zlib
from PIL import Image, ImageDraw, ImageFont, ImageFilter

FP = '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'
W, H = 1280, 720

def font(s):
    return ImageFont.truetype(FP, s)

# ---------- 图标获取 ----------
def decode_cgbi(data):
    pos = 8; idat = b''; w = h = ctype = None
    while pos < len(data):
        ln = struct.unpack('>I', data[pos:pos+4])[0]; typ = data[pos+4:pos+8]
        chunk = data[pos+8:pos+8+ln]
        if typ == b'IHDR':
            w, h, _, ctype = struct.unpack('>IIBB', chunk[:10])
        elif typ == b'IDAT':
            idat += chunk
        pos += 12 + ln
    raw = zlib.decompress(idat, -15)
    ch = 4 if ctype == 6 else 3
    stride = w * ch + 1
    out = bytearray(); prev = bytearray(w * ch)
    for y in range(h):
        row = bytearray(raw[y*stride+1:(y+1)*stride]); f = raw[y*stride]
        for i in range(len(row)):
            a = row[i-ch] if i >= ch else 0; b = prev[i]; c = prev[i-ch] if i >= ch else 0
            if f == 1: row[i] = (row[i] + a) & 255
            elif f == 2: row[i] = (row[i] + b) & 255
            elif f == 3: row[i] = (row[i] + (a + b) // 2) & 255
            elif f == 4:
                pp = a + b - c; pa, pb, pc = abs(pp-a), abs(pp-b), abs(pp-c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 255
        out += row; prev = row
    img = Image.frombytes('RGBA' if ch == 4 else 'RGB', (w, h), bytes(out))
    if ch == 4:
        r, g, b, a = img.split(); img = Image.merge('RGBA', (b, g, r, a))
    return img.convert('RGBA')

def icon_from_ipa(path):
    z = zipfile.ZipFile(path)
    cands = [n for n in z.namelist() if 'AppIcon' in n and n.endswith('.png')]
    if not cands:
        return None
    cands.sort(key=lambda n: z.getinfo(n).file_size, reverse=True)
    data = z.read(cands[0])
    try:
        return Image.open(io.BytesIO(data)).convert('RGBA')
    except Exception:
        return decode_cgbi(data)

def icon_from_url(url):
    import urllib.request
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=30) as r:
        return Image.open(io.BytesIO(r.read())).convert('RGBA')

# ---------- 文件类型矢量图标 ----------
def file_type_icon(ext, size=400):
    ext = ext.lower().lstrip('.')
    img = Image.new('RGBA', (size, size), (0, 0, 0, 0)); d = ImageDraw.Draw(img)
    def bg(color):
        d.rounded_rectangle([0, 0, size, size], 90, fill=color)
    if ext in ('exe', 'msi'):
        bg((0, 120, 215, 255))
        m, g = 78, 16; s = (size - 2*m - g) // 2
        for i, c in enumerate([(243, 83, 37), (129, 188, 6), (5, 166, 240), (255, 186, 8)]):
            x = m + (i % 2) * (s + g); y = m + (i // 2) * (s + g)
            d.rectangle([x, y, x+s, y+s], fill=c + (255,))
    elif ext in ('zip', 'rar', '7z', 'tar', 'gz'):
        bg((245, 166, 35, 255))
        d.rectangle([size//2-26, 40, size//2+26, size-120], fill=(120, 72, 0, 255))
        for y in range(60, size-140, 44):
            d.rectangle([size//2-26, y, size//2+26, y+20], fill=(255, 220, 160, 255))
        d.rounded_rectangle([size//2-34, size-118, size//2+34, size-52], 14, fill=(90, 54, 0, 255))
    elif ext == 'deb':
        bg((215, 10, 83, 255))
        d.text((size//2, size//2), '@', font=font(300), fill=(255, 255, 255, 255), anchor='mm')
    elif ext in ('dylib', 'so', 'dll'):
        bg((70, 80, 95, 255))
        cx = cy = size // 2
        for ang in range(0, 360, 45):
            import math
            x = cx + 118 * math.cos(math.radians(ang)); y = cy + 118 * math.sin(math.radians(ang))
            d.ellipse([x-42, y-42, x+42, y+42], fill=(200, 212, 226, 255))
        d.ellipse([cx-128, cy-128, cx+128, cy+128], fill=(200, 212, 226, 255))
        d.ellipse([cx-52, cy-52, cx+52, cy+52], fill=(70, 80, 95, 255))
    elif ext == 'apk':
        bg((61, 220, 132, 255))
        d.rounded_rectangle([95, 150, size-95, 330], 40, fill=(255, 255, 255, 255))
        d.ellipse([150, 205, 185, 240], fill=(61, 220, 132, 255))
        d.ellipse([size-185, 205, size-150, 240], fill=(61, 220, 132, 255))
        d.line([(140, 150), (105, 95)], fill=(255, 255, 255, 255), width=16)
        d.line([(size-140, 150), (size-105, 95)], fill=(255, 255, 255, 255), width=16)
    elif ext in ('js', 'py', 'sh', 'ts', 'json'):
        bg((35, 40, 55, 255))
        d.text((size//2, size//2), '</>', font=font(170), fill=(120, 230, 160, 255), anchor='mm')
    elif ext in ('dmg', 'pkg'):
        bg((90, 100, 115, 255))
        d.ellipse([size//2-105, 95, size//2+105, 305], fill=(240, 244, 248, 255))
        d.rectangle([size//2-16, 300, size//2+16, 345], fill=(240, 244, 248, 255))
    else:
        bg((110, 120, 140, 255))
        d.polygon([(120, 60), (250, 60), (320, 140), (320, 340), (120, 340)], fill=(245, 248, 252, 255))
        d.polygon([(250, 60), (250, 140), (320, 140)], fill=(195, 205, 220, 255))
        d.text((220, 255), ext.upper()[:4], font=font(52), fill=(110, 120, 140, 255), anchor='mm')
    return img

# ---------- 横幅合成 ----------
def _dominant(icon):
    small = icon.resize((40, 40)).convert('RGB')
    px = [p for p in small.getdata() if max(p)-min(p) > 40 and 40 < sum(p)/3 < 230]
    if not px:
        px = list(small.getdata())
    r = sum(p[0] for p in px)/len(px); g = sum(p[1] for p in px)/len(px); b = sum(p[2] for p in px)/len(px)
    h, s, _ = colorsys.rgb_to_hsv(r/255, g/255, b/255)
    return h, max(s, 0.55)

def _rounded(img, size, radius):
    img = img.resize((size, size), Image.LANCZOS)
    mask = Image.new('L', (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size, size], radius, fill=255)
    out = Image.new('RGBA', (size, size), (0, 0, 0, 0)); out.paste(img, (0, 0), mask)
    return out

def make_banner(title, sub, version='', category='', icon=None, file_type=None,
                layout=None, out='banner.jpg', signature=''):
    if icon is None and file_type:
        icon = file_type_icon(file_type)
    if layout is None:
        layout = int(hashlib.md5(title.encode()).hexdigest(), 16) % 3 + 1
    h, s = _dominant(icon) if icon else (0.62, 0.6)
    accent = tuple(int(c*255) for c in colorsys.hsv_to_rgb(h, 0.8, 0.95))
    img = Image.new('RGB', (W, H)); d = ImageDraw.Draw(img)
    for y in range(H):
        v = 0.32 - 0.18 * y / H
        d.line([(0, y), (W, y)], fill=tuple(int(c*255) for c in colorsys.hsv_to_rgb(h, s, v)))
    img = img.convert('RGBA')
    if layout == 3:  # 斜切色块
        ov = Image.new('RGBA', (W, H), (0, 0, 0, 0)); od = ImageDraw.Draw(ov)
        od.polygon([(760, 0), (W, 0), (W, H), (560, H)], fill=accent + (52,))
        img = Image.alpha_composite(img, ov)
    # 点阵（文字区渐隐）
    dots = Image.new('RGBA', (W, H), (0, 0, 0, 0)); dd = ImageDraw.Draw(dots)
    for x in range(60, W, 64):
        fade = max(0.0, min(1.0, (x - 520) / 420)) if layout != 2 else 0.5
        a = int(46 * fade)
        if a <= 2:
            continue
        for y in range(50, H, 64):
            dd.ellipse([x, y, x+5, y+5], fill=(255, 255, 255, a))
    img = Image.alpha_composite(img, dots)
    # 水印首字
    wm = Image.new('RGBA', (W, H), (0, 0, 0, 0)); wd = ImageDraw.Draw(wm)
    wd.text((W-330, H-300), title[0], font=font(360), fill=(255, 255, 255, 18))
    img = Image.alpha_composite(img, wm)
    # 图标
    if icon:
        IS = 400 if layout != 2 else 300
        ic = _rounded(icon, IS, 90 if layout != 2 else 68)
        if layout == 2:
            ix, iy = (W - IS)//2, 70
        else:
            ix, iy = W - IS - 110, (H - IS)//2
        glow = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(glow).rounded_rectangle(
            [ix-14, iy-14, ix+IS+14, iy+IS+14], 104, fill=accent + (110,))
        img = Image.alpha_composite(img, glow.filter(ImageFilter.GaussianBlur(38)))
        img.paste(ic, (ix, iy), ic)
    d = ImageDraw.Draw(img)
    def badge(x, y, text, fill, fg=(255, 255, 255)):
        bf = font(36); tw = d.textlength(text, font=bf)
        d.rounded_rectangle([x, y, x+tw+44, y+58], 29, fill=fill)
        d.text((x+22, y+9), text, font=bf, fill=fg)
        return x + tw + 44
    if layout == 2:
        cx = W // 2
        bx = cx - (d.textlength(version, font=font(36)) + 44) // 2 if version else cx
        if version:
            badge(bx, 400, version, accent)
        d.text((cx+3, 484), title, font=font(92), fill=(0, 0, 0, 140), anchor='ma')
        d.text((cx, 480), title, font=font(92), fill=(255, 255, 255), anchor='ma')
        d.text((cx, 600), sub, font=font(42), fill=(240, 245, 252), anchor='ma')
    else:
        x = 84
        if version:
            x = badge(x, 150, version, accent) + 18
        if category:
            badge(x, 150, category, tuple(int(c*0.45) for c in accent))
        d.text((83, 254), title, font=font(104), fill=(0, 0, 0, 140))
        d.text((80, 250), title, font=font(104), fill=(255, 255, 255))
        d.line([(86, 395), (206, 395)], fill=accent, width=7)
        d.text((86, 433), sub, font=font(44), fill=(0, 0, 0, 130))
        d.text((84, 430), sub, font=font(44), fill=(240, 245, 252))
        if signature:  # 频道签名，如 '我的频道 @mychannel'，不传则不画
            d.text((84, 620), signature, font=font(30), fill=(255, 255, 255, 150))
    img.convert('RGB').save(out, quality=92)
    return out

def icon_from_appstore(name, country="us"):
    """按应用名查 App Store 官方图标（iTunes Search API，免key）。"""
    import urllib.request, urllib.parse, json as _json
    for cc in (country, "cn"):
        try:
            q = urllib.parse.quote(name)
            url = f"https://itunes.apple.com/search?term={q}&entity=software&limit=5&country={cc}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            data = _json.loads(urllib.request.urlopen(req, timeout=15).read())
            for r in data.get("results", []):
                art = r.get("artworkUrl512") or r.get("artworkUrl100")
                if art:
                    return icon_from_url(art.replace("512x512", "512x512"))
        except Exception:
            continue
    return None
