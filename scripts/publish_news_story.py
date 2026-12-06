"""Photo-only restyling and posting, isolated from the news publisher."""
from argparse import ArgumentParser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import base64
import hashlib
import hmac
import html
import json
import os
import re
import subprocess
import time
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from PIL import Image
import requests
from render_news_story import render

DUBAI = timezone(timedelta(hours=4))
GAP = timedelta(minutes=1445)
PROFILE = "dubainewshub"
BOT = "secretarymodedubaibot"
ROOT = Path(__file__).resolve().parents[1]
HISTORY = Path("storage/dubai_news/published_history.json")
STATE = Path("storage/telegram_stories/state.json")
REQUEST = Path("config/telegram_stories_request.json")
PHOTO_HOSTS = {
    "media.assettype.com", "api.emirates247.com", "assets.aboutamazon.com",
    "www.mediaoffice.abudhabi", "mediaoffice.abudhabi", "www.mediaoffice.ae",
    "mediaoffice.ae", "www.wam.ae", "wam.ae", "www.rta.ae",
}
MONTH = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
Image.MAX_IMAGE_PIXELS = 30_000_000

def parse(ts):
    value = datetime.fromisoformat(str(ts).replace("Z","+00:00"))
    if value.tzinfo is None:
        raise ValueError("missing time zone")
    return value

def read(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default

def new_state():
    # Single approved test is the first actual send; observe the full gap from it.
    return {"last_confirmed_at":"2026-12-05T16:46:49.769072+00:00",
            "last_attempt_day":"2026-12-05","used_ids":[1829]}

def save(state, msg):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2, sort_keys=True)+"\n", encoding="utf-8")
    subprocess.run(["git","add","--",str(STATE)], check=True)
    if subprocess.run(["git","diff","--cached","--quiet"]).returncode == 0:
        return
    subprocess.run(["git","commit","-m",msg+" [skip ci]"], check=True)
    subprocess.run(["git","push","origin","HEAD:main"], check=True)

def telegram(token, method, fields=None, jpg=None):
    try:
        params = {"json":fields or {}} if jpg is None else {
            "data":fields, "files":{"card":("story.jpg",jpg,"image/jpeg")}
        }
        response = requests.post(f"https://api.telegram.org/bot{token}/{method}",
                                 timeout=(5,20), allow_redirects=False, **params)
        if response.status_code != 200:
            raise RuntimeError(f"Telegram {method}: HTTP {response.status_code}")
        result = response.json()
        if result.get("ok") is not True:
            raise RuntimeError(f"Telegram did not confirm {method}")
        return result["result"]
    except (requests.RequestException, ValueError, KeyError):
        raise RuntimeError(f"Uncertain Telegram response for {method}; no retries") from None

def connected(token, state):
    if telegram(token,"getMe").get("username","").lower() != BOT:
        raise RuntimeError("Unexpected Stories bot")
    key = base64.urlsafe_b64encode(hmac.new(token.encode(),b"rudubainews/story-connection/v1",hashlib.sha256).digest())
    box = Fernet(key)
    cached = None
    try:
        if state.get("connection"):
            cached = box.decrypt(state["connection"].encode()).decode()
    except (InvalidToken, UnicodeError):
        pass
    def verify(connection_id):
        row = telegram(token,"getBusinessConnection",{"business_connection_id":connection_id})
        rights = row.get("rights") or {}
        if (row.get("user",{}).get("username","").lower() != PROFILE or
                not row.get("is_enabled") or not rights.get("can_manage_stories") or
                {k for k,v in rights.items() if v} - {"can_manage_stories","can_view_messages"}):
            raise RuntimeError("Profile or Stories permission no longer matches")
    if cached:
        try:
            verify(cached)
            return cached
        except RuntimeError:
            pass
    updates = telegram(token,"getUpdates",{"limit":100,"timeout":0,
                                             "allowed_updates":["business_connection"]})
    matches = [x["business_connection"] for x in updates if "business_connection" in x and
               x["business_connection"].get("user",{}).get("username","").lower() == PROFILE]
    if not matches or not matches[-1].get("is_enabled"):
        raise RuntimeError("No current Stories connection; reconnect the dedicated bot")
    identifier = matches[-1]["id"]
    verify(identifier)
    state["connection"] = box.encrypt(identifier.encode()).decode()
    save(state,"Persist encrypted Stories connection")
    return identifier

