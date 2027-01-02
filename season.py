"""Shared winter rewards. Call inside the locked player transaction."""

import json
import secrets
from pathlib import Path
import daily_case as dc
from economy_limits import MAX_PAYOUT, MIN_NFT_PRICE

CASES = json.loads(
    Path(__file__).with_name("season_cases.json").read_text(encoding="utf8")
)
NAMES = {"cats": "Кошара", "peaches": "Персик", "dogs": "Собачий", "phantom": "Фантом"}
COSTS = {"cats": 1_600_000, "peaches": 2_000_000, "dogs": 5_000_000, "phantom": 30_000_000}
SERIES = {
    "blackedition": ("Black Edition",10_000_000),
    "rainbow": ("Rainbow",15_000_000),
    "pepe": ("Pepe",25_000_000),
    "diamond": ("Diamond",50_000_000),
    "luxury": ("Luxury",20_000_000),
    "devil": ("Devil",7_500_000),
    "iceking": ("Ice King",3_000_000),
}
EARLY = ("cats","peaches","iceking","dogs","devil","rainbow")
NAMES.update({k:v[0] for k,v in SERIES.items()})
COSTS.update({k:v[1] for k,v in SERIES.items()})
SECRET_MODELS = {i["slug"] for group in CASES.values() for i in group if i.get("fixed_chance")}
def model_background(slug, original):
    if slug.startswith("seriesrainbow"):return "Радужный"
    if slug.startswith("seriesblackedition"):return "Чёрный"
    return original

# Balance purchases only. Tickets, upgrades and gifts retain the original catalog.
PAID_WEIGHTS = (45, 26, 15, 7, 3.4, 1.9, 1, 0.45, 0.20, 0.05)


def paid_pool(tier, items):
    # Rank by price, but keep the display order aligned with the ticket odds.
    ranked = sorted(items, key=lambda i: i["price"])
    weights = {i["slug"]: w for i,w in zip(ranked, PAID_WEIGHTS, strict=True)}
    # The dog case retains its existing 9% discount for balance draws.
    return [dict(i, price=i["price"]*91//100 if tier=="dogs" else i["price"],
                 weight=weights[i["slug"]]) for i in items]


PAID_CASES = {t: (items if t=="phantom" or t in SERIES else paid_pool(t,items)) for t,items in CASES.items()}
PASSES = {60: ("cats", 5), 70: ("peaches", 3), 80: ("dogs", 3)}
PRIZE_UNIT = 1_000_000
PRIZES = {
    "ring": ("Bonded Ring", 3),
    "cap": ("Durov’s Cap · Negative", 20),
    "cup": ("Algorithm Cup · Bronze", 5),
    "watch": ("Swiss Watch · The Original", 50),
    "skull": ("Electric Skull · Phantom", 100),
    "pepe": ("Plush Pepe · Spectrum", 333),
}
ODDS = "⌚ The Original 50 млн · 60%\n💀 Phantom 100 млн · 30%\n🐸 Spectrum 333 млн · 10%\n🌈 Один приз, без бонуса удачи"


def final(ticket):
    if not 0 <= ticket < 100:
        raise ValueError()
    return "watch" if ticket < 60 else "skull" if ticket < 90 else "pepe"


