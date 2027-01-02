"""Persisted case definitions. Issued NFT records and immutable artwork are never rewritten."""
import base64
import binascii
import copy
import hashlib
import io
import json
import math
import re
import time
import uuid

from PIL import Image, UnidentifiedImageError

from nft_art import CATALOG as BASE_CATALOG, VALID_SLUGS, preview_for
from daily_case import TIER as FREE_TIER
from economy_limits import MAX_PAYOUT, MIN_NFT_PRICE

BASE_LABELS = dict(zip(BASE_CATALOG, ("⚪ Обычный", "🔵 Редкий", "🟣 Эпический", "🟡 Легендарный", "🔴 Секретный", "❄️ Зимний", "🎁 Бесплатный")))
BASE_XP = dict(zip(BASE_CATALOG, (300,400,500,600,800,700,900)))
SCHEMA = """
CREATE TABLE IF NOT EXISTS fp_case_luck(
 id INTEGER PRIMARY KEY CHECK(id=1), multiplier INTEGER NOT NULL CHECK(multiplier IN (1,2,4)),
 expires BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS fp_case_settings(
 id INTEGER PRIMARY KEY CHECK(id=1), revision BIGINT NOT NULL DEFAULT 0,
 definitions JSONB NOT NULL DEFAULT '{}'::jsonb);
INSERT INTO fp_case_settings(id) VALUES(1) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS fp_case_art(
 slug TEXT PRIMARY KEY, tier TEXT NOT NULL, name TEXT NOT NULL,
 digest TEXT UNIQUE NOT NULL, preview BYTEA NOT NULL);
"""
MAX_CASE_ITEMS = 20
MAX_EVENTS = 30
MAX_ART_BYTES = 350_000
MAX_PRICE = MAX_PAYOUT


def default_cases():
    return {t: {"label": BASE_LABELS[t], "items": copy.deepcopy(items), "xp": BASE_XP[t],
                "start": None, "end": None, "retired": []} for t,items in BASE_CATALOG.items()}


def snapshot(c, lock=False):
    c.execute("SELECT revision,definitions FROM fp_case_settings WHERE id=1"+(" FOR UPDATE" if lock else ""))
    revision,overrides=c.fetchone()
    cases=default_cases()
    cases.update(overrides or {})
    # Daily limits, odds and jackpot remain immutable in the case editor.
    cases[FREE_TIER]=default_cases()[FREE_TIER]
    return int(revision),cases


def is_open(case, now=None):
    now = time.time() if now is None else now
    return case["start"] is None or case["start"] <= now < case["end"]


def active_catalog(cases, now=None):
    now = time.time() if now is None else now
    return {t:d["items"] for t,d in cases.items() if is_open(d,now)}


def labels(cases):
    return {t:d["label"] for t,d in cases.items()}


def album_catalog(cases, owned=(), claimed=(), now=None):
    # Ended collections remain claimable/visible for participants; upcoming collections
    # are not counted until opening begins. No historic NFT or claim is erased.
    seen=set(owned)|set(claimed)
    return {t:d["items"] for t,d in cases.items() if is_open(d,now) or t in seen}


def xp_for(cases):
    return {t:d["xp"] for t,d in cases.items()}


def clean_name(value, limit=45):
    if not isinstance(value,str):raise ValueError("Введите название")
    value=" ".join(value.split())
    if not 1<=len(value)<=limit or any(ord(ch)<32 or ch in '<>&' for ch in value):
        raise ValueError("Название: 1–45 символов, без < > &")
    return value


def positive_int(value, maximum, title):
    if type(value) is not int and not (isinstance(value,str) and re.fullmatch(r"[0-9]{1,16}",value)):
        raise ValueError(title+" — целое положительное число")
    n=int(value)
    if not 1<=n<=maximum:raise ValueError(title+" вне допустимого диапазона")
    return n


def weight_value(value):
    if isinstance(value,bool):raise ValueError("Вес выпадения должен быть числом")
    try:n=float(value)
    except (TypeError,ValueError,OverflowError):raise ValueError("Укажите вес выпадения")
    if not math.isfinite(n) or not 0.000001<=n<=1_000_000:
        raise ValueError("Вес выпадения: от 0,000001 до 1 000 000")
    return n


def image_digest(im):
    # Compare decoded pictures, independent of file format or webp compression.
    small=im.convert("RGBA").resize((64,64),Image.Resampling.LANCZOS)
    return hashlib.sha256(small.tobytes()).hexdigest()


