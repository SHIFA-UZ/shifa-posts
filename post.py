#!/usr/bin/env python3
"""Posts the day's Shifa post to the Telegram channel and to Instagram.

Run once a day. On schedule.json "start_date" (Tashkent time) each channel
gets its "first_post"; every following day the next one. A day on hold, or one whose caption still has a
[placeholder], is not posted; the admin gets a Telegram message instead.

  python3 post.py                 post today's day
  python3 post.py --dry-run       show what would be posted, send nothing
  python3 post.py --day 7         post day 7 regardless of the date
  python3 post.py --only telegram one channel only

Secrets come from the environment:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHANNEL (@name or -100... id),
  TELEGRAM_ADMIN_CHAT_ID (optional, for reminders and errors),
  IG_USER_ID, IG_ACCESS_TOKEN, IMAGE_BASE_URL (public https folder that
  serves posts/NN/n.jpg), IG_API_HOST (default graph.instagram.com),
  FTP_HOST, FTP_USER, FTP_PASSWORD, FTP_DIR (optional: copy the day's
  images to a web folder over FTPS before Instagram reads them).
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TG_CAPTION_MAX = 1024
IG_CAPTION_MAX = 2200


def load_captions():
    text = (ROOT / "captions.md").read_text(encoding="utf-8")
    parts = re.split(r"^## (\d+)\s*$", text, flags=re.M)
    return {int(parts[i]): parts[i + 1].strip() for i in range(1, len(parts), 2)}


def images_for(day):
    folder = ROOT / "posts" / f"{day:02d}"
    return sorted(folder.glob("*.jpg"), key=lambda p: int(p.stem))


def today_day(schedule):
    if not schedule.get("start_date"):
        return None
    start = dt.date.fromisoformat(schedule["start_date"])
    now = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=schedule.get("timezone_offset_hours", 5))
    return (now.date() - start).days + 1


def hold_reason(day, schedule, captions):
    reason = schedule.get("hold", {}).get(str(day))
    if reason:
        return reason
    if day not in captions:
        return "no caption"
    if re.search(r"\[[^\]]+\]", captions[day]):
        return "caption still has a [placeholder]"
    if not images_for(day):
        return "no images"
    return None


def http(url, data=None, headers=None, timeout=120):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"HTTP {e.code} from {urllib.parse.urlsplit(url).netloc}: {body}") from None


def multipart(fields, files):
    boundary = uuid.uuid4().hex
    out = []
    for k, v in fields.items():
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8"))
    for k, path in files.items():
        out.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{path.name}"\r\n'
            f"Content-Type: image/jpeg\r\n\r\n".encode("utf-8") + path.read_bytes() + b"\r\n"
        )
    out.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(out), {"Content-Type": f"multipart/form-data; boundary={boundary}"}


class Telegram:
    def __init__(self, token):
        self.base = f"https://api.telegram.org/bot{token}/"

    def call(self, method, fields, files=None):
        try:
            if files:
                data, headers = multipart(fields, files)
                res = http(self.base + method, data, headers)
            else:
                res = http(self.base + method, urllib.parse.urlencode(fields).encode("utf-8") if fields else None)
        except RuntimeError as e:
            raise RuntimeError(f"{method}: {e}") from None
        if not res.get("ok"):
            raise RuntimeError(f"Telegram {method}: {res}")
        return res["result"]

    def post(self, chat, images, caption, poll=None):
        if len(images) == 1:
            self.call("sendPhoto", {"chat_id": chat, "caption": caption}, {"photo": images[0]})
        else:
            for start in range(0, len(images), 10):
                chunk = images[start:start + 10]
                media = [{"type": "photo", "media": f"attach://f{i}"} for i in range(len(chunk))]
                if start == 0:
                    media[0]["caption"] = caption
                self.call("sendMediaGroup", {"chat_id": chat, "media": json.dumps(media, ensure_ascii=False)},
                          {f"f{i}": p for i, p in enumerate(chunk)})
        if poll:
            self.call("sendPoll", {"chat_id": chat, "question": poll["question"],
                                   "options": json.dumps(poll["options"], ensure_ascii=False), "is_anonymous": "true"})

    def message(self, chat, text):
        self.call("sendMessage", {"chat_id": chat, "text": text})


def ftp_upload(day, images):
    import ftplib
    ftp = ftplib.FTP_TLS(os.environ["FTP_HOST"], timeout=60)
    ftp.login(os.environ["FTP_USER"], os.environ["FTP_PASSWORD"])
    ftp.prot_p()
    path = os.environ.get("FTP_DIR", "posts").strip("/").split("/") + [f"{day:02d}"]
    for part in path:
        try:
            ftp.mkd(part)
        except ftplib.error_perm:
            pass
        ftp.cwd(part)
    for img in images:
        with img.open("rb") as f:
            ftp.storbinary(f"STOR {img.name}", f)
    ftp.quit()


class Instagram:
    HOSTS = ("graph.instagram.com", "graph.facebook.com")

    def __init__(self, user_id, token, host=None):
        self.user_id = user_id
        self.token = token
        self.use(host or self.HOSTS[0])
        self.fixed = bool(host)

    def use(self, host):
        self.host = host
        self.base = f"https://{host}/{self.user_id}/"
        self.root = f"https://{host}/"

    def connect(self):
        """Finds the API host that accepts this key. Returns the account's username."""
        errors = []
        for host in ([self.host] if self.fixed else self.HOSTS):
            self.use(host)
            try:
                return self.call(self.root + self.user_id, {"fields": "username"}, post=False).get("username", "?")
            except Exception as e:
                errors.append(f"{host}: {e}")
        raise RuntimeError(" | ".join(errors))

    def call(self, url, params=None, post=True):
        params = dict(params or {}, access_token=self.token)
        q = urllib.parse.urlencode(params)
        return http(url, q.encode() if post else None) if post else http(url + "?" + q)

    def wait(self, container):
        for _ in range(30):
            status = self.call(self.root + container, {"fields": "status_code"}, post=False).get("status_code")
            if status == "FINISHED":
                return
            if status in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"Instagram container {container}: {status}")
            time.sleep(5)
        raise RuntimeError(f"Instagram container {container} not ready after 150 s")

    def post(self, urls, caption):
        self.connect()
        if len(urls) == 1:
            cid = self.call(self.base + "media", {"image_url": urls[0], "caption": caption})["id"]
        else:
            children = []
            for u in urls[:10]:
                child = self.call(self.base + "media", {"image_url": u, "is_carousel_item": "true"})["id"]
                self.wait(child)
                children.append(child)
            cid = self.call(self.base + "media", {"media_type": "CAROUSEL", "children": ",".join(children),
                                                  "caption": caption})["id"]
        self.wait(cid)
        return self.call(self.base + "media_publish", {"creation_id": cid})["id"]