def cash(l, b):
    return (1 + (l - 1) // 20) * (2 if b else 1) * 1_000_000


def special(l, b):
    if l in PASSES:
        t, n = PASSES[l]
        return f"{NAMES[t]} ×{n * (1 + b)}"
    if l == 90:
        return "🧢 Negative · 20 млн" if b else "💍 Bonded Ring · 3 млн"
    if l == 100:
        return "🌈 Автокейс" if b else "🏆 Bronze · 5 млн"


def gift_catalog(cases):
    """Owner inventory, including models retired by case edits."""
    groups = {tier: dict(case, items=case["items"] + case.get("retired", []))
              for tier, case in cases.items()}
    for tier, items in CASES.items():
        groups[tier] = dict(label=NAMES[tier] + " кейс", items=[
            dict(i, name=i["collection"] + " · " + i["name"]) for i in items])
    groups["pass"] = dict(label="❄️ Флипи-пасс · 90 и 100", items=[
        dict(slug="winter"+k, name=name, price=value*PRIZE_UNIT)
        for k, (name, value) in PRIZES.items()])
    return groups


def gift_template(group, item):
    tier = "secret" if group == "pass" or item["slug"] in SECRET_MODELS else "legendary" if group in CASES else group
    return dict(name=item["name"], slug=item["slug"], price=int(item["price"]), tier=tier,
                rainbow=group == "pass" and item["slug"] not in ("wintercup", "winterring"))


def next_serial(c, slug):
    # Serialize every issuer per model. Include sold copies if a counter is missing or stale.
    c.execute("""INSERT INTO fp_chat_serial(slug,n)
                 VALUES(%s,(SELECT COALESCE(MAX(serial),0)+1 FROM fp_chat_items WHERE slug=%s))
                 ON CONFLICT(slug) DO UPDATE SET n=CASE WHEN fp_chat_serial.n>=excluded.n
                 THEN fp_chat_serial.n+1 ELSE excluded.n END RETURNING n""", (slug, slug))
    serial = c.fetchone()[0]
    if slug == "winterring":
        # The serial counter above keeps simultaneous rolls for this model ordered.
        for _ in range(16):
            candidate = secrets.randbelow(9999999) + 1
            c.execute(
                "SELECT 1 FROM fp_chat_items WHERE slug=%s AND serial=%s",
                (slug, candidate),
            )
            if not c.fetchone():
                serial = candidate
                break
        c.execute("UPDATE fp_chat_serial SET n=%s WHERE slug=%s AND n<%s", (serial,slug,serial))
    return serial


def mint(c, u, slug, name, price, tier, bg):
    if not MIN_NFT_PRICE <= price <= MAX_PAYOUT:
        raise ValueError("Цена награды должна быть от 1 млн до 1 млрд ¢")
    bg=model_background(slug,bg)
    if slug in SECRET_MODELS:
        tier = "secret"
    serial = next_serial(c, slug)
    c.execute(
        "INSERT INTO fp_chat_items(uid,slug,name,serial,price,tier,background) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (u, slug, name, serial, price, tier, bg),
    )
    return dict(
        id=c.fetchone()[0],
        slug=slug,
        name=name,
        price=price,
        tier=tier,
        serial=serial,
        background=bg,
    )


def desc(i):
    return (
        f"🎁 {i['name']} #{i['serial']} · {i['background']} · {i['price']:,} ¢".replace(
            ",", " "
        )
    )


def claim(c, u, xp, p, a, key, tiers, key_count, reward):
    limit = min(100, xp // 100)
    low = 1
    paid = None
    if a[1] == "claim":
        low = int(a[2])
        paid = a[3] == "1"
        if low < 1 or low > limit or paid and not p:
            return "🔒 Награда закрыта", []
        limit = low
    c.execute(
        """INSERT INTO fp_chat_claims(uid,level,premium)
        SELECT %s,l,b FROM generate_series(%s::int,%s::int) l CROSS JOIN (VALUES(false),(true)) v(b)
        WHERE (NOT b OR %s) AND (%s::boolean IS NULL OR b=%s)
        ORDER BY l,b ON CONFLICT DO NOTHING RETURNING level,premium""",
        (u, low, limit, p, paid, paid),
    )
    grants = sorted(c.fetchall())
    if not grants:
        return "Нет доступных наград", []
    total = keys = 0
    notes = []
    items = []
    for l, b in grants:
        if l % 10:
            total += cash(l, b)
        elif l <= 50:
            n = key_count(l, b)
            key(c, u, EARLY[l // 10 - 1], n)
            keys += n
        elif l in PASSES:
            t, n = PASSES[l]
            key(c, u, t, n * (1 + b))
            keys += n * (1 + b)
            notes.append(special(l, b))
        else:
            k = (
                ("cap" if b else "ring")
                if l == 90
                else (final(secrets.randbelow(100)) if b else "cup")
            )
            name, v = PRIZES[k]
            bg = dc.choose_background() if k in ("ring", "cup") else "Радужный"
            items.append(mint(c, u, "winter" + k, name, v * PRIZE_UNIT, "secret", bg))
    if total > MAX_PAYOUT:
        raise ValueError("Лимит выдачи 1 млрд ¢. Заберите награды по уровням.")
    if total:
        c.execute(
            "UPDATE users SET balance=coalesce(balance,0)+%s WHERE user_id=%s",
            (total, u),
        )
        if c.rowcount != 1:
            raise ValueError()
    title = (
        reward(low, paid)
        if paid is not None
        else f"{len(grants)} наград · {total // 1_000_000} млн ¢ · {keys} открытий"
    )
    return "\n".join(
        ["✅ " + title] + (notes if paid is None else []) + [desc(i) for i in items]
    ), items


def redeem(c, u, t, n, event):
    if t not in CASES or not 1 <= n <= 2147483647:
        raise ValueError()
    c.execute(
        "UPDATE fp_chat_keys SET n=n-1 WHERE uid=%s AND tier=%s AND n=%s RETURNING n",
        (u, t, n),
    )
    if not c.fetchone():
        return "Открытие уже использовано. Обновите список.", []
    ticket = secrets.randbelow(10000)
    for item in CASES[t]:
        ticket -= round(item["weight"] * 100)
        if ticket < 0:
            break
    i = mint(
        c,
        u,
        item["slug"],
        item["collection"] + " · " + item["name"],
        item["price"],
        "legendary",
        dc.choose_background(),
    )
    event(c, u, "open", (i["id"], i["slug"], t, i["serial"]))
    event(c, u, "rare_drop")
    return desc(i), [i]