def decode_art(data):
    if not isinstance(data,str) or len(data)>4*((MAX_ART_BYTES+2)//3):
        raise ValueError("Картинка слишком большая (максимум 350 КБ после сжатия)")
    try:
        raw=base64.b64decode(data,validate=True)
        if len(raw)>MAX_ART_BYTES:raise ValueError
        with Image.open(io.BytesIO(raw)) as im:
            if im.format not in ("PNG","WEBP","JPEG") or max(im.size)>4096 or min(im.size)<32 or im.width*im.height>8_000_000 or getattr(im,"n_frames",1)!=1:
                raise ValueError
            im.load()
            rgba=im.convert("RGBA")
            rgba.thumbnail((320,320),Image.Resampling.LANCZOS)
            if rgba.getchannel("A").getextrema()[1]<128:raise ValueError
            out=io.BytesIO();rgba.save(out,"WEBP",quality=87,method=3)
            preview=out.getvalue()
            with Image.open(io.BytesIO(preview)) as saved:
                return preview,image_digest(saved)
    except (ValueError, OSError, binascii.Error, Image.DecompressionBombError, UnidentifiedImageError):
        raise ValueError("Некорректная картинка. Используйте обычный PNG, JPEG или WebP") from None


def validate_items(raw, previous, reserved, make_slug):
    if not isinstance(raw,list) or not 1<=len(raw)<=MAX_CASE_ITEMS:
        raise ValueError("В кейсе должно быть от 1 до 20 NFT")
    old={i["slug"]:i for i in previous}
    slugs=set();names=dict(reserved);items=[];arts=[]
    for entry in raw:
        if not isinstance(entry,dict):raise ValueError("Некорректный NFT")
        name=clean_name(entry.get("name"))
        slug=entry.get("slug")
        if slug is not None and (not isinstance(slug,str) or not re.fullmatch(r"[a-z0-9]{1,64}",slug)):
            raise ValueError("Некорректный ID NFT")
        if name.casefold() in names and (names[name.casefold()]!=slug or not slug):
            raise ValueError("NFT с таким названием уже есть в другом кейсе или каталоге")
        if slug:
            if slug not in old or entry.get("image"):raise ValueError("Нельзя менять ID или картинку существующего NFT")
        else:
            preview,digest=decode_art(entry.get("image"))
            slug=make_slug()
            arts.append((slug,name,digest,preview))
        if slug in slugs or any(i["name"].casefold()==name.casefold() for i in items):
            raise ValueError("NFT не должны повторяться")
        slugs.add(slug)
        price=positive_int(entry.get("price"),MAX_PRICE,"Цена")
        if price<MIN_NFT_PRICE:
            raise ValueError("Минимальная цена NFT — 1 млн ¢")
        items.append(dict(slug=slug,name=name,price=price,
                          weight=weight_value(entry.get("weight"))))
    return items,arts


def event_dates(start,end,now):
    if type(start) is not int or type(end) is not int or not now-120<=start<=now+180*86400 or not 300<=end-start<=90*86400 or end<=now:
        raise ValueError("Срок события: от 5 минут до 90 дней, начало сейчас или в будущем")
    return start,end


def admin_view(c):
    revision,cases=snapshot(c)
    now=int(time.time())
    return dict(revision=revision, cases=[dict(tier=t,**d,active=is_open(d,now)) for t,d in cases.items() if t!=FREE_TIER], now=now)


def admin_save(c, actor, payload, now=None):
    """Validate and commit the complete new case in a single locked transaction."""
    if not isinstance(payload,dict):raise ValueError("Некорректные параметры")
    now=int(time.time() if now is None else now)
    revision,cases=snapshot(c,True)
    if type(payload.get("revision")) is not int or payload["revision"]!=revision:
        raise ValueError("Кейсы изменились. Обновите панель и попробуйте снова")
    tier=payload.get("tier")
    if tier==FREE_TIER:raise ValueError("Бесплатный кейс защищён от изменения")
    creating=tier=="new"
    if creating:
        if len(cases)-len(BASE_CATALOG)>=MAX_EVENTS:raise ValueError("Достигнут лимит временных коллекций")
        tier="e"+uuid.uuid4().hex[:10]
        start,end=event_dates(payload.get("start"),payload.get("end"),now)
        label="🎟 "+clean_name(payload.get("label"),36)
        xp=positive_int(payload.get("xp"),2000,"Награда XP")
        previous=[]
    else:
        if not isinstance(tier,str) or tier not in cases:raise ValueError("Кейс не найден")
        old=cases[tier]
        if old["start"] is not None and now>=old["start"]:
            raise ValueError("Начавшуюся временную коллекцию нельзя изменять")
        start,end,label,xp=old["start"],old["end"],old["label"],old["xp"]
        previous=old["items"]+old.get("retired",[])
        if start is not None:
            start,end=event_dates(payload.get("start"),payload.get("end"),now)
            label="🎟 "+clean_name(payload.get("label"),36)
            xp=positive_int(payload.get("xp"),2000,"Награда XP")
    if any(t!=tier and d["label"].casefold()==label.casefold() for t,d in cases.items()):
        raise ValueError("Коллекция с таким названием уже существует")
    # Original and retired names are reserved to prevent a second type with the same identity.
    reserved={i["name"].casefold():i["slug"] for group in BASE_CATALOG.values() for i in group}
    reserved["diamond crown"]="diamondcrown"
    reserved.update({i["name"].casefold():i["slug"] for t,d in cases.items() if t!=tier for i in d["items"]+d.get("retired",[])})
    c.execute("SELECT name,slug,digest FROM fp_case_art")
    existing_art=c.fetchall()
    reserved.update({name.casefold():slug for name,slug,_ in existing_art})
    items,arts=validate_items(payload.get("items"),previous,reserved,lambda:"n"+uuid.uuid4().hex[:20])
    if len(previous)+len(arts)>300:raise ValueError("Достигнут лимит истории предметов кейса")
    if arts:
        digests={digest for _,_,digest in existing_art}
        for slug in VALID_SLUGS:
            with Image.open(io.BytesIO(preview_for(slug))) as im:digests.add(image_digest(im))
        for slug,name,digest,preview in arts:
            if digest in digests:raise ValueError("Такая картинка NFT уже используется")
            digests.add(digest)
            c.execute("INSERT INTO fp_case_art(slug,tier,name,digest,preview) VALUES(%s,%s,%s,%s,%s)",(slug,tier,name,digest,preview))
    included={i["slug"] for i in items}
    retired=[i for i in previous if i["slug"] not in included]
    cases[tier]=dict(label=label,items=items,xp=xp,start=start,end=end,retired=retired)
    c.execute("UPDATE fp_case_settings SET definitions=%s::jsonb,revision=revision+1 WHERE id=1",(json.dumps(cases,ensure_ascii=False),))
    c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,%s,%s)",(actor,"case:create" if creating else "case:edit",f"{tier} · {label} · {len(items)} NFT"))
    return tier


