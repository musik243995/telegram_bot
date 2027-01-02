"""Server decisions for the winter workshop. All writes share the player's transaction."""
import json
import re
import secrets
import time
from random import SystemRandom

import case_catalog as cc
import daily_case as dc
import season
import limited_nft
import tg_core as tg

SCHEMA = """
ALTER TABLE fp_chat_items ADD COLUMN IF NOT EXISTS locked boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS fp_upgrades(
 id bigserial PRIMARY KEY, uid bigint NOT NULL, stake bigint NOT NULL, cost bigint NOT NULL,
 slug text NOT NULL, name text NOT NULL, chance int NOT NULL, roll int NOT NULL,
 prize bigint, made timestamptz DEFAULT now());
CREATE INDEX IF NOT EXISTS fp_upgrades_user ON fp_upgrades(uid,id DESC);
CREATE TABLE IF NOT EXISTS fp_codes(code text PRIMARY KEY, gift jsonb NOT NULL,
 remaining int NOT NULL CHECK(remaining>=0), actor bigint NOT NULL, created timestamptz DEFAULT now());
CREATE TABLE IF NOT EXISTS fp_code_uses(code text, uid bigint, PRIMARY KEY(code,uid));
CREATE TABLE IF NOT EXISTS fp_case_log(id bigserial PRIMARY KEY, actor bigint, made timestamptz DEFAULT now(), changes jsonb);
CREATE TABLE IF NOT EXISTS fp_next(id int PRIMARY KEY, label text, starts bigint, days int, actor bigint);
CREATE TABLE IF NOT EXISTS fp_past(started bigint PRIMARY KEY, label text, data jsonb);
CREATE TABLE IF NOT EXISTS fp_supply(day date PRIMARY KEY, amount numeric, people int, prices jsonb, duplicates int);
ALTER TABLE fp_upgrades ENABLE ROW LEVEL SECURITY;
ALTER TABLE fp_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE fp_code_uses ENABLE ROW LEVEL SECURITY;
ALTER TABLE fp_case_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE fp_next ENABLE ROW LEVEL SECURITY;
ALTER TABLE fp_past ENABLE ROW LEVEL SECURITY;
ALTER TABLE fp_supply ENABLE ROW LEVEL SECURITY;
"""
TODAY = "(now() AT TIME ZONE 'UTC')::date"
BONUS = {"ice3": (3, 50_000), "ice8": (8, 100_000)}
RNG = SystemRandom()


def check(ok, text="Проверьте параметры операции"):
    if not ok:
        raise ValueError(text)


def integer(n, low=1, high=2**53-1):
    check(type(n) is int and low <= n <= high)
    return n


def begin(c, u, d):
    nonce = d.get("nonce")
    check(isinstance(nonce,str) and re.fullmatch("[a-f0-9]{32}",nonce))
    c.execute("SELECT 1 FROM tg_once WHERE uid=%s AND (left(ref,8)='webcase:' OR left(ref,6)='wheel:') AND at>clock_timestamp()-interval '900 milliseconds'", (u,))
    check(not c.fetchone() and tg.once(c,u,"wheel:"+nonce), "Повторное нажатие. Обновите инвентарь.")


def available(c):
    return {**cc.active_catalog(cc.snapshot(c)[1]), **season.CASES}


def target(pool, slug):
    for tier, group in pool.items():
        for item in group:
            if item["slug"] == slug:
                return dict(slug=slug, name=item["name"], price=int(item["price"]),
                            tier="legendary" if tier in season.CASES else tier)
    raise ValueError("Предмет больше не доступен")


def mint(c,u,gift):
    return season.mint(c,u,gift["slug"],gift["name"],gift["price"],gift["tier"],"Чёрный" if gift.get("limited") else "Радужный" if gift.get("rainbow") else dc.choose_background())