def photo_url(item):
    url = html.unescape(str(item.get("image_url") or ""))
    try:
        fields = urlsplit(url)
        if (fields.scheme == "https" and fields.hostname in PHOTO_HOSTS and
                fields.port in (None,443) and not fields.username and not fields.password):
            return url
    except ValueError:
        pass
    return None

def candidates(history, now, used):
    selected = []
    for story in history:
        p = story.get("publication") or {}
        msg = p.get("message_id")
        if (type(msg) is not int or msg in used or p.get("with_image") is not True or
                str(p.get("telegram_channel_id","")).lower() != "@rudubainews" or
                (story.get("source_verification") or {}).get("status") != "approved" or not photo_url(story)):
            continue
        try:
            published = parse(p["published_at"])
        except (KeyError, ValueError, TypeError):
            continue
        if timedelta(0) <= now - published <= timedelta(hours=26):
            score = (story.get("editorial_metrics") or {}).get("quality_score")
            selected.append((score if type(score) in (int,float) else 0, published, story))
    selected.sort(key=lambda x:(x[0],x[1]),reverse=True)
    return [x[2] for x in selected]

def save_photo(url, path):
    with requests.get(url,stream=True,timeout=(5,12),allow_redirects=False) as response:
        if response.status_code != 200 or not response.headers.get("Content-Type","").startswith("image/"):
            return False
        size = 0
        with path.open("wb") as output:
            for data in response.iter_content(65536):
                size += len(data)
                if size > 9_000_000:
                    return False
                output.write(data)
    return size > 0

def printable(value):
    return " ".join(html.unescape(re.sub("<[^>]+>","",value)).split())

RELATIVE_DATE = re.compile(
    r"\b(?:сегодня(?:шн\w*)?|вчера(?:шн\w*)?|завтра(?:шн\w*)?|послезавтра|позавчера|"
    r"на\s+этой\s+неделе|в\s+эти\s+выходные|на\s+следующей\s+неделе)\b", re.I
)

MONTH_PATTERN = "|".join(MONTH)
DATE_WINDOW = re.compile(
    rf"\bс\s+\d{{1,2}}(?:\s+(?:{MONTH_PATTERN}))?\s+(?:по|до)\s+"
    rf"(?P<day>\d{{1,2}})\s+(?P<month>{MONTH_PATTERN})(?:\s+(?P<year>20\d{{2}}))?\b",
    re.I,
)

def window_ends_during_story(card_copy, published, now):
    # Do not turn a dated guide into a 24-hour recommendation after it ends.
    # Without a printed year, use the valid calendar date nearest the original post.
    published = published.astimezone(DUBAI)
    story_end = now.astimezone(DUBAI) + timedelta(hours=24)
    for line in card_copy[:2]:
        for match in DATE_WINDOW.finditer(line):
            day = int(match["day"])
            month = MONTH.index(match["month"].lower()) + 1
            years = ([int(match["year"])] if match["year"] else
                     range(published.year - 1, published.year + 2))
            dates = []
            for year in years:
                try:
                    dates.append(datetime(year, month, day, tzinfo=DUBAI))
                except ValueError:
                    continue
            if not dates:
                return True
            end = min(dates, key=lambda value: abs(value - published))
            if end + timedelta(days=1) <= story_end:
                return True
    return False

def copy(item):
    parts = (item.get("summary_ru") or "").splitlines()
    title = re.sub(r"^[\W_]+","",printable(next((p for p in parts if printable(p)),"")))
    if not title or len(title)>105:
        raise ValueError("Unavailable or overlong headline")
    deck = ""
    for para in parts[1:]:
        sentence = re.sub(r"^[\W_]+","",printable(para))
        sentence = re.split(r"(?<=[.!?])\s+(?=[А-ЯA-Z])",sentence,maxsplit=1)[0]
        if 18 <= len(sentence) <= 88 and sentence.endswith((".", "!", "?")):
            deck = sentence
            break
    # Stories are seen after the publication day, so date-relative copy can mislead.
    if RELATIVE_DATE.search(title) or RELATIVE_DATE.search(deck):
        raise ValueError("Story needs self-contained dates")
    topic = "Город"
    for pattern, label in [(r"дорог|метро|объезд|парков|транспорт|движен","Транспорт"),
                           (r"фестив|выстав|музе|концерт|шоу","События"),
                           (r"жиль|недвижим|аренд|квартир","Жильё")]:
        if re.search(pattern,title,re.I):
            topic = label
            break
    stamp = parse(item["publication"]["published_at"]).astimezone(DUBAI)
    source = re.sub(r"[^A-Za-zА-Яа-яЁё0-9 .-]","",str(item.get("source_name") or ""))[:70]
    return title, deck, topic, f"{stamp.day} {MONTH[stamp.month-1]}", f"Источник: {source}" if source else "@rudubainews"