def custom_preview(c,slug):
    if not isinstance(slug,str) or not re.fullmatch(r"n[0-9a-f]{20}",slug):return None
    c.execute("SELECT preview FROM fp_case_art WHERE slug=%s",(slug,))
    row=c.fetchone()
    return bytes(row[0]) if row else None


def luck_state(c, now=None):
    now = int(time.time() if now is None else now)
    c.execute("SELECT multiplier,expires FROM fp_case_luck WHERE id=1")
    row = c.fetchone()
    if row and row[1] > now:
        return dict(x=row[0], end=row[1], now=now)
    return dict(x=1, end=0, now=now)


def set_luck(c, actor, payload, now=None):
    if not isinstance(payload, dict):
        raise ValueError("Некорректные параметры")
    x, minutes = payload.get("x"), payload.get("minutes")
    if type(x) is not int or x not in (1, 2, 4):
        raise ValueError("Выберите ×2 или ×4")
    if x == 1:
        minutes = 0
    elif type(minutes) is not int or not 1 <= minutes <= 10080:
        raise ValueError("Укажите от 1 до 10080 минут")
    now = int(time.time() if now is None else now)
    c.execute("""INSERT INTO fp_case_luck(id,multiplier,expires) VALUES(1,%s,%s)
                 ON CONFLICT(id) DO UPDATE SET multiplier=excluded.multiplier, expires=excluded.expires""",
              (x, now+60*minutes))
    c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,%s,%s)",
              (actor, "cases:luck", f"×{x} · {minutes} мин"))
    return luck_state(c, now)


def boosted(pool, x):
    """Multiply the top three probabilities without changing their relative weights."""
    if x not in (2, 4) or len(pool) < 4:
        return pool
    if any(i.get("fixed_chance") for i in pool):
        # Keep the jackpot fixed. Boost only the other two premium models.
        eligible = [i for i in pool if not i.get("fixed_chance")]
        top_two = sorted(eligible, key=lambda i: (-i["price"],i["weight"]))[:2]
        high = sum(i["weight"] for i in top_two)
        total = sum(i["weight"] for i in eligible)
        if not 0 < high < total:
            return pool
        goal = min(total, high*x)
        return [i if i.get("fixed_chance") else dict(i, weight=i["weight"]*(
                goal/high if i in top_two else (total-goal)/(total-high))) for i in pool]
    top = set(sorted(range(len(pool)), key=lambda k: (-pool[k]["price"],-k))[:3])
    total = sum(i["weight"] for i in pool)
    share = sum(pool[k]["weight"] for k in sorted(top))/total
    if not 0 < share < .28:
        return pool
    goal = min(.28, share*x)
    return [dict(i, weight=i["weight"]*(goal/share if k in top else (1-goal)/(1-share)))
            for k, i in enumerate(pool)]