def batch(c,u,d,event):
    t, n = d["tier"], integer(d["count"],1,10)
    check(n in (1,3,5,10) and isinstance(t,str))
    begin(c,u,d)
    pool=available(c).get(t)
    check(pool,"Кейс недоступен")
    cost=season.COSTS.get(t,0)
    free=0
    if t==dc.TIER:
        for _ in range(n):
            check(dc.consume(c,u) is not None,"Не хватает бесплатных открытий")
    elif cost:
        c.execute("SELECT n FROM fp_chat_keys WHERE uid=%s AND tier=%s FOR UPDATE",(u,t))
        free=min((c.fetchone() or (0,))[0],n)
        check(integer(d["tickets"],0,10)==free and integer(d["cost"],0)==(n-free)*cost,
              "Изменилась цена или число билетов. Обновите список кейсов. Списания не было.")
        if free:
            c.execute("UPDATE fp_chat_keys SET n=n-%s WHERE uid=%s AND tier=%s AND n>=%s RETURNING n",(free,u,t,free))
            check(c.fetchone())
        if n>free:
            c.execute("UPDATE users SET balance=balance-%s WHERE user_id=%s AND balance>=%s AND coalesce(banned,0)=0 RETURNING balance",((n-free)*cost,u,(n-free)*cost))
            check(c.fetchone(),"Недостаточно средств")
    else:
        raise ValueError("Кейс закрыт")
    boosted=cc.boosted(season.PAID_CASES.get(t,pool),cc.luck_state(c)["x"])
    draws=[]
    for ix in range(n):
        choices=pool if ix<free else boosted
        draws.append(RNG.choices(choices,weights=[x["weight"] for x in choices])[0])
    # Acquire all model counters in the same order across simultaneous batches.
    # WHERE FALSE locks existing rows without rewriting them. next_serial reconciles
    # new counters with inventory history in the original draw order.
    slugs=sorted({src["slug"] for src in draws})
    if len(slugs)>1:
        c.execute("""INSERT INTO fp_chat_serial(slug,n)
                     SELECT model,0 FROM unnest(%s::text[]) AS models(model) ORDER BY model
                     ON CONFLICT(slug) DO UPDATE SET n=fp_chat_serial.n WHERE FALSE""",(slugs,))
    prizes=[]
    for src in draws:
        item=season.mint(c,u,src["slug"],(src["collection"]+" · " if cost else "")+src["name"],
                         src["price"],"legendary" if cost else t,dc.choose_background())
        if not cost:
            item["price"]=dc.mint_price(src,t,item["serial"],item["background"])
            c.execute("UPDATE fp_chat_items SET price=%s WHERE id=%s",(item["price"],item["id"]))
        event(c,u,"open",(item["id"],item["slug"],t,item["serial"]))
        if t!="common":
            event(c,u,"rare_drop")
        prizes.append(item)
    return f"Получено NFT · {n}",prizes


