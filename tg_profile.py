"""Compact Telegram profile. Card graphics run in a worker thread."""

import asyncio
from functools import lru_cache
from html import escape
from io import BytesIO
from time import monotonic

from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile
from PIL import Image, ImageDraw, ImageFont, ImageOps

import case_catalog as cc
import flipe_identity
from collectibles import album_state, profile_title
from cosmetic_style import style_state
from tg_core import compact, fmt, kb, transaction


def profile(db, u, fallback, toggle=False):
    with transaction(db) as c:
        if toggle:
            c.execute("UPDATE tg_history SET card=NOT card WHERE uid=%s", (u,))
        c.execute(
            """SELECT coalesce(nullif(custom_name,''),nullif(username,''),%s),coalesce(balance,0),
          coalesce(coins,0),s.theme,s.frame,s.title,f.name,f.serial,g.game_id,
          (now() AT TIME ZONE 'UTC')::date-h.joined+1,h.exact,h.card,coalesce(ref_count,0),is_creator,
          ARRAY(SELECT tier FROM fp_album_claims WHERE uid=u.user_id),
          EXISTS(SELECT 1 FROM fp_chat_players WHERE uid=u.user_id AND xp>=10000)
          FROM users u LEFT JOIN fp_profile_style s ON s.uid=u.user_id
          LEFT JOIN fp_profiles p ON p.uid=u.user_id
          LEFT JOIN fp_chat_items f ON f.id=p.favorite_id AND f.uid=u.user_id AND NOT f.sold
          LEFT JOIN fp_identity g ON g.uid=u.user_id LEFT JOIN tg_history h ON h.uid=u.user_id
          WHERE u.user_id=%s AND coalesce(banned,0)=0""",
            (fallback, u),
        )
        row = c.fetchone()
        if not row:
            return None
        (
            name,
            bal,
            coins,
            theme,
            frame,
            title,
            fav,
            serial,
            gid,
            days,
            exact,
            card,
            refs,
            creator,
            claimed,
            finished,
        ) = row
        if days is None:
            c.execute(
                """INSERT INTO tg_history(uid,joined,exact)
              SELECT %s,least((now() AT TIME ZONE 'UTC')::date,
              (SELECT min(day) FROM fp_chat_events WHERE uid=%s),
              (SELECT min(day) FROM fp_chat_calendar WHERE uid=%s),
              (SELECT timestamp::date FROM user_logs WHERE user_id=%s ORDER BY id LIMIT 1)),false
              ON CONFLICT(uid) DO UPDATE SET uid=excluded.uid
              RETURNING (now() AT TIME ZONE 'UTC')::date-joined+1,exact,card""",
                (u, u, u, u),
            )
            days, exact, card = c.fetchone()
        c.execute(
            """SELECT tier,slug,count(*),sum(price) FROM fp_chat_items
                     WHERE uid=%s AND NOT sold GROUP BY tier,slug""",
            (u,),
        )
        items = [dict(tier=t, slug=s, n=n, value=int(v)) for t, s, n, v in c.fetchall()]
        defs = cc.snapshot(c)[1]
        albums = album_state(
            cc.album_catalog(defs, [i["tier"] for i in items], claimed), items, claimed, cc.xp_for(defs)
        )
        style = style_state(
            (theme, frame, title) if theme else None, len(claimed), profile_title(albums), finished
        )
        return dict(
            name=name[:48],
            uid=u,
            gid=gid or flipe_identity.current(c, u),
            bal=bal,
            coins=coins,
            style=style,
            fav=f"{fav} #{serial}" if fav else "не выбран",
            days=days,
            exact=exact,
            card=card,
            refs=refs,
            creator=creator,
            count=sum(i["n"] for i in items),
            value=sum(i["value"] for i in items),
            unique=sum(i["owned"] for i in albums),
            total=sum(i["total"] for i in albums),
        )


