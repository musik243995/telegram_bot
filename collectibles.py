"""Shared, game-only collectible marketplace and album helpers."""
import re
import hashlib
from nft_art import LEGACY_DAILY_REPLACEMENTS

from economy_limits import MAX_PAYOUT, MIN_NFT_PRICE

MAX_BALANCE = 10**30 - 1
MAX_PRICE = 1_000_000_000_000_000
FEE_PERCENT = 5
PAGE_SIZE = 12
ALBUM_XP = dict(zip(("common", "rare", "epic", "legendary", "secret", "winter", "dailyfree"),
                    (300, 400, 500, 600, 800, 700, 900)))


def parse_amount(value, maximum=MAX_BALANCE):
    """Accept integer amounts and familiar game shorthand, without floats."""
    raw = str(value).strip().lower().replace(" ", "").replace(",", ".")
    m = re.fullmatch(r"([0-9]{1,30}(?:\.[0-9]{1,6})?)(к{1,7}|секст|скст|секстиллион|секстилион|квд|квин|квн|квинт|квинтиллион|квинтилион|квадриллион|tr|т|t|b|m|k|м)?", raw)
    if not m:
        return None
    scales = {"к": 1000, "k": 1000, "кк": 10**6, "m": 10**6, "м": 10**6,
              "ккк": 10**9, "b": 10**9, "кккк": 10**12, "tr": 10**12, "т": 10**12,"t":10**12,
              "ккккк":10**15, "квд":10**15, "квадриллион":10**15,
              "кккккк":10**18, "квин":10**18, "квн":10**18, "квинт":10**18,
              "квинтиллион":10**18, "квинтилион":10**18,
              "ккккккк":10**21, "секст":10**21, "скст":10**21,
              "секстиллион":10**21, "секстилион":10**21}
    whole,_,frac=m[1].partition(".")
    n,remainder=divmod(int(whole+frac)*scales.get(m[2],1),10**len(frac))
    return n if not remainder and 1<=n<=maximum else None


def parse_price(value):
    return parse_amount(value, MAX_PRICE)


def seller_proceeds(price):
    # Round the fee down to whole game currency units.
    return price - price * FEE_PERCENT // 100


# The old items remain collectible and count toward their original album slots.
LEGACY_ALBUM_CREDITS = {
    ("secret", "diamondcrown"): "durovsglasses",
    ("winter", "plushpepe"): "hangingstar",
    **{("dailyfree",old):new for old,new in LEGACY_DAILY_REPLACEMENTS.items()},
}


def album_owned_slugs(tier, slugs):
    slugs = set(slugs)
    return slugs | {new for (t, old), new in LEGACY_ALBUM_CREDITS.items()
                    if t == tier and old in slugs}


def album_state(catalog, items, claimed, xp_by_tier=None):
    xp_by_tier=ALBUM_XP if xp_by_tier is None else xp_by_tier
    owned = {(i["tier"], i["slug"]) for i in items}
    result = []
    for tier, group in catalog.items():
        actual = {slug for t, slug in owned if t == tier}
        credited = album_owned_slugs(tier, actual)
        stamps = [{"slug": i["slug"], "name": i["name"],
                   "owned": i["slug"] in credited,
                   "legacy_credit": i["slug"] in credited and i["slug"] not in actual}
                  for i in group]
        result.append({"tier": tier, "owned": sum(i["owned"] for i in stamps),
                       "total": len(group), "claimed": tier in claimed, "xp": xp_by_tier[tier],
                       "items": stamps})
    return result


def profile_title(album):
    complete = sum(x["claimed"] for x in album)
    return ("Легенда коллекций" if complete >= 6 else
            "Мастер коллекций" if complete >= 3 else
            "Коллекционер" if complete >= 1 else "Начинающий коллекционер")


def format_money(n):
    return f"{n:,}".replace(",", " ")




