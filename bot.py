#!/usr/bin/env python3
"""中文 Telegram 群管 + 发帖机器人（零依赖，Python 3.10+ 标准库）。

功能：
- 发帖：私聊机器人 /newpost，图文 + URL 按钮，预览后发布或定时
- 群管：新人欢迎、入群验证（点按钮解除禁言）、广告/链接删除、关键词 FAQ
- 管理命令（回复目标消息使用）：/pin 置顶 /del 删除 /mute 禁言 /kick 踢出
- /myid 查看自己的 ID；群里发 /chatid 查看群 ID

配置：复制 config.example.json 为 config.json 填写；token 只放环境变量 BOT_TOKEN。
运行：BOT_TOKEN=xxx python3 bot.py

对话发帖 API（可选）：设环境变量 POST_API_KEY 后开启 HTTP 接口，
Muse 在对话里编辑确认后带 Bearer 密钥调用即可发布/编辑/删除/置顶。
  POST /post   {"chat_id": "@频道", "text": "正文", "photo": "图片URL或file_id",
                "buttons": [[{"text": "下载", "url": "https://..."}]],
                "schedule_at": "2026-12-16 09:00"}   # schedule_at 可选
  POST /edit   {"chat_id": ..., "message_id": 123, "text": "...", "buttons": [...]}
  POST /delete {"chat_id": ..., "message_id": 123}
  POST /pin    {"chat_id": ..., "message_id": 123}
  GET  /health
端口环境变量 POST_API_PORT（默认 8787）。对外暴露时请用 HTTPS 反代或防火墙限源。
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timezone, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / "config.json"
STATE_PATH = BASE / "state.json"
TOKEN = os.environ.get("BOT_TOKEN", "").strip()
API = f"https://api.telegram.org/bot{TOKEN}"

DEFAULT_CONFIG = {
    "owner_ids": [],            # 你的 Telegram 数字 ID（私聊机器人发 /myid 查看）
    "targets": [],              # 发帖目标：[{"name": "频道", "chat_id": "@xxx 或 -100..."}]
    "welcome_text": "欢迎 {name} 加入！请先看置顶公告，有问题直接问。",
    "verify_enabled": True,     # 入群验证：新人先禁言，点按钮解除
    "verify_timeout_min": 10,   # 超时未验证自动踢出（0 = 不踢）
    "block_links_from_new": True,   # 入群 24 小时内发链接直接删
    "ad_keywords": ["加微信", "兼职赚钱", "刷单", "博彩", "usdt兑换", "代充"],
    "faq": {"怎么安装": "下载 IPA 后用签名工具自签安装，详见置顶教程。"},
    "timezone_offset_hours": 8,
    "ad_whitelist": [],
    "flood_limit": 8,           # 10 秒内消息数上限，0=关
    "flood_mute_min": 10,       # 刷屏禁言分钟
    "repeat_limit": 4,          # 连续相同内容上限，0=关
    "warn_limit": 3,            # 警告累计上限，达到禁言 1 小时
    "delete_service_msgs": True,    # 删除入群/退群系统消息
    "block_forward_channel": False, # 删除转发自频道的消息
    "night_mode": {"enabled": False, "start": 0, "end": 6},  # 夜间禁言时段（本地时）
    "locks": {"sticker": False, "animation": False, "voice": False, "video_note": False},
    "rules_text": "",
    "search_channel": "",       # 频道搜索/索引的公开频道 @用户名（空=取 targets 中第一个 @ 目标）
    "bot_username": "",         # 机器人用户名（空=启动时 getMe 自动获取）
    "warehouse_chat_id": None,  # 文件仓群 ID（大文件 copy 通道，群里发 /chatid 查看）
}
BOT_USERNAME = ""  # main() 里 getMe 后填充


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    return cfg


CFG = load_config()


def channel_name():
    """公开频道用户名（不带 @）：优先 search_channel，否则取 targets 第一个 @ 目标。"""
    chan = str(CFG.get("search_channel") or "").lstrip("@")
    if chan:
        return chan
    for t in CFG.get("targets", []):
        cid = t.get("chat_id") if isinstance(t, dict) else t
        if isinstance(cid, str) and cid.startswith("@"):
            return cid.lstrip("@")
    return ""
TZ = timezone(timedelta(hours=CFG["timezone_offset_hours"]))


def load_state():
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {"offset": 0, "scheduled": [], "joined_at": {}, "stats": {}}


STATE = load_state()
STATE_LOCK = threading.Lock()


def save_state():
    with STATE_LOCK:
        STATE_PATH.write_text(json.dumps(STATE, ensure_ascii=False, indent=1), encoding="utf-8")


def api(method, **params):
    data = json.dumps({k: v for k, v in params.items() if v is not None}).encode()
    req = urllib.request.Request(f"{API}/{method}", data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=65) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="ignore")
        print(f"[api] {method} HTTP {e.code}: {body[:300]}", flush=True)
        return {"ok": False, "description": body}
    except Exception as e:  # 网络抖动不退出
        print(f"[api] {method} error: {e}", flush=True)
        return {"ok": False, "description": str(e)}


def send(chat_id, text, buttons=None, reply_to=None):
    markup = {"inline_keyboard": buttons} if buttons else None
    return api("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
               reply_markup=markup, reply_parameters={"message_id": reply_to} if reply_to else None)

def send_document_upload(chat_id, file_url, filename, caption="", buttons=None, thumbnail_url=None, thumbnail_b64=None):
    """服务器下载文件后以 multipart 上传给 Telegram（绕开 TG 抓 URL 失败）。"""
    with urllib.request.urlopen(file_url, timeout=120) as r:
        file_data = r.read()
    thumb_data = None
    if thumbnail_b64:
        import base64 as _b64
        thumb_data = _b64.b64decode(thumbnail_b64)
    if thumbnail_url and not thumb_data:
        try:
            with urllib.request.urlopen(thumbnail_url, timeout=30) as r:
                thumb_data = r.read()
        except Exception:
            thumb_data = None
    boundary = uuid.uuid4().hex
    parts = []
    def field(name, value):
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
    def filefield(name, fname, data, ctype="application/octet-stream"):
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{fname}\"\r\nContent-Type: {ctype}\r\n\r\n".encode() + data + b"\r\n")
    field("chat_id", str(chat_id))
    if caption:
        field("caption", caption)
        field("parse_mode", "HTML")
    if buttons:
        field("reply_markup", json.dumps({"inline_keyboard": buttons}))
    filefield("document", filename, file_data)
    if thumb_data:
        filefield("thumbnail", "thumb.jpg", thumb_data, "image/jpeg")
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)
    req = urllib.request.Request(f"{API}/sendDocument", data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"ok": False, "description": e.read().decode(errors="ignore")[:300]}


def send_media_group_files(chat_id, files, caption="", buttons=None):
    """多文件合集重传（带缩略图）：files=[{filename,data_b64,thumbnail_b64}]"""
    import base64 as _b64
    boundary = uuid.uuid4().hex
    parts = []
    def field(name, value):
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
    def filefield(name, fname, data, ctype="application/octet-stream"):
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{fname}\"\r\nContent-Type: {ctype}\r\n\r\n".encode() + data + b"\r\n")
    media = []
    for i, f in enumerate(files):
        item = {"type": "document", "media": f"attach://file{i}"}
        if f.get("thumbnail_b64"):
            item["thumbnail"] = f"attach://thumb{i}"
        if i == len(files) - 1 and caption:
            item["caption"] = caption
            item["parse_mode"] = "HTML"
        media.append(item)
    field("chat_id", str(chat_id))
    field("media", json.dumps(media))
    for i, f in enumerate(files):
        filefield(f"file{i}", f["filename"], _b64.b64decode(f["data_b64"]))
        if f.get("thumbnail_b64"):
            filefield(f"thumb{i}", "thumb.jpg", _b64.b64decode(f["thumbnail_b64"]), "image/jpeg")
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"{API}/sendMediaGroup", data=b"".join(parts),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"ok": False, "description": e.read().decode(errors="ignore")[:300]}


def send_file_b64(chat_id, b64data, filename, caption="", buttons=None, kind="document", thumbnail_b64=None):
    """base64 文件直传 Telegram（横幅图/IPA 不经第三方图床）。"""
    import base64 as _b64
    file_data = _b64.b64decode(b64data)
    boundary = uuid.uuid4().hex
    parts = []
    def field(name, value):
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
    field("chat_id", str(chat_id))
    if caption:
        field("caption", caption); field("parse_mode", "HTML")
    if buttons:
        field("reply_markup", json.dumps({"inline_keyboard": buttons}))
    ctype = "image/jpeg" if kind == "photo" else "application/octet-stream"
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{kind}\"; filename=\"{filename}\"\r\nContent-Type: {ctype}\r\n\r\n".encode() + file_data + b"\r\n")
    if thumbnail_b64 and kind == "document":
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"thumbnail\"; filename=\"thumb.jpg\"\r\nContent-Type: image/jpeg\r\n\r\n".encode() + _b64.b64decode(thumbnail_b64) + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    method = "sendPhoto" if kind == "photo" else "sendDocument"
    req = urllib.request.Request(f"{API}/{method}", data=b"".join(parts),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"ok": False, "description": e.read().decode(errors="ignore")[:300]}


def edit_media_photo(chat_id, message_id, b64data, caption="", buttons=None):
    """替换已发消息的图片（editMessageMedia），caption 与按钮一并带上防清。"""
    import base64 as _b64
    file_data = _b64.b64decode(b64data)
    boundary = uuid.uuid4().hex
    parts = []
    def field(name, value):
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
    media = {"type": "photo", "media": "attach://photo", "caption": caption, "parse_mode": "HTML"}
    field("chat_id", str(chat_id)); field("message_id", str(message_id))
    field("media", json.dumps(media, ensure_ascii=False))
    if buttons:
        field("reply_markup", json.dumps({"inline_keyboard": buttons}, ensure_ascii=False))
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"banner.jpg\"\r\nContent-Type: image/jpeg\r\n\r\n".encode() + file_data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"{API}/editMessageMedia", data=b"".join(parts),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"ok": False, "description": e.read().decode(errors="ignore")[:300]}


def parse_buttons(text):
    """按钮格式：一行一个，文字 - 链接；| 表示同行并排。返回 inline_keyboard 或 None。"""
    rows = []
    for line in text.strip().splitlines():
        row = []
        for part in line.split("|"):
            m = re.match(r"\s*(.+?)\s*-\s*(https?://\S+|t\.me/\S+)\s*$", part)
            if not m:
                return None
            url = m.group(2)
            if url.startswith("t.me/"):
                url = "https://" + url
            row.append({"text": m.group(1).strip(), "url": url})
        if row:
            rows.append(row)
    return rows or None


def is_owner(user_id):
    return user_id in CFG["owner_ids"]


# ---------------- 发帖流程（私聊，状态机） ----------------
DRAFTS = {}  # user_id -> {step, target, text, photo, buttons}


def start_post(chat_id, user_id):
    targets = CFG["targets"]
    if not targets:
        send(chat_id, "还没配置发帖目标。先在 config.json 的 targets 里填频道/群，"
                      "或把机器人加进群后在群里发 /chatid 拿到 ID。")
        return
    if len(targets) == 1:
        DRAFTS[user_id] = {"step": "content", "target": targets[0]}
        send(chat_id, f"发到「{targets[0]['name']}」。现在发帖子内容：纯文字直接发；"
                      "图文就发图片并在说明里写正文。")
    else:
        DRAFTS[user_id] = {"step": "target"}
        btns = [[{"text": t["name"], "callback_data": f"tgt:{i}"}] for i, t in enumerate(targets)]
        send(chat_id, "发到哪里？", buttons=btns)


def publish(draft, when=None):
    target = draft["target"]["chat_id"]
    markup = {"inline_keyboard": draft["buttons"]} if draft.get("buttons") else None
    if draft.get("document"):
        r = api("sendDocument", chat_id=target, document=draft["document"],
                thumbnail=draft.get("thumbnail"), caption=draft.get("text", ""),
                parse_mode="HTML", reply_markup=markup)
    elif draft.get("photo"):
        r = api("sendPhoto", chat_id=target, photo=draft["photo"],
                caption=draft.get("text", ""), parse_mode="HTML", reply_markup=markup)
    else:
        r = api("sendMessage", chat_id=target, text=draft.get("text", ""),
                parse_mode="HTML", reply_markup=markup)
    return r.get("ok", False), r


def preview(chat_id, user_id):
    d = DRAFTS[user_id]
    d["step"] = "preview"
    text = d.get("text", "")
    if d.get("photo"):
        api("sendPhoto", chat_id=chat_id, photo=d["photo"], caption=text,
            parse_mode="HTML",
            reply_markup={"inline_keyboard": d["buttons"]} if d.get("buttons") else None)
    else:
        send(chat_id, text, buttons=d.get("buttons"))
    send(chat_id, "上面是预览。确认无误点发布，或定时发布（格式：明天 09:00 / 2026-12-16 09:00）。",
         buttons=[[{"text": "✅ 立即发布", "callback_data": "pub:now"},
                   {"text": "⏰ 定时发布", "callback_data": "pub:schedule"}],
                  [{"text": "❌ 取消", "callback_data": "pub:cancel"}]])


def parse_schedule(text):
    now = datetime.now(TZ)
    text = text.strip()
    m = re.match(r"(今天|明天|后天)\s*(\d{1,2}):(\d{2})", text)
    if m:
        days = {"今天": 0, "明天": 1, "后天": 2}[m.group(1)]
        dt = (now + timedelta(days=days)).replace(hour=int(m.group(2)),
                                                  minute=int(m.group(3)), second=0, microsecond=0)
        return dt if dt > now else None
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})", text)
    if m:
        dt = datetime(*[int(x) for x in m.groups()], tzinfo=TZ)
        return dt if dt > now else None
    return None


def handle_draft(chat_id, user_id, msg):
    d = DRAFTS.get(user_id)
    if not d:
        return False
    step = d["step"]
    if step == "content":
        if msg.get("photo"):
            d["photo"] = msg["photo"][-1]["file_id"]
            d["text"] = msg.get("caption", "")
        elif msg.get("text"):
            d["text"] = msg["text"]
        else:
            send(chat_id, "请发文字，或带说明的图片。")
            return True
        d["step"] = "buttons"
        send(chat_id, "内容收到。要加 URL 按钮就按下面格式发（可整段粘贴），不要按钮发「跳过」：\n\n"
                      "⬇️ 下载 - https://example.com\n"
                      "📖 说明 - https://example.com | 💬 频道 - https://t.me/example")
        return True
    if step == "buttons":
        text = (msg.get("text") or "").strip()
        if text in ("跳过", "无", "不要"):
            d["buttons"] = None
        else:
            btns = parse_buttons(text)
            if not btns:
                send(chat_id, "按钮格式不对：一行一个「文字 - https://链接」，同行并排用 | 分隔。重新发，或发「跳过」。")
                return True
            d["buttons"] = btns
        preview(chat_id, user_id)
        return True
    if step == "schedule":
        dt = parse_schedule(msg.get("text") or "")
        if not dt:
            send(chat_id, "时间没看懂。发「明天 09:00」或「2026-12-16 09:00」，且要晚于现在。")
            return True
        STATE["scheduled"].append({"at": dt.timestamp(), "draft": d})
        save_state()
        DRAFTS.pop(user_id, None)
        send(chat_id, f"⏰ 已定时：{dt.strftime('%Y-%m-%d %H:%M')} 发到「{d['target']['name']}」。")
        return True
    return False


# ---------------- 群管 ----------------
def restrict(chat_id, user_id, until=None):
    perms = {"can_send_messages": False, "can_send_audios": False, "can_send_documents": False,
             "can_send_photos": False, "can_send_videos": False, "can_send_video_notes": False,
             "can_send_voice_notes": False, "can_send_polls": False,
             "can_send_other_messages": False, "can_add_web_page_previews": False}
    return api("restrictChatMember", chat_id=chat_id, user_id=user_id,
               permissions=perms, until_date=until)


def unrestrict(chat_id, user_id):
    perms = {k: True for k in ("can_send_messages", "can_send_audios", "can_send_documents",
                               "can_send_photos", "can_send_videos", "can_send_video_notes",
                               "can_send_voice_notes", "can_send_polls",
                               "can_send_other_messages", "can_add_web_page_previews",
                               "can_invite_users")}
    return api("restrictChatMember", chat_id=chat_id, user_id=user_id, permissions=perms)


def bump_stat(key):
    day = datetime.now(TZ).strftime("%Y-%m-%d")
    STATE["stats"].setdefault(day, {})
    STATE["stats"][day][key] = STATE["stats"][day].get(key, 0) + 1
    save_state()


def parse_duration(text, default_sec=3600):
    m = re.match(r"^(\d+)\s*([mhdw])?$", (text or "").strip().lower())
    if not m:
        return default_sec
    n = int(m.group(1))
    return n * {"m": 60, "h": 3600, "d": 86400, "w": 604800}.get(m.group(2) or "m", 60)


def notify_owner(text):
    for oid in CFG["owner_ids"]:
        send(oid, text)


def add_warn(chat_id, user_id, name=""):
    warns = STATE.setdefault("warns", {})
    key = f"{chat_id}:{user_id}"
    warns[key] = warns.get(key, 0) + 1
    save_state()
    if warns[key] >= CFG["warn_limit"]:
        restrict(chat_id, user_id, until=int(time.time()) + 3600)
        warns[key] = 0
        save_state()
        send(chat_id, f"⚠️ {name} 警告累计达上限，已禁言 1 小时。")
    else:
        send(chat_id, f"⚠️ {name} 被警告（{warns[key]}/{CFG['warn_limit']}）。")
    return warns[key]


def handle_new_members(msg):
    chat_id = msg["chat"]["id"]
    if CFG["delete_service_msgs"]:
        api("deleteMessage", chat_id=chat_id, message_id=msg["message_id"])
    joins = STATE.setdefault("recent_joins", [])
    now = time.time()
    joins[:] = [t for t in joins if now - t < 60] + [now] * len(msg.get("new_chat_members", []))
    save_state()
    if len(joins) >= 10:
        notify_owner(f"🚨 疑似炸群：群 {chat_id} 1 分钟内入群 {len(joins)} 人，验证已自动开启拦截。")
        bump_stat("raid_alert")
    for u in msg.get("new_chat_members", []):
        if u.get("is_bot"):
            continue
        STATE["joined_at"][f"{chat_id}:{u['id']}"] = time.time()
        save_state()
        bump_stat("joined")
        name = u.get("first_name", "新朋友")
        if CFG["verify_enabled"]:
            restrict(chat_id, u["id"])
            btns = [[{"text": "✅ 我是真人，点击验证", "callback_data": f"verify:{u['id']}"}]]
            r = send(chat_id, f"欢迎 {name}！点下方按钮完成验证后即可发言。", buttons=btns)
            if CFG["verify_timeout_min"] > 0 and r.get("ok"):
                mid = r["result"]["message_id"]
                threading.Timer(CFG["verify_timeout_min"] * 60,
                                verify_timeout, args=(chat_id, u["id"], mid)).start()
        else:
            send(chat_id, CFG["welcome_text"].format(name=name))


def verify_timeout(chat_id, user_id, verify_msg_id):
    # 仍被禁言说明没验证：踢出（可重新加入）
    r = api("getChatMember", chat_id=chat_id, user_id=user_id)
    member = r.get("result", {})
    if member.get("status") == "restricted" and not member.get("can_send_messages", True):
        api("banChatMember", chat_id=chat_id, user_id=user_id,
            until_date=int(time.time()) + 60)
        api("deleteMessage", chat_id=chat_id, message_id=verify_msg_id)
        bump_stat("verify_kicked")



# 内置广告词库（分类维护，config 的 ad_keywords 为额外补充，ad_whitelist 为豁免词）
AD_LIBRARY = [
    # 兼职刷单
    "刷单", "兼职赚钱", "日赚", "日结兼职", "手机兼职", "在家赚钱", "躺赚", "稳赚不赔",
    "零投资赚钱", "打字员兼职", "点赞赚钱", "做任务赚钱", "佣金日结", "招代理", "招募代理",
    # 博彩赌博
    "博彩", "网投", "投注平台", "真人娱乐", "百家乐", "老虎机", "棋牌游戏赚钱", "彩票预测",
    "时时彩", "六合彩", "北京赛车", "幸运飞艇", "赌球", "外围盘", "上分下分", "bc平台",
    # 加密货币/资金盘
    "usdt兑换", "usdt出售", "u商", "搬砖套利", "合约带单", "跟单赚钱", "量化机器人赚钱",
    "挖矿赚钱", "币圈带单", "资金盘", "跑分", "洗钱", "代收代付", "四件套", "银行卡收购",
    # 引流加微
    "加微信", "加我微信", "加v信", "加vx", "加qq群", "私聊我赚钱", "扫码进群赚钱", "进群领红包",
    "免费领红包", "红包雨", "点击链接领取", "限时福利领取",
    # 色情引流
    "约炮", "裸聊", "成人视频", "色情直播", "同城约", "小姐上门", "外围女", "福利姬",
    # 诈骗/黑产
    "代充", "低价代充", "苹果id代充", "账号出售", "实名账号出售", "接码平台", "验证码接收",
    "身份证办理", "学历办理", "征信修复", "贷款秒批", "无抵押贷款", "信用卡套现", "花呗套现",
    "发票代开", "枪支出售", "迷药出售", "催情药", "监听软件出售", "定位找人", "开房记录查询",
    # 推广营销
    "推广赚钱", "引流软件", "群发软件", "协议号出售", "电报拉人", "tg拉人", "频道推广出售",
    "粉丝出售", "点赞出售", "刷粉", "刷播放量",
]
AD_PATTERNS = [
    re.compile(r"加[\s\-_.·]*[微vV][\s\-_.·]*信?", re.I),
    re.compile(r"(日|月)赚[0-9一二三四五六七八九十百千+]+", re.I),
    re.compile(r"(稳赚|保本|无风险).{0,6}(收益|赚钱|盈利)", re.I),
    re.compile(r"(bit\.ly|t\.co|tinyurl|cutt\.ly|rebrand\.ly|shorturl|dwz\.cn|suo\.im)/", re.I),
    re.compile(r"@\w{4,}\s*(赚钱|兼职|代理|推广|福利|红包)", re.I),
]

def normalize_text(text):
    """去空格/标点/分隔符，统一小写，防变体绕过（如 刷-单、加 微 信）。"""
    t = text.lower()
    t = re.sub(r"[\s\-_.·•|/\\*+~～，。！？、；：【】()（）\[\]{}<>《》]", "", t)
    return t

def is_ad(text, cfg):
    if not text:
        return False
    if any(w and w in text for w in cfg.get("ad_whitelist", [])):
        return False
    norm = normalize_text(text)
    for kw in AD_LIBRARY + list(cfg.get("ad_keywords", [])):
        if kw and normalize_text(kw) in norm:
            return True
    return any(p.search(text) for p in AD_PATTERNS)

AD_LINK = re.compile(r"(https?://|t\.me/|www\.)", re.I)


def forward_source(msg):
    chat = msg.get("forward_from_chat") or (msg.get("forward_origin") or {}).get("chat") or {}
    if not chat:
        return None
    return {"title": chat.get("title", ""), "username": chat.get("username", "")}



# ---------------- 频道搜索 ----------------
SEARCH_ALIASES = {"推特": "x", "twitter": "x", "ins": "instagram", "哔咔": "pikapika",
                  "b站": "bilibili", "哔哩哔哩": "bilibili", "微信": "wechat"}
_search_last = {}

_INDEX_SKIP = ("getipa", "开源地址", "少年歌行频道", "宝藏频道", "下载 ipa", "下载ipa",
               "设备与安装", "来源与致谢", "作者频道", "原频道", "t.me/", "github.com")

def _index_subject(text):
    lines = []
    for ln in (text or "").split("\n"):
        low = ln.strip().lower()
        if not low or any(k in low for k in _INDEX_SKIP):
            continue
        lines.append(ln.strip())
    return "\n".join(lines)[:1200]

def channel_index_add(message_id, title, text=""):
    subject = _index_subject(text)
    desc = ""
    for ln in subject.split("\n")[1:]:
        if len(ln) >= 6:
            desc = ln[:60]; break
    idx = STATE.setdefault("channel_index", [])
    idx[:] = [e for e in idx if e.get("message_id") != message_id]
    idx.append({"message_id": message_id, "title": title[:120], "text": subject, "desc": desc})
    del idx[:-1000]; save_state()

def channel_index_remove(message_id):
    idx = STATE.get("channel_index", [])
    kept = [e for e in idx if e.get("message_id") != message_id]
    if len(kept) != len(idx):
        STATE["channel_index"] = kept
        save_state()
        return True
    return False

def channel_index_prune():
    """用频道公开预览页核对索引，删掉已被手动删除的帖子。
    只有完整翻到最旧索引之前才执行删除，抓取失败/不完整时不动索引。"""
    chan = channel_name()
    if not chan:
        return {"ok": True, "removed": [], "indexed": 0, "note": "未配置公开频道，跳过索引清理"}
    idx = STATE.get("channel_index", [])
    if not idx:
        return {"ok": True, "removed": [], "indexed": 0}
    import re as _re
    seen, before = set(), None
    min_indexed = min(e["message_id"] for e in idx)
    for _ in range(30):
        url = f"https://t.me/s/{chan}" + (f"?before={before}" if before else "")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            html = r.read().decode("utf-8", "ignore")
        ids = {int(x) for x in _re.findall(rf'data-post="{_re.escape(chan)}/(\d+)"', html)}
        if not ids:
            break
        new_ids = ids - seen
        seen |= ids
        before = min(ids)
        if before <= min_indexed or not new_ids:
            break
    else:
        return {"ok": False, "error": "预览页翻页未完成，未清理索引", "indexed": len(idx)}
    if not seen or min(seen) > min_indexed:
        return {"ok": False, "error": "预览页未覆盖全部索引，未清理", "indexed": len(idx)}
    removed = sorted(e["message_id"] for e in idx if e["message_id"] not in seen)
    if removed:
        STATE["channel_index"] = [e for e in idx if e["message_id"] in seen]
        save_state()
    return {"ok": True, "removed": removed, "indexed": len(STATE.get("channel_index", []))}

def search_channel(query):
    q = query.strip().lower()
    q = SEARCH_ALIASES.get(q, q)
    if not q:
        return []
    import re as _re
    ver_m = _re.search(r"v?\d+\.\d+(?:\.\d+)?", q)
    ver = ver_m.group(0).lstrip("v") if ver_m else ""
    name_q = _re.sub(r"v?\d+\.\d+(?:\.\d+)?", "", q).strip()
    scored = []
    for e in STATE.get("channel_index", []):
        title = e.get("title", "").lower(); text = e.get("text", "").lower()
        score = 0
        if name_q and name_q in title: score += 10
        if name_q and _re.sub(r"^[^0-9a-zA-Z\u4e00-\u9fff]+", "", title).startswith(name_q): score += 5
        if name_q and name_q in text: score += 2
        for alias, real in SEARCH_ALIASES.items():
            if alias in query and real in title: score += 8
        if ver:
            if ver in title: score += 20
            elif name_q and score: score -= 5
        if score > 0:
            scored.append((score, e["message_id"], e))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    # 同一软件多个主题帖：无版本号要求时只留编号最大（最新）一条
    seen, out = set(), []
    for _, _, e in scored:
        _t = _re.sub(r"^[^0-9a-zA-Z\u4e00-\u9fff]+", "", e.get("title", ""))
        key = _re.sub(r"[\s\-—vV]*\d+(\.\d+)+.*$", "", _t).strip().lower()[:24]
        if not ver and key in seen: continue
        seen.add(key); out.append(e)
        if len(out) >= 5: break
    return out

def schedule_auto_delete(chat_id, message_id, delay):
    """Persisted auto-delete: survives bot restart (restored on startup)."""
    q = STATE.setdefault("auto_delete_queue", [])
    q[:] = [e for e in q if not (e.get("chat_id")==chat_id and e.get("message_id")==message_id)]
    q.append({"chat_id": chat_id, "message_id": message_id, "at": time.time()+delay})
    del q[:-200]; save_state()
    def _run():
        api("deleteMessage", chat_id=chat_id, message_id=message_id)
        STATE["auto_delete_queue"] = [e for e in STATE.get("auto_delete_queue",[]) if not (e.get("chat_id")==chat_id and e.get("message_id")==message_id)]
        save_state()
    threading.Timer(delay, _run).start()

def restore_auto_deletes():
    for e in list(STATE.get("auto_delete_queue", [])):
        delay = max(0, e.get("at",0)-time.time())
        cid, mid = e.get("chat_id"), e.get("message_id")
        def _run(cid=cid, mid=mid):
            api("deleteMessage", chat_id=cid, message_id=mid)
            STATE["auto_delete_queue"] = [x for x in STATE.get("auto_delete_queue",[]) if not (x.get("chat_id")==cid and x.get("message_id")==mid)]
            save_state()
        threading.Timer(delay, _run).start()

def handle_search(chat_id, user_id, query, reply_to=None, auto_delete=False):
    now = time.time()
    if now - _search_last.get(user_id, 0) < 10:
        return
    _search_last[user_id] = now
    results = search_channel(query)
    chan = channel_name()
    if results:
        blocks = [f"🔍 找到 {len(results)} 条「{query}」相关帖子"]
        for e in results:
            desc = e.get("desc", "")
            block = f"<b>📱 {e['title']}</b>"
            if desc:
                block += f"\n{desc}"
            if chan:
                block += f"\n👉 <a href=\"https://t.me/{chan}/{e['message_id']}\">查看帖子</a>"
            blocks.append(f"<blockquote>{block}</blockquote>")
        text = "\n\n".join(blocks)
    else:
        text = f"🔍 没找到「{query}」相关帖子，换个关键词试试，或在群里 @少年歌行 请求发布。"
    # 不引用用户消息：其命令/关键词会被立即删除，引用会变成「已删除消息」
    r = api("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
            disable_web_page_preview=True)
    if auto_delete and r.get("ok"):
        schedule_auto_delete(chat_id, r["result"]["message_id"], 120)

def handle_group_message(msg):
    chat_id, user = msg["chat"]["id"], msg.get("from", {})
    text = msg.get("text") or msg.get("caption") or ""
    wh = CFG.get("warehouse_chat_id")
    if wh is not None and chat_id == wh:
        # 文件仓所有消息都留痕（文字/图片/视频/文件），方便排查与编号发布
        kind = next((k for k in ("document", "photo", "video", "animation", "audio", "voice", "sticker") if msg.get(k)), "text")
        log = STATE.setdefault("warehouse_log", [])
        entry = {"message_id": msg["message_id"], "kind": kind,
                 "text": (msg.get("text") or msg.get("caption") or "")[:4096],
                 "forward_from": forward_source(msg), "published": False}
        log[:] = [e for e in log if e.get("message_id") != msg["message_id"]] + [entry]
        del log[:-200]; save_state()
    if msg.get("document") and (wh is None or chat_id == wh):
        STATE["warehouse_last"] = {"chat_id": chat_id, "message_id": msg["message_id"],
            "file_name": msg["document"].get("file_name", ""),
            "file_size": msg["document"].get("file_size", 0),
            "file_id": msg["document"].get("file_id", ""),
            "caption": msg.get("caption", ""),
            "forward_from": forward_source(msg)}
        hist = STATE.setdefault("warehouse_history", [])
        hist.append(STATE["warehouse_last"]); del hist[:-200]
        save_state()
    # 频道搜索：/search 关键词 或 @机器人 关键词
    _t = text.strip()
    _bot = CFG.get("bot_username") or BOT_USERNAME
    _q = None
    if _t.lower().startswith("/search"):
        _q = _t[7:].strip().lstrip("@").replace(_bot, "").strip()
    elif f"@{_bot}" in _t:
        _q = _t.replace(f"@{_bot}", "").strip()
    if _q is not None:
        if _q:
            handle_search(chat_id, user.get("id", 0), _q, reply_to=msg["message_id"], auto_delete=True)
            api("deleteMessage", chat_id=chat_id, message_id=msg["message_id"])
        else:
            # 点菜单直接发出的无关键词 /search：引导补关键词，下一条消息即关键词
            STATE.setdefault("search_pending", {})[str(user.get("id", 0))] = time.time() + 60
            save_state()
            r = api("sendMessage", chat_id=chat_id,
                    text="🔍 想找什么？直接发关键词给我（60 秒内有效），比如：getipa、推特、阅读")
            api("deleteMessage", chat_id=chat_id, message_id=msg["message_id"])
            if r.get("ok"):
                _mid = r["result"]["message_id"]
                STATE.setdefault("search_prompt", {})[str(user.get("id", 0))] = {"chat_id": chat_id, "message_id": _mid}
                save_state()
                schedule_auto_delete(chat_id, _mid, 60)
        return
    # 等待补关键词的用户：下一条纯文本即搜索词
    _pend = STATE.get("search_pending", {})
    _uid = str(user.get("id", 0))
    if _pend.get(_uid, 0) > time.time() and text.strip() and not text.strip().startswith("/"):
        del _pend[_uid]
        _prompt = STATE.get("search_prompt", {}).pop(_uid, None)
        save_state()
        if _prompt:
            api("deleteMessage", chat_id=_prompt["chat_id"], message_id=_prompt["message_id"])
        handle_search(chat_id, user.get("id", 0), text.strip(), reply_to=msg["message_id"], auto_delete=True)
        api("deleteMessage", chat_id=chat_id, message_id=msg["message_id"])
        return
    # 记录最近消息 ID 供 /purge
    recent = STATE.setdefault("recent_msgs", {}).setdefault(str(chat_id), [])
    recent.append(msg["message_id"])
    del recent[:-200]
    if is_owner(user.get("id")) or (msg.get("sender_chat") or {}).get("id") == chat_id:
        return
    # 频道同步到关联群的消息（777000/is_automatic_forward）不走群管，避免媒体组合集误触发防刷屏
    if user.get("id") == 777000 or msg.get("is_automatic_forward"):
        return
    # 夜间模式
    nm = CFG["night_mode"]
    if nm.get("enabled"):
        hour = datetime.now(TZ).hour
        in_night = nm["start"] <= hour < nm["end"] if nm["start"] < nm["end"] else (hour >= nm["start"] or hour < nm["end"])
        if in_night:
            api("deleteMessage", chat_id=chat_id, message_id=msg["message_id"])
            bump_stat("night_deleted")
            return
    # 内容锁
    for kind, locked in CFG["locks"].items():
        if locked and msg.get(kind):
            api("deleteMessage", chat_id=chat_id, message_id=msg["message_id"])
            bump_stat("lock_deleted")
            return
    # 转发频道拦截
    if CFG["block_forward_channel"] and (msg.get("forward_from_chat") or {}).get("type") == "channel":
        api("deleteMessage", chat_id=chat_id, message_id=msg["message_id"])
        bump_stat("forward_deleted")
        return
    # 防刷屏：频率 + 重复内容
    uid = user.get("id")
    hist = STATE.setdefault("msg_hist", {}).setdefault(f"{chat_id}:{uid}", [])
    now = time.time()
    hist[:] = [h for h in hist if now - h[0] < 10] + [[now, text[:80]]]
    save_state()
    flood = CFG["flood_limit"] and len(hist) > CFG["flood_limit"]
    repeat = CFG["repeat_limit"] and text and sum(1 for h in hist if h[1] == text[:80]) >= CFG["repeat_limit"]
    if flood or repeat:
        api("deleteMessage", chat_id=chat_id, message_id=msg["message_id"])
        restrict(chat_id, uid, until=int(now) + CFG["flood_mute_min"] * 60)
        hist.clear(); save_state()
        _nr = send(chat_id, f"🚫 {user.get('first_name','')} 刷屏，已禁言 {CFG['flood_mute_min']} 分钟。")
        if _nr.get("ok"):  # 管理员提示 5 分钟后自动删除，保持群内纯净
            _nmid = _nr["result"]["message_id"]
            threading.Timer(300, lambda: api("deleteMessage", chat_id=chat_id, message_id=_nmid)).start()
        bump_stat("flood_muted")
        return
    # 广告拦截：内置词库+自定义词+正则，归一化防变体；累计3次禁言1小时
    if is_ad(text, CFG):
        api("deleteMessage", chat_id=chat_id, message_id=msg["message_id"])
        bump_stat("ad_deleted")
        strikes = STATE.setdefault("ad_strikes", {})
        key = f"{chat_id}:{user.get('id')}"
        strikes[key] = strikes.get(key, 0) + 1
        save_state()
        if strikes[key] >= 3:
            restrict(chat_id, user.get("id"), until=int(time.time()) + 3600)
            strikes[key] = 0
            save_state()
        return
    # 新人 24h 内发链接
    if CFG["block_links_from_new"] and AD_LINK.search(text):
        joined = STATE["joined_at"].get(f"{chat_id}:{user.get('id')}")
        if joined and time.time() - joined < 86400:
            api("deleteMessage", chat_id=chat_id, message_id=msg["message_id"])
            bump_stat("link_deleted")
            return
    # FAQ 自动回复
    for kw, answer in CFG["faq"].items():
        if kw in text:
            send(chat_id, answer, reply_to=msg["message_id"])
            return


USAGE = {
    "/pin": "⚠️ 操作不正确：/pin 需要指定消息。\n正确用法：在群里长按要置顶的消息 → 回复 → 输入 /pin 发送。",
    "/del": "⚠️ 操作不正确：/del 需要指定消息。\n正确用法：在群里长按要删除的消息 → 回复 → 输入 /del 发送。",
    "/mute": "⚠️ 操作不正确：/mute 需要指定成员。\n正确用法：在群里长按该成员的消息 → 回复 → 输入 /mute 30m 发送（支持 30m/2h/1d，默认 1 小时）。",
    "/unmute": "⚠️ 操作不正确：/unmute 需要指定成员。\n正确用法：在群里长按该成员的消息 → 回复 → 输入 /unmute 发送。",
    "/kick": "⚠️ 操作不正确：/kick 需要指定成员。\n正确用法：在群里长按该成员的消息 → 回复 → 输入 /kick 发送。",
    "/ban": "⚠️ 操作不正确：/ban 需要指定成员。\n正确用法：在群里长按该成员的消息 → 回复 → 输入 /ban 发送。",
    "/tban": "⚠️ 操作不正确：/tban 需要指定成员。\n正确用法：在群里长按该成员的消息 → 回复 → 输入 /tban 2h 发送（支持 2h/1d/1w）。",
    "/unban": "⚠️ 操作不正确：/unban 需要指定成员。\n正确用法：在群里长按该成员的消息 → 回复 → 输入 /unban 发送。",
    "/warn": "⚠️ 操作不正确：/warn 需要指定成员。\n正确用法：在群里长按该成员的消息 → 回复 → 输入 /warn 发送（累计 3 次自动禁言 1 小时）。",
    "/unwarn": "⚠️ 操作不正确：/unwarn 需要指定成员。\n正确用法：在群里长按该成员的消息 → 回复 → 输入 /unwarn 发送。",
    "/report": "⚠️ 操作不正确：/report 需要指定消息。\n正确用法：长按要举报的消息 → 回复 → 输入 /report 发送。",
    "/addad": "⚠️ 操作不正确：/addad 需要带广告词。\n正确用法：/addad 刷单",
    "/delad": "⚠️ 操作不正确：/delad 需要带广告词。\n正确用法：/delad 刷单",
    "/addfaq": "⚠️ 操作不正确：/addfaq 需要关键词和答复。\n正确用法：/addfaq 怎么安装=下载 IPA 后用签名工具自签安装",
    "/delfaq": "⚠️ 操作不正确：/delfaq 需要带关键词。\n正确用法：/delfaq 怎么安装",
    "/setwelcome": "⚠️ 操作不正确：/setwelcome 需要带欢迎语。\n正确用法：/setwelcome 欢迎 {name} 加入！请先看置顶公告。",
    "/setrules": "⚠️ 操作不正确：/setrules 需要带群规内容。\n正确用法：/setrules 禁止广告，违规禁言。",
    "/lock": "⚠️ 操作不正确：/lock 需要指定内容类型。\n正确用法：/lock sticker（可选 sticker/animation/voice/video_note）",
    "/unlock": "⚠️ 操作不正确：/unlock 需要指定内容类型。\n正确用法：/unlock sticker（可选 sticker/animation/voice/video_note）",
    "/night": "⚠️ 操作不正确：/night 需要 on 或 off。\n正确用法：/night on 开启，/night off 关闭。",
    "/purge": "⚠️ 操作不正确：/purge 需要带数量。\n正确用法：/purge 20（清理最近 20 条，最多 100）",
}
GROUP_ONLY = set(USAGE) | {"/chatid", "/rules", "/adlist"}

def handle_admin_command(msg):
    chat_id, text = msg["chat"]["id"], (msg.get("text") or "").strip()
    reply = msg.get("reply_to_message")
    parts = text.split()
    cmd = parts[0].split("@")[0] if parts else ""
    arg = text[len(parts[0]):].strip() if parts else ""
    if cmd == "/chatid":
        send(chat_id, f"本群 ID：<code>{chat_id}</code>")
        return True
    if cmd == "/rules":
        send(chat_id, CFG["rules_text"] or "群主还没设置群规。")
        return True
    if cmd == "/report":
        if not reply:
            send(chat_id, USAGE["/report"])
        if reply:
            notify_owner(f"📣 群 {chat_id} 有举报，被举报人 {reply.get('from',{}).get('first_name','')}（{reply.get('from',{}).get('id')}）：{(reply.get('text') or reply.get('caption') or '[媒体]')[:200]}")
            send(chat_id, "已举报给群主。")
        return True
    owner_cmds = ("/pin", "/del", "/mute", "/kick", "/unmute", "/warn", "/unwarn", "/ban",
                  "/unban", "/tban", "/purge", "/addad", "/delad", "/adlist", "/addfaq",
                  "/delfaq", "/setwelcome", "/setrules", "/lock", "/unlock", "/night")
    if cmd not in owner_cmds:
        return False
    anon_admin = (msg.get("sender_chat") or {}).get("id") == chat_id
    if not is_owner(msg.get("from", {}).get("id")) and not anon_admin:
        return True

    def save_cfg():
        CONFIG_PATH.write_text(json.dumps(CFG, ensure_ascii=False, indent=1), encoding="utf-8")

    if cmd == "/addad" and arg:
        CFG["ad_keywords"].append(arg); save_cfg(); send(chat_id, f"已加广告词：{arg}")
    elif cmd == "/delad" and arg:
        CFG["ad_keywords"] = [k for k in CFG["ad_keywords"] if k != arg]; save_cfg()
        send(chat_id, f"已删广告词：{arg}")
    elif cmd == "/adlist":
        send(chat_id, "自定义广告词：" + ("、".join(CFG["ad_keywords"]) or "（空，内置词库始终生效）"))
    elif cmd == "/addfaq" and "=" in arg:
        kw, ans = [x.strip() for x in arg.split("=", 1)]
        CFG["faq"][kw] = ans; save_cfg(); send(chat_id, f"已加 FAQ：{kw}")
    elif cmd == "/delfaq" and arg:
        CFG["faq"].pop(arg, None); save_cfg(); send(chat_id, f"已删 FAQ：{arg}")
    elif cmd == "/setwelcome" and arg:
        CFG["welcome_text"] = arg; save_cfg(); send(chat_id, "欢迎语已更新（{name} 为新人名字）。")
    elif cmd == "/setrules" and arg:
        CFG["rules_text"] = arg; save_cfg(); send(chat_id, "群规已更新，成员发 /rules 查看。")
    elif cmd in ("/lock", "/unlock") and arg in CFG["locks"]:
        CFG["locks"][arg] = cmd == "/lock"; save_cfg()
        send(chat_id, f"{'已锁定' if cmd == '/lock' else '已解锁'}：{arg}（sticker贴纸/animation动图/voice语音/video_note视频消息）")
    elif cmd == "/night":
        CFG["night_mode"]["enabled"] = arg == "on"; save_cfg()
        send(chat_id, f"夜间模式{'已开' if arg == 'on' else '已关'}（{CFG['night_mode']['start']}:00-{CFG['night_mode']['end']}:00 非群主消息自动删除）。")
    elif cmd == "/purge" and not arg.isdigit():
        send(chat_id, USAGE["/purge"])
    elif cmd == "/purge":
        n = min(int(arg), 100)
        ids = STATE.get("recent_msgs", {}).get(str(chat_id), [])[-n:]
        for mid in ids:
            api("deleteMessage", chat_id=chat_id, message_id=mid)
        send(chat_id, f"已清理最近 {len(ids)} 条。")
    elif cmd in ("/addad", "/delad", "/addfaq", "/delfaq", "/setwelcome", "/setrules",
                 "/lock", "/unlock") or (cmd == "/night" and arg not in ("on", "off")):
        send(chat_id, USAGE[cmd])
    elif not reply:
        send(chat_id, USAGE.get(cmd, "⚠️ 操作不正确：请回复目标消息再发这个命令。"))
    elif False:
        return True
    else:
        target = reply.get("from", {})
        target_id, tname = target.get("id"), target.get("first_name", "")
        if cmd == "/pin":
            api("pinChatMessage", chat_id=chat_id, message_id=reply["message_id"])
        elif cmd == "/del":
            api("deleteMessage", chat_id=chat_id, message_id=reply["message_id"])
        elif cmd == "/mute":
            sec = parse_duration(arg, 3600)
            restrict(chat_id, target_id, until=int(time.time()) + sec)
            send(chat_id, f"已禁言 {tname} {sec // 60} 分钟。")
        elif cmd == "/unmute":
            unrestrict(chat_id, target_id); send(chat_id, f"已解除 {tname} 禁言。")
        elif cmd == "/kick":
            api("banChatMember", chat_id=chat_id, user_id=target_id, until_date=int(time.time()) + 60)
            send(chat_id, f"已踢出 {tname}（可重新加入）。")
        elif cmd == "/ban":
            api("banChatMember", chat_id=chat_id, user_id=target_id)
            send(chat_id, f"已封禁 {tname}。")
        elif cmd == "/tban":
            sec = parse_duration(arg, 86400)
            api("banChatMember", chat_id=chat_id, user_id=target_id, until_date=int(time.time()) + sec)
            send(chat_id, f"已临时封禁 {tname} {sec // 3600} 小时。")
        elif cmd == "/unban":
            api("unbanChatMember", chat_id=chat_id, user_id=target_id, only_if_banned=True)
            send(chat_id, f"已解封 {tname}。")
        elif cmd == "/warn":
            add_warn(chat_id, target_id, tname)
        elif cmd == "/unwarn":
            STATE.setdefault("warns", {})[f"{chat_id}:{target_id}"] = 0; save_state()
            send(chat_id, f"已清除 {tname} 的警告。")
    api("deleteMessage", chat_id=chat_id, message_id=msg["message_id"])
    return True


# ---------------- 回调与私聊 ----------------
def handle_callback(cb):
    data, user_id = cb.get("data", ""), cb["from"]["id"]
    chat_id = cb["message"]["chat"]["id"]
    api("answerCallbackQuery", callback_query_id=cb["id"])
    if data.startswith("verify:"):
        if int(data.split(":")[1]) == user_id:
            unrestrict(chat_id, user_id)
            api("deleteMessage", chat_id=chat_id, message_id=cb["message"]["message_id"])
            name = cb["from"].get("first_name", "新朋友")
            send(chat_id, CFG["welcome_text"].format(name=name))
        return
    if not is_owner(user_id):
        return
    if data.startswith(("cfm:", "cnc:")):
        pid = data.split(":", 1)[1]
        pend = STATE.get("pending", {}).pop(pid, None)
        save_state()
        if not pend:
            send(chat_id, "这个样本已处理或已过期。")
            return
        if data.startswith("cnc:"):
            for mid in pend["preview_ids"]:
                api("deleteMessage", chat_id=chat_id, message_id=mid)
            send(chat_id, "❌ 已取消，样本已删除。")
            return
        links = []
        for target in pend["targets"]:
            for payload in pend["messages"]:
                ok, mid = send_payload(target, payload)
                if ok and isinstance(target, str) and target.startswith("@"):
                    links.append(f"https://t.me/{target.lstrip('@')}/{mid}")
                elif not ok:
                    send(chat_id, f"发布到 {target} 失败：{mid}")
        for mid in pend["preview_ids"]:
            api("deleteMessage", chat_id=chat_id, message_id=mid)
        send(chat_id, "✅ 已发布到频道，样本已删除。\n" + "\n".join(links))
        return
    d = DRAFTS.get(user_id)
    if data.startswith("tgt:") and d:
        d["target"] = CFG["targets"][int(data.split(":")[1])]
        d["step"] = "content"
        send(chat_id, f"发到「{d['target']['name']}」。现在发帖子内容：纯文字直接发；图文发图片并在说明里写正文。")
    elif data == "pub:now" and d:
        ok, r = publish(d)
        DRAFTS.pop(user_id, None)
        send(chat_id, "✅ 已发布。" if ok else f"发布失败：{r.get('description', '')[:200]}")
    elif data == "pub:schedule" and d:
        d["step"] = "schedule"
        send(chat_id, "发发布时间，如「明天 09:00」或「2026-12-16 09:00」。")
    elif data == "pub:cancel":
        DRAFTS.pop(user_id, None)
        send(chat_id, "已取消。")


HELP = """🤖 群管+发帖机器人