def run(mode):
    os.chdir(ROOT)
    token = os.getenv("STORIES_BOT_TOKEN","")
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+",token):
        raise RuntimeError("Stories token missing or invalid")
    state = read(STATE,new_state())
    identifier = connected(token,state)
    if mode == "probe":
        print("Stories connection verified. No story sent.")
        return
    slot = parse(read(REQUEST,{})["scheduled_for"])
    now = datetime.now(timezone.utc)
    if not timedelta(minutes=-3) <= now-slot <= timedelta(hours=3):
        print("Request stale or too early. No story.")
        return
    day = slot.astimezone(DUBAI).date().isoformat()
    if now.astimezone(DUBAI).date().isoformat() != day or state.get("last_attempt_day")==day:
        print("Wrong Dubai day or already attempted. No story.")
        return
    prior = max(parse(state["last_confirmed_at"]), parse(state.get("last_attempt_at") or state["last_confirmed_at"]))
    remaining = (prior + GAP - now).total_seconds()
    if remaining > 480:
        print("Minimum interval has not passed. No story.")
        return
    if remaining > 0:
        time.sleep(remaining+1)
    now = datetime.now(timezone.utc)
    if now.astimezone(DUBAI).date().isoformat() != day:
        print("Dubai date changed. No story.")
        return
    options = candidates(read(HISTORY,[]),now,set(state.get("used_ids",[])))
    with TemporaryDirectory() as scratch:
        photo, card = Path(scratch)/"photo", Path(scratch)/"story.jpg"
        for item in options:
            try:
                story_copy = copy(item)
                published = parse(item["publication"]["published_at"])
                if window_ends_during_story(story_copy, published, now):
                    continue
                if not save_photo(photo_url(item),photo):
                    continue
                render(photo,*story_copy,card)
            except (OSError, ValueError, Image.DecompressionBombError, requests.RequestException):
                continue
            msg = item["publication"]["message_id"]
            link = f"https://t.me/rudubainews/{msg}"
            area = {"position":{"x_percentage":50,"y_percentage":82.083,
                                "width_percentage":84.815,"height_percentage":4.583,
                                "rotation_angle":0,"corner_radius_percentage":0.926},
                    "type":{"type":"link","url":link}}
            state.update(last_attempt_day=day,last_attempt_post=msg,last_attempt_at=now.isoformat(),
                         used_ids=(state.get("used_ids",[])+[msg])[-180:])
            # A durable reservation prevents duplicates even if Telegram or the runner times out.
            save(state,"Reserve one photo Story publication")
            result = telegram(token,"postStory", {
                "business_connection_id":identifier,"active_period":"86400",
                "content":json.dumps({"type":"photo","photo":"attach://card"}),
                "caption":f"{copy(item)[0]}\n{link}","areas":json.dumps([area]),"post_to_chat_page":"false"
            },jpg=card.read_bytes())
            if type(result.get("id")) is not int or result.get("chat",{}).get("username","").lower()!=PROFILE:
                raise RuntimeError("Storage reservation kept; Telegram outcome unverified")
            state.update(last_confirmed_at=datetime.now(timezone.utc).isoformat(),
                         last_confirmed_story_id=result["id"],last_confirmed_post=msg)
            print(f"Confirmed story ID {result['id']} for channel post {msg}")
            save(state,"Record confirmed photo Story")
            return
    print("No verified recent channel photo suitable for a story.")

if __name__ == "__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["probe","publish"])
    try:
        run(p.parse_args().mode)
    except RuntimeError as ex:
        raise SystemExit(str(ex)) from None