def bulk_sale_quote(uid, rows):
    """Quote exactly the unlisted inventory (id, fixed sale price, listing price).
    The digest binds the confirmation to the player, item IDs and prices, not just
    a total. Never accept a client-provided amount or list of items.
    """
    rows = list(rows)
    items = sorted((i, price) for i, price, listing in rows if listing is None)
    digest = hashlib.blake2s(digest_size=16)
    digest.update(f"bulk-sale:{uid}:".encode())
    for i, price in items:
        digest.update(f"{i}:{price};".encode())
    return {"count": len(items), "total": str(sum(price for _, price in items)),
            "listed": len(rows)-len(items), "token": digest.hexdigest()}


def sell_bulk(c, uid, token):
    """Lock and settle exactly the confirmed NFT set in the caller's transaction."""
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
        return "Подтверждение устарело. Откройте инвентарь и попробуйте снова.", 0
    c.execute("""SELECT id,price,market_price FROM fp_chat_items
                 WHERE uid=%s AND NOT sold AND NOT locked AND market_price IS NULL ORDER BY id FOR UPDATE""",(uid,))
    rows = c.fetchall()
    if not rows:
        return "Нет NFT, доступных для продажи. Лоты на маркете не затронуты.", 0
    quote = bulk_sale_quote(uid, rows)
    if quote["token"] != token:
        return "Состав инвентаря изменился. Проверьте новую сумму и подтвердите продажу снова.", 0
    total = int(quote["total"])
    ids = [i for i, _, _ in rows]
    if total > MAX_PAYOUT:
        return "Лимит продажи боту — 1 млрд ¢ за раз. Продайте NFT по отдельности или защитите часть коллекции.", 0
    if any(price <= 0 for _, price, _ in rows) or total > MAX_BALANCE:
        return "Продажа недоступна: сумма превышает лимит или цена некорректна.", 0
    c.execute("SELECT COALESCE(balance,0),COALESCE(banned,0) FROM users WHERE user_id=%s FOR UPDATE",(uid,))
    account = c.fetchone()
    if not account or account[1]:
        return "Продажа недоступна.", 0
    if account[0] > MAX_BALANCE-total:
        return "Продажа отменена: баланс превысит допустимый лимит.", 0
    c.execute("""UPDATE fp_chat_items SET sold=TRUE
                 WHERE uid=%s AND NOT sold AND NOT locked AND market_price IS NULL AND id=ANY(%s)
                 RETURNING price""",(uid,ids))
    sold = c.fetchall()
    if len(sold)!=len(ids) or sum(row[0] for row in sold)!=total:
        raise RuntimeError("NFT bulk sale changed during settlement")
    c.execute("UPDATE users SET balance=COALESCE(balance,0)+%s WHERE user_id=%s",(total,uid))
    if c.rowcount!=1:
        raise RuntimeError("User not registered")
    c.execute("DELETE FROM fp_profiles WHERE uid=%s AND favorite_id=ANY(%s)",(uid,ids))
    return f"✅ Продано NFT: {len(ids)}. На баланс зачислено {format_money(total)} ¢.", len(ids)