def caption(p, private=True):
    if not p:
        return "Профиль недоступен. Откройте /start.", None
    s = p["style"]
    text = f"💎 <b>FLIPE • ПРОФИЛЬ</b>\n\n{s['frame_icon']} <b>{escape(p['name'])}</b>" + (
        " 🎬" if p["creator"] else ""
    )
    if s["display_title"]:
        text += "\n🏅 " + escape(s["display_title"])
    n = p["days"]
    unit = (
        "дней"
        if 11 <= n % 100 <= 14
        else "день"
        if n % 10 == 1
        else "дня"
        if n % 10 in (2, 3, 4)
        else "дней"
    )
    age = f"{n} {unit}" if p["exact"] else f"от {n} дн."
    text += (
        f"\n\n🆔 Flipe ID · <code>{p['gid']}</code>\nTelegram ID · <code>{p['uid']}</code>"
        f"\n\n💵 Баланс · <b>{fmt(p['bal'])} ¢</b>\n🪙 Коины · {fmt(p['coins'])}"
        f"\n\n🎁 <b>Коллекция NFT</b>\nПредметов · {p['count']}   Уникальных · {p['unique']}/{p['total']}"
        f"\nСтоимость · {fmt(p['value'])} ¢\n\n⭐ Любимый NFT · {escape(p['fav'])}\n📅 В игре · {age}"
    )
    return text, kb(
        [
            [("🎒 Инвентарь", "fp:inv"), ("🎨 Оформление", "fp:style")],
            [("📚 Коллекции", "fp:album"), ("🛒 Маркет", "fp:market:all:0")],
            [("📊 Статистика", "me:stats"), ("⚙️ Настройки", "me:settings")],
        ]
    ) if private else None


COLORS = dict(
    ice="#7fdcff",
    aurora="#59efcf",
    royal="#edbc61",
    ruby="#ff6487",
    night="#aa92ff",
    emerald="#4be294",
    gold="#ffc367",
    classic="#edf6ff",
    frost="#7dfbff",
)


def font(size):
    for path in (
        "DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "LiberationSans-Bold.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


@lru_cache(maxsize=32)
def artwork(name, gid, theme, frame, avatar):
    import random

    accent = COLORS[theme]
    ring = COLORS[frame]
    img = Image.new("RGB", (1024, 360), "#0b1128")
    d = ImageDraw.Draw(img, "RGBA")
    r = random.Random(gid)
    for i in range(360, 0, -4):
        d.ellipse((188 - i, 180 - i, 188 + i, 180 + i), fill=accent + "04")
    for _ in range(88):
        x, y = r.randrange(1024), r.randrange(360)
        d.ellipse((x, y, x + 2, y + 2), fill=accent + "66")
    for i in range(5):
        d.arc((662 + i * 20, -55 + i * 18, 1280 + i * 24, 560), 160, 340, accent + "30", 2)
    d.rounded_rectangle((12, 12, 1011, 347), 32, outline=accent + "50", width=2)
    d.ellipse((59, 53, 313, 307), outline=ring, width=5)
    d.ellipse((70, 64, 302, 296), fill="#111c39")
    if avatar:
        with Image.open(BytesIO(avatar)) as im:
            mask = Image.new("L", (232, 232))
            ImageDraw.Draw(mask).ellipse((0, 0, 231, 231), fill=255)
            img.paste(ImageOps.fit(im.convert("RGB"), mask.size), (70, 64), mask)
    else:
        d.text((186, 175), name[:1].upper(), fill=ring, font=font(100), anchor="mm")
    d.text((365, 72), "F L I P E    /    COLLECTOR", fill=accent, font=font(24))
    f = font(54)
    while d.textlength(name, font=f) > 572:
        name = name[:-1]
    d.text((362, 128), name, fill="white", font=f)
    d.text((365, 225), f"ID   {gid}", fill=ring, font=font(32))
    buf = BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


avatars = {}


async def send(m, p):
    text, markup = caption(p)
    if p and p["card"]:
        u = p["uid"]

        async def avatar():
            photos = await m.bot.get_user_profile_photos(u, limit=1)
            if photos.photos:
                return (
                    await m.bot.download(photos.photos[0][1 if len(photos.photos[0]) > 1 else 0])
                ).read()

        if avatars.get(u, (0, None))[0] < monotonic():
            try:
                data = await asyncio.wait_for(avatar(), 1.4)
            except (TelegramAPIError, TimeoutError, OSError):
                data = None
            if len(avatars) >= 128:
                avatars.pop(next(iter(avatars)))
            avatars[u] = (monotonic() + 600, data)
        try:
            pic = await asyncio.to_thread(
                artwork, p["name"], p["gid"], p["style"]["theme"], p["style"]["frame"], avatars[u][1]
            )
            return await m.answer_photo(
                BufferedInputFile(pic, filename="flipe.jpg"),
                caption=text,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except (TelegramAPIError, OSError, ValueError):
            pass
    return await m.answer(text, reply_markup=markup, parse_mode="HTML")