def upgrade(c,u,d):
    ids=d["ids"]
    check(isinstance(ids,list) and 1<=len(ids)<=10 and all(integer(i) for i in ids) and len(set(ids))==len(ids))
    begin(c,u,d)
    gift=target(available(c),d["slug"])
    c.execute("""SELECT id, price FROM fp_chat_items WHERE uid=%s AND id=ANY(%s)
             AND NOT sold AND NOT locked AND market_price IS NULL ORDER BY id FOR UPDATE""",(u,ids))
    rows=c.fetchall()
    check(len(rows)==len(ids),"Состав изменился. Проверьте защиту NFT и лоты на рынке.")
    stake=sum(p for _,p in rows)
    cost=gift["price"]
    check(0<stake<cost and integer(d["cost"])==cost and integer(d["stake"])==stake,
          "Нужна более дорогая цель. Обновите цены.")
    chance=stake*9000//cost
    check(chance>=1,"Шанс менее 0,01 %. Добавьте NFT.")
    roll=secrets.randbelow(10000)
    c.execute("""UPDATE fp_chat_items SET sold=true WHERE uid=%s AND id=ANY(%s)
             AND NOT sold AND NOT locked AND market_price IS NULL RETURNING id""",(u,ids))
    check(len(c.fetchall())==len(ids))
    c.execute("DELETE FROM fp_profiles WHERE uid=%s AND favorite_id=ANY(%s)",(u,ids))
    prize=mint(c,u,gift) if roll<chance else None
    c.execute("""INSERT INTO fp_upgrades(uid,stake,cost,slug,name,chance,roll,prize)
                 VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",(u,stake,cost,gift["slug"],gift["name"],chance,roll,prize["id"] if prize else None))
    return "Успех!" if prize else "Неудача. Ставка потрачена.",dict(chance=chance,roll=roll,prize=prize)


def bonus(c,u,xp,k):
    check(xp>=10000 and k in BONUS,"Доступно с уровня 100")
    n,amount=BONUS[k]
    c.execute(f"SELECT n FROM fp_chat_events WHERE uid=%s AND day={TODAY} AND kind='after_open'",(u,))
    check((c.fetchone() or (0,))[0]>=n,"Сначала выполните задание")
    c.execute(f"INSERT INTO fp_chat_quests VALUES(%s,{TODAY},%s) ON CONFLICT DO NOTHING RETURNING uid",(u,k))
    check(c.fetchone(),"Награда уже получена")
    c.execute("UPDATE users SET balance=balance+%s WHERE user_id=%s RETURNING balance",(amount,u))
    check(c.fetchone())
    return f"❄️ +{tg.fmt(amount)} ¢"


def act(c,u,xp,d,event):
    op=d["op"]
    if op=="batch":
        return batch(c,u,d,event)
    if op=="upgrade":
        return upgrade(c,u,d)
    if op=="bonus":
        return bonus(c,u,xp,d["kind"]),None
    if op=="protect":
        value=d["locked"]
        check(type(value) is bool)
        c.execute("""UPDATE fp_chat_items SET locked=%s WHERE uid=%s AND id=%s AND NOT sold
                     AND market_price IS NULL AND locked<>%s RETURNING id""",(value,u,integer(d["id"]),value))
        check(c.fetchone(),"Предмет недоступен или уже изменён")
        return "Защита включена" if value else "Защита снята",None
    check(op=="redeem_code")
    code=promo_code(d)
    c.execute("UPDATE fp_codes SET remaining=remaining-1 WHERE code=%s AND remaining>0 RETURNING gift",(code,))
    row=c.fetchone()
    check(row,"Код не найден или закончился")
    c.execute("INSERT INTO fp_code_uses VALUES(%s,%s) ON CONFLICT DO NOTHING RETURNING uid",(code,u))
    check(c.fetchone(),"Вы уже использовали этот код")
    return "Подарок получен",[mint(c,u,row[0])]


def promo_code(d):
    code=d.get("code")
    if isinstance(code,str):code=code.strip()
    check(isinstance(code,str) and re.fullmatch("[A-Za-z0-9_-]{4,32}",code),"Код должен содержать 4–32 символа A–Z, 0–9, _ или -")
    return code.upper()


def state(c,u,xp,counts,done):
    c.execute("SELECT label FROM fp_past ORDER BY started DESC LIMIT 1")
    label=(c.fetchone() or ("Зима",))[0]
    c.execute("SELECT name,stake,cost,chance,prize IS NOT NULL FROM fp_upgrades WHERE uid=%s ORDER BY id DESC LIMIT 10",(u,))
    history=[dict(name=a,stake=b,cost=d,chance=e,won=f) for a,b,d,e,f in c.fetchall()]
    return dict(label=label,history=history,bonus=[dict(id=k,n=n,amount=v,done=k in done,progress=counts.get("after_open",0))
        for k,(n,v) in BONUS.items()] if xp>=10000 else [])


def log_case(c,actor,old,new):
    before={i["slug"]:i for item in old.values() for i in item["items"]}
    changes=[]
    for t,case in new.items():
        for i in case["items"]:
            prev=before.pop(i["slug"],{})
            if any(prev.get(k)!=i[k] for k in ("price","weight")):
                changes.append([i["name"],prev.get("price"),i["price"],prev.get("weight"),i["weight"]])
    changes.extend([i["name"],i["price"],None,i["weight"],None] for i in before.values())
    if changes:
        c.execute("INSERT INTO fp_case_log(actor,changes) VALUES(%s,%s::jsonb)",(actor,json.dumps(changes)))


def promo_gifts(c,owner):
    if owner:
        groups=season.gift_catalog(cc.snapshot(c)[1])
        return [season.gift_template(t,i) for t,g in groups.items() for i in g["items"]]
    return [season.gift_template(t,i) for t,items in available(c).items() for i in items]


def lab(c,u,d,owner):
    task=d.get("task","read")
    if task in ("code","limited"):
        check(task!="limited" or owner,"Только для владельца")
        code=promo_code(d)
        check(not tg.retired_promo(c,code),"Промокод отключён при сбросе. Выберите другое название.")
        models=limited_nft.catalog() if task=="limited" else promo_gifts(c,owner)
        gifts=[g for g in models if g["slug"]==d["slug"]]
        check(len(gifts)==1,"Модель недоступна. Обновите каталог.")
        gift=gifts[0]
        c.execute("INSERT INTO fp_codes VALUES(%s,%s::jsonb,%s,%s,now()) ON CONFLICT DO NOTHING RETURNING code",
                  (code,json.dumps(gift),integer(d["limit"],1,1000),u))
        check(c.fetchone(),"Код уже существует")
    elif task=="schedule":
        check(owner,"Только для владельца")
        starts=integer(d["starts"])
        label=d["label"]
        check(isinstance(label,str) and 1<=len(label.strip())<=32 and time.time()+60<=starts<time.time()+366*86400,"Проверьте название и дату")
        c.execute("INSERT INTO fp_next VALUES(1,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id",
                  (label.strip(),starts,integer(d["days"],1,120),u))
        check(c.fetchone(),"Уже есть запланированный сезон")
    elif task=="cancel":
        check(owner,"Только для владельца")
        c.execute("DELETE FROM fp_next WHERE id=1 AND starts=%s RETURNING id",(integer(d["starts"]),))
        check(c.fetchone(),"Расписание уже изменено")
    else:
        check(task=="read")
    if task!="read":
        detail=code if task=="code" else f"{gift['slug']} x{d['limit']}" if task=="limited" else str(d["starts"])
        c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,%s,%s)",(u,"lab:"+task,detail))
    # Issuance and audit commit together, independently of analytics and catalog refresh.
    if task in ("code","limited") and d.get("receipt") is True:
        return {"created":[code,gift["name"],d["limit"]]}
    c.execute("SELECT label,starts,days FROM fp_next WHERE id=1")
    pending=c.fetchone()
    c.execute("SELECT to_char(made AT TIME ZONE 'UTC','DD.MM HH24:MI'),changes FROM fp_case_log ORDER BY id DESC LIMIT 25")
    logs=c.fetchall()
    c.execute("""SELECT code,gift->>'name',remaining FROM fp_codes
                 WHERE %s OR NOT (gift ? 'limited') ORDER BY created DESC LIMIT 20""",(owner,))
    codes=c.fetchall()
    c.execute("SELECT day::text,amount::text,people FROM fp_supply ORDER BY day DESC LIMIT 30")
    supply=c.fetchall()
    c.execute("SELECT count(*) FROM (SELECT slug,serial FROM fp_chat_items WHERE NOT sold GROUP BY slug,serial HAVING count(*)>1) x")
    duplicates=c.fetchone()[0]
    c.execute("SELECT prices FROM fp_supply ORDER BY day DESC LIMIT 30")
    series=[x[0] for x in c.fetchall()]
    inflation=None
    if len(series)>1:
        common=series[0].keys() & series[-1].keys()
        if common:
            inflation=round(100*(sum(series[0][k] for k in common)/sum(series[-1][k] for k in common)-1),3)
    pools={k:v for k,v in available(c).items() if k==dc.TIER}
    pools.update(season.PAID_CASES)
    pools["final"]=[dict(name=season.PRIZES[k][0],price=season.PRIZES[k][1]*season.PRIZE_UNIT,
                         slug="winter"+k,weight=w) for k,w in zip(("watch","skull","pepe"),(60,30,10))]
    return dict(pending=pending,logs=logs,codes=codes,supply=supply,owner=owner,limited=limited_nft.catalog() if owner else [],
                duplicates=duplicates,gifts=promo_gifts(c,owner),pool=pools,costs=season.COSTS,inflation=inflation)


def tick(c):
    c.execute(f"SELECT 1 FROM fp_supply WHERE day={TODAY}")
    if not c.fetchone():
        prices={i["slug"]:i["price"] for group in available(c).values() for i in group}
        c.execute("SELECT count(*) FROM (SELECT slug,serial FROM fp_chat_items GROUP BY slug,serial HAVING count(*)>1) x")
        dup=c.fetchone()[0]
        c.execute(f"""INSERT INTO fp_supply SELECT {TODAY},coalesce(sum(balance),0),count(*),%s::jsonb,%s FROM users
                    ON CONFLICT DO NOTHING RETURNING day""",(json.dumps(prices),dup))
        if c.fetchone() and dup:
            for admin in tg.ALERT_ADMINS:
                tg.mail(c,admin,f"Проверка NFT · дубликатов: {dup}. Откройте админ-панель → Дубликаты NFT.")
    c.execute("DELETE FROM fp_next WHERE starts<=extract(epoch FROM now()) RETURNING label,starts,days,actor")
    row=c.fetchone()
    if not row:
        return
    label,starts,days,actor=row
    c.execute("LOCK TABLE fp_chat_players,fp_chat_claims,fp_chat_quests,fp_chat_events IN SHARE ROW EXCLUSIVE MODE")
    c.execute("""INSERT INTO fp_past VALUES(%s,%s,jsonb_build_object(
              'players',(SELECT jsonb_agg(p) FROM fp_chat_players p),
              'claims',(SELECT jsonb_agg(p) FROM fp_chat_claims p),
              'quests',(SELECT jsonb_agg(p) FROM fp_chat_quests p),
              'events',(SELECT jsonb_agg(p) FROM fp_chat_events p)))""",(starts,label))
    c.execute("DELETE FROM fp_chat_claims; DELETE FROM fp_chat_quests; DELETE FROM fp_chat_events; UPDATE fp_chat_players SET xp=0,premium=false")
    c.execute("UPDATE tg_season SET ends=to_timestamp(%s)+%s*interval '1 day' WHERE id=1",(starts,days))
    c.execute("INSERT INTO game_admin_audit(actor,action,detail) VALUES(%s,'season:start',%s)",(actor,label))