def check():
    """Asks each service whether the keys are valid. Posts nothing."""
    env = os.environ
    ok = True
    if env.get("TELEGRAM_BOT_TOKEN") and env.get("TELEGRAM_CHANNEL"):
        try:
            tg = Telegram(env["TELEGRAM_BOT_TOKEN"])
            me = tg.call("getMe", {})
            chat = tg.call("getChat", {"chat_id": env["TELEGRAM_CHANNEL"]})
            member = tg.call("getChatMember", {"chat_id": env["TELEGRAM_CHANNEL"], "user_id": me["id"]})
            may_post = member.get("status") == "creator" or (member.get("status") == "administrator" and member.get("can_post_messages"))
            print(f"telegram: bot found, channel found (type {chat.get('type')}), bot role {member.get('status')}, may post: {bool(may_post)}")
            ok = ok and bool(may_post)
        except Exception as e:
            ok = False
            print(f"telegram: FAILED: {e}")
    else:
        print("telegram: TELEGRAM_BOT_TOKEN or TELEGRAM_CHANNEL is not set")
    if env.get("IG_USER_ID") and env.get("IG_ACCESS_TOKEN"):
        try:
            ig = Instagram(env["IG_USER_ID"], env["IG_ACCESS_TOKEN"], env.get("IG_API_HOST") or None)
            name = ig.connect()
            limit = ig.call(ig.base + "content_publishing_limit", {"fields": "quota_usage,config"}, post=False)
            print(f"instagram: account {name} found on {ig.host}, key accepted, publishing limit readable: {limit.get('data')}")
        except Exception as e:
            ok = False
            print(f"instagram: FAILED: {e}")
    else:
        print("instagram: IG_USER_ID or IG_ACCESS_TOKEN is not set")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", type=int)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", choices=["telegram", "instagram"])
    ap.add_argument("--check", action="store_true", help="ask the services whether the keys work; sends nothing")
    args = ap.parse_args()
    if args.check:
        return check()

    schedule = json.loads((ROOT / "schedule.json").read_text(encoding="utf-8"))
    state_path = ROOT / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    captions = load_captions()
    env = os.environ
    tg = Telegram(env["TELEGRAM_BOT_TOKEN"]) if env.get("TELEGRAM_BOT_TOKEN") else None
    admin = env.get("TELEGRAM_ADMIN_CHAT_ID")

    def tell_admin(text):
        print(text)
        if tg and admin and not args.dry_run:
            try:
                tg.message(admin, text)
            except Exception as e:  # a failed reminder must not hide the real result
                print(f"could not message the admin: {e}")

    index = today_day(schedule)  # 1 on the start date
    if args.day is None and index is None:
        print("schedule.json has no start_date: nothing to post.")
        return 0

    # GitHub can start a scheduled run hours late. One that starts outside the evening
    # (19:00 to 23:59 local) would post at night, or post the next day's post early.
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule" and args.day is None:
        local = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=schedule.get("timezone_offset_hours", 5))
        if local.hour < 19:
            tell_admin(f"Shifa posts: the scheduled run started at {local:%H:%M} local time, outside 19:00 to 23:59. Nothing was posted.")
            return 0

    failed = False
    channels = [args.only] if args.only else ["telegram", "instagram"]
    for channel in channels:
        first = schedule.get("channels", {}).get(channel, {}).get("first_post", 1)
        day = args.day or index + first - 1
        if day < first or day > 60:
            print(f"{channel}: post {day} is outside {first} to 60, nothing to post.")
            continue

        # Reminder a day ahead, so a post on hold can still be filled in.
        if not args.day and day + 1 <= 60:
            r = hold_reason(day + 1, schedule, captions)
            if r:
                tell_admin(f"Shifa posts: tomorrow {channel} gets post {day + 1} and it is on hold: {r}.")

        reason = hold_reason(day, schedule, captions)
        if reason:
            tell_admin(f"Shifa posts: post {day} was NOT posted to {channel}, it is on hold: {reason}.")
            continue

        images = images_for(day)
        tags = schedule.get("hashtags", "")
        poll = schedule.get("polls", {}).get(str(day))
        if channel == "instagram" and poll:
            caption = captions[day] + "\n\n" + schedule["instagram_poll_note"] + "\n\n" + tags
        else:
            caption = captions[day] + "\n\n" + tags
        limit = TG_CAPTION_MAX if channel == "telegram" else IG_CAPTION_MAX
        if len(caption) > limit:
            failed = True
            tell_admin(f"Shifa posts: post {day} was NOT posted to {channel}, the caption is too long ({len(caption)} characters).")
            continue

        done = state["posted"].setdefault(str(day), {})
        if done.get(channel):
            print(f"post {day}: {channel} already posted at {done[channel]}, skipping")
            continue
        if args.dry_run:
            print(f"--- post {day} -> {channel}: {len(images)} image(s) {[p.name for p in images]}"
                  f"{', poll' if poll and channel == 'telegram' else ''}\n{caption}\n")
            continue
        try:
            if channel == "telegram":
                if not tg or not env.get("TELEGRAM_CHANNEL"):
                    raise RuntimeError("TELEGRAM_BOT_TOKEN or TELEGRAM_CHANNEL is not set")
                tg.post(env["TELEGRAM_CHANNEL"], images, caption, poll)
            else:
                for k in ("IG_USER_ID", "IG_ACCESS_TOKEN", "IMAGE_BASE_URL"):
                    if not env.get(k):
                        raise RuntimeError(f"{k} is not set")
                if env.get("FTP_HOST"):
                    ftp_upload(day, images)
                base = env["IMAGE_BASE_URL"].rstrip("/")
                urls = [f"{base}/{day:02d}/{p.name}" for p in images]
                Instagram(env["IG_USER_ID"], env["IG_ACCESS_TOKEN"], env.get("IG_API_HOST") or None).post(urls, caption)
            done[channel] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            state_path.write_text(json.dumps(state, indent=1) + "\n", encoding="utf-8")
            print(f"post {day}: posted to {channel}")
        except Exception as e:
            failed = True
            tell_admin(f"Shifa posts: post {day} FAILED on {channel}: {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
