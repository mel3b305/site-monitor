#!/usr/bin/env python3
"""مراقب مواقع أبو أنس — يفحص المواقع ويرسل تنبيه على تليجرام إذا طاح موقع أو رجع.

MODE=check    (كل ٥ دقايق)  تنبيه بس إذا تغيّرت حالة موقع
MODE=summary  (كل سبت)       تقرير أسبوعي + أيام الشهادات
MODE=test     (تشغيل يدوي)   رسالة تجربة + تقرير
"""
import json
import os
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

KW = timezone(timedelta(hours=3))
STATE = "state.json"
SITES_FILE = "sites.txt"
TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
MODE = os.environ.get("MODE", "check").strip() or "check"
CERT_WARN_DAYS = 14


def load_sites():
    sites = []
    with open(SITES_FILE, encoding="utf-8") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if line and line not in sites:
                sites.append(line)
    return sites


def probe(url, timeout=20):
    """يرجع (شغّال؟، السبب). أي رد من السيرفر أقل من 500 = شغّال (حتى 401 للمواقع المقفلة)."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (site-monitor)"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except urllib.error.URLError as e:
        reason = e.reason
        if isinstance(reason, ssl.SSLError):
            return False, "مشكلة في شهادة الأمان SSL"
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return False, "ما يرد (timeout)"
        return False, "ما يرد (" + type(reason).__name__ + ")"
    except (socket.timeout, TimeoutError):
        return False, "ما يرد (timeout)"
    except Exception as e:  # noqa: BLE001
        return False, "خطأ: " + type(e).__name__
    if code >= 500:
        return False, f"خطأ في السيرفر HTTP {code}"
    return True, f"HTTP {code}"


def check(url):
    ok, why = probe(url)
    tries = 1
    while not ok and tries < 3:  # نعيد مرتين قبل ما نعتبره طايح عشان ما يطلع إنذار كاذب
        time.sleep(15)
        ok, why = probe(url)
        tries += 1
    return ok, why


def cert_days(host):
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, 443), timeout=15) as s:
            with ctx.wrap_socket(s, server_hostname=host) as ss:
                exp = ss.getpeercert()["notAfter"]
        return int((ssl.cert_time_to_seconds(exp) - time.time()) // 86400)
    except Exception:  # noqa: BLE001
        return None


def tg(text):
    if not TOKEN or not CHAT:
        print("[telegram not configured]\n" + text)
        return False
    data = urllib.parse.urlencode({"chat_id": CHAT, "text": text, "disable_web_page_preview": "true"}).encode()
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=data, timeout=20) as r:
            return r.status == 200
    except Exception as e:  # noqa: BLE001
        print("telegram error:", type(e).__name__, getattr(e, "code", ""))
        return False


def label(url):
    p = urllib.parse.urlparse(url)
    return (p.hostname or url) + (p.path if p.path not in ("", "/") else "")


def kw_time(ts=None):
    return datetime.fromtimestamp(ts or time.time(), KW).strftime("%H:%M")


def duration(sec):
    m = max(1, int(sec // 60))
    if m < 60:
        return f"{m} دقيقة"
    h, m = divmod(m, 60)
    return f"{h} ساعة" + (f" و{m} دقيقة" if m else "")


def main():
    sites = load_sites()
    try:
        with open(STATE, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    st = state.setdefault("sites", {})
    now = time.time()

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = dict(zip(sites, ex.map(check, sites)))

    went_down, came_up, changed = [], [], False
    for url, (ok, why) in results.items():
        prev = st.get(url)
        was_up = True if prev is None else prev.get("up", True)
        if not ok and was_up:
            went_down.append((url, why))
            st[url] = {"up": False, "since": now, "why": why}
            changed = True
        elif ok and not was_up:
            came_up.append((url, now - prev.get("since", now)))
            st[url] = {"up": True, "since": now}
            changed = True
        elif prev is None:
            st[url] = {"up": ok, "since": now}
            changed = True
    for url in list(st):
        if url not in sites:
            del st[url]
            changed = True

    down_now = [u for u in sites if not st[u]["up"]]
    if went_down:
        if len(down_now) == len(sites) and len(sites) > 1:
            tg("🔴 السيرفر كله طايح!\n"
               f"ولا موقع من مواقعك ({len(sites)}) يرد من الساعة {kw_time()}.\n"
               "افتح لوحة كونتابو my.contabo.com وتأكد إن السيرفر Running، وإذا Stopped اضغط ▶ تشغيل.")
        else:
            lines = "\n".join(f"• {label(u)} — {why}" for u, why in went_down)
            tg(f"🔴 موقع طايح ({kw_time()})\n{lines}")
    if came_up:
        if not down_now and len(came_up) == len(sites) and len(sites) > 1:
            longest = max(d for _, d in came_up)
            tg(f"✅ رجعت كل المواقع تشتغل ({kw_time()})\nكانت طايحة {duration(longest)}.")
        else:
            lines = "\n".join(f"• {label(u)} — كان طايح {duration(d)}" for u, d in came_up)
            tg(f"✅ رجع يشتغل ({kw_time()})\n{lines}")

    if MODE in ("summary", "test"):
        hosts = []
        for u in sites:
            h = urllib.parse.urlparse(u).hostname
            if h and h not in hosts:
                hosts.append(h)
        certs = {h: cert_days(h) for h in hosts}
        head = "✅ مراقب المواقع شغّال — هذي رسالة تجربة." if MODE == "test" else "📊 تقرير الأسبوع لمواقعك"
        status = "\n".join(("🟢 " if st[u]["up"] else "🔴 ") + label(u) for u in sites)
        warn = [f"⚠️ شهادة {h} باقي لها {d} يوم" for h, d in certs.items() if d is not None and d < CERT_WARN_DAYS]
        tail = "\n".join(warn) if warn else "🔒 كل شهادات الأمان سليمة (أقل وحدة باقي لها " + \
            str(min([d for d in certs.values() if d is not None] or [0])) + " يوم)."
        tg(f"{head}\n\n{status}\n\n{tail}\n\nأفحصها كل ٥ دقايق تقريباً، وأنبهك أول ما يطيح شي.")
        state["last_summary"] = now
        changed = True

    if changed:
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
    print(f"checked {len(sites)} sites — down: {len(down_now)} — mode: {MODE}")


if __name__ == "__main__":
    main()