def collectible_mutate(c,u,op,a,catalog,xp_by_tier=None):
    xp_by_tier=ALBUM_XP if xp_by_tier is None else xp_by_tier
    if op=="album_claim":
        t=a[2]
        if t not in catalog: return "Коллекция не найдена."
        c.execute("SELECT 1 FROM fp_album_claims WHERE uid=%s AND tier=%s",(u,t))
        if c.fetchone(): return "Награда уже получена."
        c.execute("SELECT slug FROM fp_chat_items WHERE uid=%s AND tier=%s AND NOT sold ORDER BY id FOR UPDATE",(u,t))
        owned=album_owned_slugs(t,{row[0] for row in c.fetchall()})
        if not {i["slug"] for i in catalog[t]}.issubset(owned):
            return "Соберите все уникальные NFT этой коллекции."
        c.execute("INSERT INTO fp_album_claims(uid,tier) VALUES(%s,%s) ON CONFLICT DO NOTHING RETURNING uid",(u,t))
        if not c.fetchone(): return "Награда уже получена."
        c.execute("UPDATE fp_chat_players SET xp=xp+%s WHERE uid=%s",(xp_by_tier[t],u))
        return f"🏆 Коллекция собрана! +{xp_by_tier[t]} XP. Предметы остались у вас."
    i=int(a[2])
    if op=="favorite":
        if i:
            c.execute("SELECT id FROM fp_chat_items WHERE id=%s AND uid=%s AND NOT sold FOR UPDATE",(i,u))
            if not c.fetchone(): return "Этот NFT вам не принадлежит."
            c.execute("INSERT INTO fp_profiles(uid,favorite_id) VALUES(%s,%s) ON CONFLICT(uid) DO UPDATE SET favorite_id=EXCLUDED.favorite_id",(u,i))
        else:
            c.execute("DELETE FROM fp_profiles WHERE uid=%s",(u,))
        return "⭐ Любимый NFT обновлён." if i else "Любимый NFT убран."
    if op=="list":
        price=parse_price(a[3])
        if price is None or price<MIN_NFT_PRICE: return "Введите цену от 1 млн до 1 000 000 000 000 000 ¢."
        c.execute("UPDATE fp_chat_items SET market_price=%s,listed_at=NOW() WHERE id=%s AND uid=%s AND NOT sold AND NOT locked AND market_price IS NULL RETURNING id",(price,i,u))
        return f"✅ NFT выставлен за {format_money(price)} ¢. После продажи вы получите {format_money(seller_proceeds(price))} ¢." if c.fetchone() else "NFT недоступен или уже выставлен."
    if op=="unlist":
        c.execute("UPDATE fp_chat_items SET market_price=NULL,listed_at=NULL WHERE id=%s AND uid=%s AND NOT sold AND market_price IS NOT NULL RETURNING id",(i,u))
        return "✅ NFT снят с рынка." if c.fetchone() else "Лот уже недоступен."
    if op=="buy":
        expected=parse_price(a[3])
        if expected is None: return "Некорректная цена."
        c.execute("SELECT uid,market_price,name,serial FROM fp_chat_items WHERE id=%s AND NOT sold AND market_price IS NOT NULL FOR UPDATE",(i,))
        row=c.fetchone()
        if not row: return "Лот уже продан или снят."
        seller,price,name,serial=row
        if seller==u: return "Нельзя купить собственный NFT."
        if expected!=price: return "Цена изменилась. Обновите рынок."
        # Both balances are locked in consistent user-id order. All transfers,
        # ownership changes and sale history commit or roll back together.
        c.execute("SELECT user_id,COALESCE(balance,0),COALESCE(banned,0) FROM users WHERE user_id IN (%s,%s) ORDER BY user_id FOR UPDATE",(u,seller))
        users={row[0]:(row[1],row[2]) for row in c.fetchall()}
        if u not in users or seller not in users or users[u][1] or users[seller][1]:
            return "Покупка недоступна."
        if users[u][0]<price: return "Недостаточно средств."
        proceeds=seller_proceeds(price)
        if users[seller][0]>MAX_BALANCE-proceeds: return "Баланс продавца достиг лимита."
        c.execute("UPDATE users SET balance=balance-%s WHERE user_id=%s",(price,u))
        c.execute("UPDATE users SET balance=COALESCE(balance,0)+%s WHERE user_id=%s",(proceeds,seller))
        c.execute("UPDATE fp_chat_items SET uid=%s,market_price=NULL,listed_at=NULL WHERE id=%s",(u,i))
        c.execute("INSERT INTO fp_market_sales(item_id,seller_id,buyer_id,price,fee) VALUES(%s,%s,%s,%s,%s)",(i,seller,u,price,price-proceeds))
        c.execute("DELETE FROM fp_profiles WHERE uid=%s AND favorite_id=%s",(seller,i))
        return f"✅ Куплен {name} #{serial} за {format_money(price)} ¢. NFT в вашем инвентаре."
    return "Неизвестная операция."