/start — 显示本说明
/newpost — 新建帖子（图文+按钮，可定时）
/scheduled — 查看定时帖子
/stats — 今日统计
/myid — 查看我的 ID
/search 关键词 — 搜索频道帖子（群里也可 @机器人 关键词）


/chatid — 查看本群 ID
/rules — 查看群规
/report — 举报（回复目标消息发送）

（回复目标消息发送）
/pin — 置顶该消息
/del — 删除该消息
/mute 30m — 禁言（支持 30m/2h/1d/1w，默认 1 小时）
/unmute — 解除禁言
/kick — 踢出（可重新加入）
/ban — 永久封禁
/tban 2h — 临时封禁（支持 2h/1d/1w）
/unban — 解除封禁
/warn — 警告一次（累计 3 次自动禁言 1 小时）
/unwarn — 清除警告记录

（群里发送）
/addad 词 — 添加自定义广告词
/delad 词 — 删除自定义广告词
/adlist — 查看自定义广告词
/addfaq 词=答 — 添加关键词自动回复
/delfaq 词 — 删除关键词自动回复
/setwelcome 文 — 设置欢迎语（{name} 为新人名字）
/setrules 文 — 设置群规
/lock sticker — 锁定内容（sticker/animation/voice/video_note）
/unlock sticker — 解锁内容
/night on — 开启夜间模式（/night off 关闭）
/purge 20 — 批量清理最近消息（最多 100 条）"""


def set_bot_commands():
    private = [
    {"command": "start", "description": "显示功能说明"},
    {"command": "newpost", "description": "新建帖子（图文+按钮，可定时）"},
    {"command": "scheduled", "description": "查看定时帖子"},
    {"command": "stats", "description": "今日统计"},
    {"command": "myid", "description": "查看我的 ID"},
    {"command": "search", "description": "搜索频道帖子"},
    ]
    group = [
    {"command": "search", "description": "搜索频道帖子"},
    {"command": "chatid", "description": "查看本群 ID"},
    {"command": "rules", "description": "查看群规"},
    {"command": "report", "description": "举报（回复目标消息）"},
    {"command": "pin", "description": "置顶（回复消息，群主）"},
    {"command": "del", "description": "删除（回复消息，群主）"},
    {"command": "mute", "description": "禁言 30m（回复消息，群主）"},
    {"command": "unmute", "description": "解除禁言（回复消息，群主）"},
    {"command": "kick", "description": "踢出（回复消息，群主）"},
    {"command": "ban", "description": "封禁（回复消息，群主）"},
    {"command": "tban", "description": "临时封禁 2h（回复消息，群主）"},
    {"command": "unban", "description": "解封（回复消息，群主）"},
    {"command": "warn", "description": "警告（回复消息，群主）"},
    {"command": "unwarn", "description": "清除警告（回复消息，群主）"},
    {"command": "purge", "description": "批量清理消息（群主）"},
    ]
    api("setMyCommands", commands=private, scope={"type": "all_private_chats"})
    api("setMyCommands", commands=group, scope={"type": "all_group_chats"})
    api("setMyCommands", commands=group, scope={"type": "all_chat_administrators"})
    for t in CFG["targets"]:
        cid = t.get("chat_id")
        if isinstance(cid, int):
            api("setMyCommands", commands=group, scope={"type": "chat", "chat_id": cid})
    api("setChatMenuButton", menu_button={"type": "commands"})


def handle_private(msg):
    chat_id, user_id = msg["chat"]["id"], msg["from"]["id"]
    text = (msg.get("text") or "").strip()
    if text == "/myid":
        send(chat_id, f"你的 ID：<code>{user_id}</code>\n填进 config.json 的 owner_ids。")
        return
    if text.lower().startswith("/search"):
        _q = text[7:].strip()
        if _q:
            handle_search(chat_id, user_id, _q)
        else:
            STATE.setdefault("search_pending", {})[str(user_id)] = time.time() + 120
            save_state()
            send(chat_id, "🔍 想找什么？直接发关键词给我，比如：getipa、推特、阅读")
        return
    _pend = STATE.get("search_pending", {})
    if _pend.get(str(user_id), 0) > time.time() and text and not text.startswith("/"):
        del _pend[str(user_id)]; save_state()
        handle_search(chat_id, user_id, text)
        return
    if not is_owner(user_id):
        send(chat_id, "这是私人管理机器人。找频道帖子可用 /search 关键词。")
        return
    if text in ("/start", "/help"):
        send(chat_id, HELP)
    elif text == "/newpost":
        start_post(chat_id, user_id)
    elif text == "/scheduled":
        items = STATE["scheduled"]
        if not items:
            send(chat_id, "没有定时帖子。")
        else:
            lines = [f"• {datetime.fromtimestamp(i['at'], TZ).strftime('%m-%d %H:%M')} "
                     f"→ {i['draft']['target']['name']}" for i in items]
            send(chat_id, "⏰ 定时帖子：\n" + "\n".join(lines))
    elif text == "/stats":
        day = datetime.now(TZ).strftime("%Y-%m-%d")
        s = STATE["stats"].get(day, {})
        send(chat_id, f"📊 {day}：入群 {s.get('joined', 0)}，删广告 {s.get('ad_deleted', 0)}，"
                      f"删新人链接 {s.get('link_deleted', 0)}，验证超时踢出 {s.get('verify_kicked', 0)}")
    elif text.split("@")[0].split()[0] in GROUP_ONLY if text.startswith("/") else False:
        cmd0 = text.split("@")[0].split()[0]
        send(chat_id, USAGE.get(cmd0, f"⚠️ 操作不正确：{cmd0} 是群里用的命令，请到群组里发送。"))
    elif not handle_draft(chat_id, user_id, msg):
        send(chat_id, "⚠️ 没看懂。发 /start 查看功能说明，或 /newpost 新建帖子。")


# ---------------- 对话发帖 API（Muse 调用） ----------------
POST_API_KEY = os.environ.get("POST_API_KEY", "").strip()
POST_API_PORT = int(os.environ.get("POST_API_PORT", "8787"))

def _body_text(body):
    """正文兼容 text/caption 两字段（284 无字主贴根因：caption 被静默丢弃）。"""
    return body.get("text") or body.get("caption") or ""

def _has_text(s):
    return bool(re.sub(r"<[^>]+>", "", s or "").strip())

EMPTY_CAPTION_ERR = "拒绝发送：text/caption 均为空（防无字主贴/无标题文件贴），请带正文或一行标题"

def send_payload(chat_id, payload, extra_row=None):
    """按 payload 发一条消息到 chat_id，返回 (ok, message_id或错误)。"""
    buttons = [row[:] for row in payload.get("buttons") or []]
    if extra_row:
        buttons.append(extra_row)
    markup = {"inline_keyboard": buttons} if buttons else None
    text = _body_text(payload)
    if (payload.get("photo_b64") or payload.get("document_b64")
            or payload.get("document_upload_url") or payload.get("photo")
            or payload.get("document")) and not _has_text(text):
        return False, EMPTY_CAPTION_ERR
    if payload.get("copy_latest_warehouse"):
        src = STATE.get("warehouse_last")
        if not src:
            return False, "仓库群暂无文件记录"
        r = api("copyMessage", chat_id=chat_id, from_chat_id=src["chat_id"],
                message_id=src["message_id"], caption=text or None,
                parse_mode="HTML" if text else None, reply_markup=markup)
    elif payload.get("photo_b64"):
        r = send_file_b64(chat_id, payload["photo_b64"], payload.get("filename", "banner.jpg"),
            text, buttons or None, kind="photo")
    elif payload.get("document_b64"):
        r = send_file_b64(chat_id, payload["document_b64"], payload.get("filename", "file.ipa"),
            text, buttons or None, kind="document")
    elif payload.get("document_upload_url"):
        r = send_document_upload(chat_id, payload["document_upload_url"],
            payload.get("filename", "file.ipa"), text, buttons or None)
    elif payload.get("photo"):
        r = api("sendPhoto", chat_id=chat_id, photo=payload["photo"],
                caption=text, parse_mode="HTML", reply_markup=markup)
    elif payload.get("document"):
        r = api("sendDocument", chat_id=chat_id, document=payload["document"],
                caption=text, parse_mode="HTML", reply_markup=markup)
    else:
        r = api("sendMessage", chat_id=chat_id, text=text,
                parse_mode="HTML", reply_markup=markup)
    if r.get("ok"):
        return True, r["result"]["message_id"]
    return False, str(r.get("description", ""))[:300]


def api_post(body):
    # preview_messages 不需要 chat_id（样本发给 owner 私聊），须在取 chat_id 前处理
    if not body.get("preview_messages") and "chat_id" not in body:
        raise KeyError("chat_id")
    draft = {"target": {"name": str(body.get("chat_id")), "chat_id": body.get("chat_id")},
             "text": _body_text(body), "photo": body.get("photo"), "document": body.get("document"), "thumbnail": body.get("thumbnail"),
             "buttons": body.get("buttons")}
    if body.get("schedule_at"):
        dt = parse_schedule(body["schedule_at"])
        if not dt:
            return 400, {"ok": False, "error": "schedule_at 格式应为 2026-12-16 09:00 或 明天 09:00"}
        STATE["scheduled"].append({"at": dt.timestamp(), "draft": draft})
        save_state()
        return 200, {"ok": True, "scheduled_at": dt.strftime("%Y-%m-%d %H:%M")}
    if body.get("preview_messages"):
        owner = CFG["owner_ids"][0]
        pid = uuid.uuid4().hex[:8]
        preview_ids = []
        msgs = body["preview_messages"]
        for i, payload in enumerate(msgs):
            extra = ([{"text": "✅ 确认发布到频道", "callback_data": f"cfm:{pid}"},
                      {"text": "❌ 取消", "callback_data": f"cnc:{pid}"}]
                     if i == len(msgs) - 1 else None)
            ok, mid = send_payload(owner, payload, extra)
            if not ok:
                return 502, {"ok": False, "error": mid}
            preview_ids.append(mid)
        STATE.setdefault("pending", {})[pid] = {
            "messages": msgs, "preview_ids": preview_ids,
            "targets": body.get("targets") or [t.get("chat_id") if isinstance(t, dict) else t for t in CFG.get("targets", [])]}
        save_state()
        return 200, {"ok": True, "preview_id": pid, "preview_message_ids": preview_ids}
    if body.get("copy_latest_warehouse") or body.get("copy_warehouse_message_id"):
        if body.get("copy_warehouse_message_id"):
            src = next((e for e in STATE.get("warehouse_history", [])
                        if e.get("message_id") == body["copy_warehouse_message_id"]), None)
            if not src:
                return 404, {"ok": False, "error": "文件仓无此编号记录"}
        else:
            src = STATE.get("warehouse_last")
        if not src:
            return 404, {"ok": False, "error": "仓库群暂无文件记录，先把文件发到仓库群"}
        if body.get("thumbnail_b64") and src.get("file_id"):
            # 带 logo 缩略图补挂：用 file_id 重发 document 并指定 thumbnail（大文件不经服务器流量）
            import base64 as _b64
            boundary = uuid.uuid4().hex
            parts = []
            def _f(name, value):
                parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
            _f("chat_id", str(body["chat_id"])); _f("document", src["file_id"])
            if _body_text(body):
                _f("caption", _body_text(body)); _f("parse_mode", "HTML")
            if body.get("buttons"):
                _f("reply_markup", json.dumps({"inline_keyboard": body["buttons"]}))
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"thumbnail\"; filename=\"thumb.jpg\"\r\nContent-Type: image/jpeg\r\n\r\n".encode()
                         + _b64.b64decode(body["thumbnail_b64"]) + b"\r\n")
            parts.append(f"--{boundary}--\r\n".encode())
            req = urllib.request.Request(f"{API}/sendDocument", data=b"".join(parts),
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    r = json.loads(resp.read())
            except urllib.error.HTTPError as e:
                r = {"ok": False, "description": e.read().decode(errors="ignore")[:300]}
            if not r.get("ok"):
                return 502, {"ok": False, "error": str(r.get("description", ""))[:300]}
            return 200, {"ok": True, "message_id": r["result"]["message_id"],
                         "file_name": src.get("file_name"), "file_size": src.get("file_size")}
        r = api("copyMessage", chat_id=body["chat_id"],
                from_chat_id=src["chat_id"], message_id=src["message_id"],
                caption=_body_text(body) or None,
                parse_mode="HTML" if _body_text(body) else None,
                reply_markup={"inline_keyboard": body["buttons"]} if body.get("buttons") else None)
        if not r.get("ok"):
            return 502, {"ok": False, "error": str(r.get("description", ""))[:300]}
        return 200, {"ok": True, "message_id": r["result"]["message_id"],
                     "file_name": src.get("file_name"), "file_size": src.get("file_size")}
    if body.get("copy_from"):
        src = body["copy_from"]
        r = api("copyMessage", chat_id=body["chat_id"],
                from_chat_id=src["chat_id"], message_id=src["message_id"],
                caption=_body_text(body) or None,
                parse_mode="HTML" if _body_text(body) else None,
                reply_markup={"inline_keyboard": body["buttons"]} if body.get("buttons") else None)
        if not r.get("ok"):
            return 502, {"ok": False, "error": str(r.get("description", ""))[:300]}
        return 200, {"ok": True, "message_id": r["result"]["message_id"]}
    if body.get("photo_b64") or body.get("document_b64"):
        if not _has_text(_body_text(body)):
            return 400, {"ok": False, "error": EMPTY_CAPTION_ERR}
        kind = "photo" if body.get("photo_b64") else "document"
        r = send_file_b64(body["chat_id"], body[kind + "_b64"],
            body.get("filename", "banner.jpg" if kind == "photo" else "file.ipa"),
            _body_text(body), body.get("buttons"), kind=kind,
            thumbnail_b64=body.get("thumbnail_b64"))
        if not r.get("ok"):
            return 502, {"ok": False, "error": str(r.get("description", ""))[:300]}
        return 200, {"ok": True, "message_id": r["result"]["message_id"],
                     "chat_id": r["result"]["chat"]["id"],
                     "thumbnail_ok": bool((r["result"].get("document") or {}).get("thumbnail"))}
    if body.get("document_upload_url"):
        if not _has_text(_body_text(body)):
            return 400, {"ok": False, "error": EMPTY_CAPTION_ERR}
        r = send_document_upload(body["chat_id"], body["document_upload_url"],
            body.get("filename", "file.ipa"), _body_text(body),
            body.get("buttons"), body.get("thumbnail"),
            thumbnail_b64=body.get("thumbnail_b64"))
        if not r.get("ok"):
            return 502, {"ok": False, "error": str(r.get("description", ""))[:300]}
        return 200, {"ok": True, "message_id": r["result"]["message_id"],
                     "chat_id": r["result"]["chat"]["id"],
                     "thumbnail_ok": bool((r["result"].get("document") or {}).get("thumbnail"))}
    if body.get("media_group_files"):
        if not 2 <= len(body["media_group_files"]) <= 10:
            return 400, {"ok": False, "error": "media_group_files needs 2-10 files"}
        if not _has_text(_body_text(body)):
            return 400, {"ok": False, "error": EMPTY_CAPTION_ERR}
        r = send_media_group_files(body["chat_id"], body["media_group_files"],
                                   _body_text(body), body.get("buttons"))
        if not r.get("ok"):
            return 502, {"ok": False, "error": str(r.get("description", ""))[:300]}
        ids = [m["message_id"] for m in r["result"]]
        out = {"ok": True, "message_ids": ids, "chat_id": r["result"][0]["chat"]["id"]}
        if body.get("buttons"):
            br = api("editMessageReplyMarkup", chat_id=body["chat_id"], message_id=ids[-1],
                     reply_markup={"inline_keyboard": body["buttons"]})
            out["buttons_ok"] = bool(br.get("ok"))
        return 200, out
    if body.get("media_group_warehouse_ids"):
        hist = {e["message_id"]: e for e in STATE.get("warehouse_history", [])}
        wanted = list(dict.fromkeys(body["media_group_warehouse_ids"]))
        missing = [i for i in wanted if i not in hist or not hist[i].get("file_id")]
        if missing:
            return 400, {"ok": False, "error": f"warehouse files missing file_id: {missing}"}
        body["media_group"] = [{"type": "document", "media": hist[i]["file_id"]}
                               for i in wanted]
    if body.get("media_group"):
        if not 2 <= len(body["media_group"]) <= 10:
            return 400, {"ok": False,
                         "error": f"media_group needs 2-10 files, got {len(body['media_group'])}"}
        caption = _body_text(body)
        if not _has_text(caption):
            return 400, {"ok": False, "error": EMPTY_CAPTION_ERR}
        if len(re.sub(r"<[^>]+>", "", caption)) > 1024:
            return 400, {"ok": False, "error": "media_group caption exceeds 1024 characters"}
        media = []
        for i, m in enumerate(body["media_group"]):
            item = {"type": m["type"], "media": m["media"]}
            if i == len(body["media_group"]) - 1 and caption:
                item["caption"] = caption
                item["parse_mode"] = "HTML"
            media.append(item)
        r = api("sendMediaGroup", chat_id=body["chat_id"], media=media)
        if not r.get("ok"):
            return 502, {"ok": False, "error": str(r.get("description", ""))[:300]}
        ids = [m["message_id"] for m in r["result"]]
        out = {"ok": True, "message_ids": ids,
               "chat_id": r["result"][0]["chat"]["id"]}
        if body.get("buttons"):
            br = api("editMessageReplyMarkup", chat_id=body["chat_id"], message_id=ids[-1],
                     reply_markup={"inline_keyboard": body["buttons"]})
            out["buttons_ok"] = bool(br.get("ok"))
            if not br.get("ok"):
                out["buttons_error"] = str(br.get("description", ""))[:300]
        return 200, out
    if not _has_text(draft.get("text")):
        return 400, {"ok": False, "error": EMPTY_CAPTION_ERR}
    ok, r = publish(draft)
    if not ok:
        return 502, {"ok": False, "error": r.get("description", "")[:300]}
    return 200, {"ok": True, "message_id": r["result"]["message_id"],
                 "chat_id": r["result"]["chat"]["id"]}


def api_edit(body):
    markup = {"inline_keyboard": body["buttons"]} if body.get("buttons") else None
    if body.get("buttons_only"):
        r = api("editMessageReplyMarkup", chat_id=body["chat_id"],
                message_id=body["message_id"], reply_markup=markup)
        return (200, {"ok": True}) if r.get("ok") else (502, {"ok": False, "error": r.get("description", "")[:300]})
    if body.get("photo_b64"):
        import base64 as _b64
        r = edit_media_photo(body["chat_id"], body["message_id"], body["photo_b64"],
                             caption=_body_text(body), buttons=body.get("buttons"))
    elif body.get("photo") or body.get("caption") is not None:
        r = api("editMessageCaption", chat_id=body["chat_id"], message_id=body["message_id"],
                caption=body.get("caption", body.get("text", "")), parse_mode="HTML",
                reply_markup=markup)
    else:
        r = api("editMessageText", chat_id=body["chat_id"], message_id=body["message_id"],
                text=body.get("text", ""), parse_mode="HTML", reply_markup=markup)
    return (200, {"ok": True}) if r.get("ok") else (502, {"ok": False, "error": r.get("description", "")[:300]})


class PostAPIHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self.reply(200, {"ok": True})
        else:
            self.reply(404, {"ok": False})

    def do_POST(self):
        if self.headers.get("Authorization") != f"Bearer {POST_API_KEY}":
            self.reply(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        except Exception:
            self.reply(400, {"ok": False, "error": "invalid json"})
            return
        try:
            if self.path == "/post":
                code, obj = api_post(body)
                # 新帖自动登记搜索索引（仅频道帖）
                try:
                    if code == 200 and obj.get("message_id") and str(body.get("chat_id", "")).startswith("@"):
                        import re as _re
                        _plain = _re.sub(r"<[^>]+>", "", body.get("text", "")).strip()
                        _title = _plain.split("\n")[0].strip() if _plain else body.get("filename", "")
                        if _title and not _title.startswith("⬇️"):
                            channel_index_add(obj["message_id"], _title, _plain)
                except Exception:
                    pass
            elif self.path == "/edit":
                code, obj = api_edit(body)
                try:
                    _raw = body.get("caption") or body.get("text") or ""
                    if code == 200 and _raw and any(
                            e.get("message_id") == body.get("message_id")
                            for e in STATE.get("channel_index", [])):
                        import re as _re
                        _plain = _re.sub(r"<[^>]+>", "", _raw).strip()
                        _title = _plain.split("\n")[0].strip() if _plain else ""
                        if _title and not _title.startswith("⬇️"):
                            channel_index_add(body["message_id"], _title, _plain)
                except Exception:
                    pass
            elif self.path == "/delete":
                r = api("deleteMessage", chat_id=body["chat_id"], message_id=body["message_id"])
                code, obj = (200, {"ok": True}) if r.get("ok") else (502, {"ok": False, "error": r.get("description", "")[:300]})
                if code == 200:
                    channel_index_remove(body["message_id"])
            elif self.path == "/exec":
                # 远程运维：持 POST_API_KEY 才能调用（等同 SSH 权限，密钥勿泄露）
                cmd = str(body.get("cmd", ""))[:4000]
                if not cmd:
                    code, obj = 400, {"ok": False, "error": "missing cmd"}
                else:
                    try:
                        r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                                           timeout=min(int(body.get("timeout", 120)), 300))
                        code, obj = 200, {"ok": True, "exit": r.returncode,
                                          "stdout": r.stdout[-8000:], "stderr": r.stderr[-4000:]}
                    except subprocess.TimeoutExpired:
                        code, obj = 200, {"ok": False, "error": "timeout"}
            elif self.path == "/index":
                if body.get("prune"):
                    obj = channel_index_prune()
                    code = 200 if obj.get("ok") else 502
                    self.reply(code, obj)
                    return
                for e in body.get("entries", []):
                    channel_index_add(int(e["message_id"]), e.get("title", ""), e.get("text", ""))
                code, obj = 200, {"ok": True, "indexed": len(STATE.get("channel_index", []))}
            elif self.path == "/warehouse":
                if body.get("mark_published"):
                    for e in STATE.get("warehouse_history", []) + STATE.get("warehouse_log", []):
                        if e.get("message_id") == body["mark_published"]:
                            e["published"] = True
                    save_state()
                src = STATE.get("warehouse_last")
                if body.get("message_id"):
                    src = next((e for e in STATE.get("warehouse_history", [])
                                if e.get("message_id") == body["message_id"]), src)
                if not src:
                    code, obj = 404, {"ok": False, "error": "仓库群暂无文件记录"}
                else:
                    obj = {"ok": True, **{k: src.get(k) for k in
                           ("file_name", "file_size", "caption", "message_id", "forward_from")},
                           "log": STATE.get("warehouse_log", [])[-50:],
                           "history": [{k: e.get(k) for k in
                                        ("message_id", "file_name", "file_size", "forward_from", "published")}
                                       for e in STATE.get("warehouse_history", [])]}
                    if body.get("download") and src.get("file_id") and src.get("file_size", 0) <= 20*1024*1024:
                        gf = api("getFile", file_id=src["file_id"])
                        if gf.get("ok"):
                            import urllib.request, base64 as _b64
                            url = f"https://api.telegram.org/file/bot{TOKEN}/{gf['result']['file_path']}"
                            with urllib.request.urlopen(url, timeout=120) as resp:
                                obj["file_b64"] = _b64.b64encode(resp.read()).decode()
                    code = 200
            elif self.path == "/pin":
                r = api("pinChatMessage", chat_id=body["chat_id"], message_id=body["message_id"])
                code, obj = (200, {"ok": True}) if r.get("ok") else (502, {"ok": False, "error": r.get("description", "")[:300]})
            else:
                code, obj = 404, {"ok": False}
        except KeyError as e:
            code, obj = 400, {"ok": False, "error": f"missing field {e}"}
        self.reply(code, obj)


def start_post_api():
    if not POST_API_KEY:
        return
    server = ThreadingHTTPServer(("0.0.0.0", POST_API_PORT), PostAPIHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"发帖 API 已开启：端口 {POST_API_PORT}", flush=True)


def scheduler_loop():
    while True:
        now = time.time()
        due = [i for i in STATE["scheduled"] if i["at"] <= now]
        for item in due:
            publish(item["draft"])
            STATE["scheduled"].remove(item)
            save_state()
        time.sleep(20)


def main():
    if not TOKEN:
        sys.exit("缺少环境变量 BOT_TOKEN。用法：BOT_TOKEN=你的token python3 bot.py")
    me = api("getMe")
    if not me.get("ok"):
        sys.exit(f"token 无效或网络不通：{me.get('description', '')[:200]}")
    global BOT_USERNAME
    BOT_USERNAME = me["result"]["username"]
    set_bot_commands()
    restore_auto_deletes()
    print(f"机器人 @{BOT_USERNAME} 已启动", flush=True)
    threading.Thread(target=scheduler_loop, daemon=True).start()
    start_post_api()
    offset = STATE.get("offset", 0)
    while True:
        r = api("getUpdates", offset=offset, timeout=50,
                allowed_updates=["message", "callback_query"])
        if not r.get("ok"):
            time.sleep(3)
            continue
        for upd in r["result"]:
            offset = upd["update_id"] + 1
            STATE["offset"] = offset
            try:
                if "callback_query" in upd:
                    handle_callback(upd["callback_query"])
                elif "message" in upd:
                    msg = upd["message"]
                    if msg.get("new_chat_members"):
                        handle_new_members(msg)
                    elif msg.get("left_chat_member"):
                        if CFG["delete_service_msgs"]:
                            api("deleteMessage", chat_id=msg["chat"]["id"], message_id=msg["message_id"])
                    elif msg["chat"]["type"] == "private":
                        handle_private(msg)
                    elif not handle_admin_command(msg):
                        handle_group_message(msg)
            except Exception as e:
                print(f"[handle] error: {e}", flush=True)
        save_state()


if __name__ == "__main__":
    main()
