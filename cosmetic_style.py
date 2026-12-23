"""Stable collectible cosmetics, rarity scores and profile preferences."""
import hashlib

# Existing background names remain valid; new items may receive additional styles.
BACKGROUNDS = {
    "Ледяной синий": ("ice", "#25729b", "#0b263d"),
    "Северное сияние": ("aurora", "#168d83", "#142c52"),
    "Снежный белый": ("snow", "#b0d6e6", "#46697d"),
    "Рубиновый": ("ruby", "#aa3758", "#311b36"),
    "Полярная ночь": ("night", "#4059a0", "#11162e"),
    "Золотой": ("gold", "#ca9640", "#422b20"),
    "Лунный свет": ("moon", "#b4a9d5", "#30334d"),
    "Изумрудный": ("emerald", "#259b6d", "#143829"),
    "Аметистовый": ("amethyst", "#8b5fd1", "#2e1c51"),
    "Розовый кварц": ("rose", "#c56c96", "#492b51"),
    "Звёздная пыль": ("cosmic", "#4f80bd", "#1c1743"),
    "Огненный закат": ("sunset", "#d47a48", "#542c43"),
    "Чёрный": ("black", "#343842", "#08090d"),
}
EFFECTS = {
    "glow": "Узорное сияние", "frost": "Морозный блеск", "sparkle": "Звёздные искры",
    "halo": "Световой ореол", "prism": "Призма", "aurora": "Полярное сияние",
}
PATTERNS = {
    "stars": "Созвездия", "crystal": "Кристаллы", "waves": "Волны",
    "dots": "Звёздная пыль", "diamond": "Ромбы", "orbit": "Орбиты",
}
PALETTES = {
    "Лазурь": "#aee9ff", "Мята": "#9af2ca", "Золото": "#ffe1a1",
    "Сирень": "#d0b4ff", "Роза": "#ffd0e0", "Серебро": "#e3eefb",
}
THEMES = {
    "ice": ("Ледяной", "❄️"), "aurora": ("Северное сияние", "🌌"),
    "royal": ("Королевский", "👑"), "ruby": ("Рубиновый", "🌹"),
    "night": ("Космос", "🌙"), "emerald": ("Изумрудный", "💚"),
}
FRAMES = {
    "frost": ("Полярная корона", "❄️"),
    "classic": ("Классическая", "◈"), "ice": ("Кристальная", "❄️"),
    "gold": ("Золотая", "👑"), "aurora": ("Неоновая", "✨"),
    "ruby": ("Рубиновая", "💎"), "night": ("Звёздная", "🌙"),
}
TITLES = {
    "champion": ("Чемпион зимы", 0),
    "auto": ("Автоматический", 0), "none": ("Без титула", 0),
    "novice": ("Начинающий коллекционер", 0), "explorer": ("Исследователь", 0),
    "winter": ("Зимний путешественник", 0), "collector": ("Коллекционер", 1),
    "master": ("Мастер коллекций", 3), "legend": ("Легенда коллекций", 6),
}
DEFAULT_STYLE = ("ice", "classic", "auto")


def collectible_traits(slug, serial, background):
    """Cosmetics are derived from immutable slug + serial, not the owner."""
    digest = hashlib.sha256(f"flippy-cosmetics-v1:{slug}:{serial}".encode()).digest()
    bg = BACKGROUNDS.get(background, BACKGROUNDS["Ледяной синий"])
    effect = tuple(EFFECTS)[digest[0] % len(EFFECTS)]
    pattern = tuple(PATTERNS)[digest[1] % len(PATTERNS)]
    shade = tuple(PALETTES)[digest[2] % len(PALETTES)]
    result=dict(background=background or "Ледяной синий", background_id=bg[0],
                colors=[bg[1],bg[2]],effect_id=effect,effect=EFFECTS[effect],
                pattern_id=pattern,pattern=PATTERNS[pattern],shade=shade,accent=PALETTES[shade],
                code=digest.hex()[:12].upper())
    score=rarity_index(result,serial)
    if score is not None:result["rarity"]=score
    return result


def decorate(item):
    item["traits"] = collectible_traits(item["slug"],item["serial"],item["background"])
    return item


def trait_text(traits):
    return (f"✨ Эффект: {traits['effect']}\n🔷 Узор: {traits['pattern']}\n"
            f"🎨 Оттенок: {traits['shade']}\nID: {traits['code']}"+rarity_text(traits))


def style_options(completed, finished=False):
    return {
        "theme":[dict(id=k,label=v[0],icon=v[1],unlocked=True) for k,v in THEMES.items()],
        "frame":[dict(id=k,label=v[0],icon=v[1],unlocked=True) for k,v in FRAMES.items() if finished or k!="frost"],
        "title":[dict(id=k,label=v[0],required=v[1],unlocked=completed>=v[1]) for k,v in TITLES.items() if finished or k!="champion"],
    }


def style_state(row, completed, automatic_title, finished=False):
    theme,frame,title = row or DEFAULT_STYLE
    theme = theme if theme in THEMES else DEFAULT_STYLE[0]
    frame = frame if frame in FRAMES and (finished or frame!="frost") else DEFAULT_STYLE[1]
    title = title if title in TITLES and (finished or title!="champion") and completed>=TITLES[title][1] else "auto"
    return dict(theme=theme,frame=frame,title=title,theme_name=THEMES[theme][0],
                theme_icon=THEMES[theme][1],frame_name=FRAMES[frame][0],frame_icon=FRAMES[frame][1],
                display_title=automatic_title if title=="auto" else "" if title=="none" else TITLES[title][0],
                options=style_options(completed,finished))


def change_style(c,u,kind,value):
    if kind not in ("theme","frame","title"):
        return "Неизвестная настройка."
    if kind=="title":
        c.execute("SELECT COUNT(*) FROM fp_album_claims WHERE uid=%s",(u,))
        completed=c.fetchone()[0]
    else:
        completed=0
    finished=False
    if (kind,value) in (("frame","frost"),("title","champion")):
        c.execute("SELECT 1 FROM fp_chat_players WHERE uid=%s AND xp>=10000",(u,))
        finished=bool(c.fetchone())
        if not finished:return "Достигните 100-го уровня Флипи-пасса."
    choices=style_options(completed,finished)[kind]
    choice=next((o for o in choices if o["id"]==value),None)
    if not choice or not choice["unlocked"]:
        return "Оформление недоступно или титул ещё не открыт."
    # Only constant, validated column names enter the SQL.
    c.execute(f"INSERT INTO fp_profile_style(uid,{kind}) VALUES(%s,%s) ON CONFLICT(uid) DO UPDATE SET {kind}=EXCLUDED.{kind}",(u,value))
    return "✅ Сохранено: "+choice["label"]


def normalize_art(data):
    """Validate and downsample original game artwork before caching it."""
    from PIL import Image
    from io import BytesIO
    with Image.open(BytesIO(data)) as im:
        if im.width*im.height>16_000_000:
            raise ValueError("Artwork too large")
        im.load()
        rgba=im.convert("RGBA")
        rgba.thumbnail((560,560),Image.Resampling.LANCZOS)
        out=BytesIO()
        rgba.save(out,format="PNG")
        return out.getvalue()


def render_card(data,traits=None):
    """Render a collectible's own palette and stable decorative pattern."""
    from PIL import Image,ImageDraw,ImageColor
    from io import BytesIO
    import random
    with Image.open(BytesIO(data)) as im:
        art=im.convert("RGBA")
        if not traits:
            canvas=Image.new("RGB",art.size,(235,240,248))
            canvas.paste(art,mask=art.getchannel("A"))
        else:
            size=640
            c1,c2=[ImageColor.getrgb(c) for c in traits["colors"]]
            accent=ImageColor.getrgb(traits["accent"])
            canvas=Image.new("RGB",(size,size))
            draw=ImageDraw.Draw(canvas)
            import colorsys
            for y in range(size):
                a=y/(size-1)
                color=tuple(round(c1[i]*(1-a)+c2[i]*a) for i in range(3))
                if traits.get("background")=="Радужный":
                    color=tuple(round(v*255) for v in colorsys.hsv_to_rgb(a,.65,.89))
                draw.line((0,y,size,y),fill=color)
            layer=Image.new("RGBA",canvas.size,(0,0,0,0))
            d=ImageDraw.Draw(layer)
            rng=random.Random(int(traits["code"],16))
            pat=traits["pattern_id"]
            for _ in range(36):
                x,y=rng.randint(20,620),rng.randint(20,620)
                r=rng.randint(3,12)
                col=(*accent,55)
                if pat in ("diamond","crystal"): d.polygon([(x,y-r),(x+r,y),(x,y+r),(x-r,y)],outline=col,width=2)
                elif pat in ("waves","orbit"): d.arc((x-r*3,y-r*2,x+r*3,y+r*2),20,320,fill=col,width=2)
                elif pat in ("stars","dots"): d.ellipse((x-r//2,y-r//2,x+r//2,y+r//2),fill=col)
            if traits["effect_id"] in ("halo","prism","aurora"):
                for inset in (50,70,90): d.ellipse((inset,inset,size-inset,size-inset),outline=(*accent,45),width=3)
            else:
                for _ in range(22):
                    x,y=rng.randint(28,612),rng.randint(28,612)
                    r=rng.randint(4,10)
                    d.line((x-r,y,x+r,y),fill=(*accent,100),width=1)
                    d.line((x,y-r,x,y+r),fill=(*accent,100),width=1)
            d.rounded_rectangle((13,13,627,627),radius=38,outline=(*accent,135),width=3)
            canvas=Image.alpha_composite(canvas.convert("RGBA"),layer)
            art.thumbnail((450,450),Image.Resampling.LANCZOS)
            x,y=(size-art.width)//2,(size-art.height)//2
            canvas.alpha_composite(art,(x,y))
            canvas=canvas.convert("RGB")
    out=BytesIO()
    canvas.save(out,format="JPEG",quality=90,optimize=True)
    return out.getvalue()

# A snapshot of circulating (not sold to the bot) items, refreshed by one
# background task instead of scanning the collection for each card request.
_rarity_snapshot=None


def set_rarity_distribution(rows,updated=None):
    from collections import Counter
    import time
    global _rarity_snapshot
    bg,ef,pa=Counter(),Counter(),Counter()
    for background,effect,pattern,n in rows:
        n=int(n)
        if n<=0:continue
        bg[background or "Ледяной синий"]+=n
        ef[effect]+=n
        pa[pattern]+=n
    total=sum(bg.values())
    _rarity_snapshot=(total,bg,ef,pa,int(time.time() if updated is None else updated))


def rarity_index(traits,serial):
    """Equal weighting: three relative frequency components and early serials.

    Each trait is compared to the most common value in the live distribution.
    The score is also used at issuance to calculate a bounded price bonus; it never changes drop odds.
    """
    import math
    snapshot=_rarity_snapshot
    if not snapshot or snapshot[0]<=0:return None
    total,bg,ef,pa,at=snapshot
    specs=(("background",bg,traits["background"]),("effect",ef,traits["effect_id"]),("pattern",pa,traits["pattern_id"]))
    components={}
    fractions=[]
    for name,counts,value in specs:
        n=counts.get(value,0)
        most=max(counts.values(),default=1)
        fractions.append(100*(most-n)/(most+1))
        components[name]=dict(count=n,percent=round(100*n/total,2))
    serial_points=100/math.sqrt(max(1,int(serial)))
    score=round((sum(fractions)+serial_points)/4)
    return dict(score=max(0,min(100,score)),total=total,at=at,components=components,
                serial_points=round(serial_points,1))


def refresh_rarity_distribution(get_db):
    # PostgreSQL's core SHA256 function has exactly the same byte representation
    # as collectible_traits; grouped output is small regardless of NFT count.
    try:
        with get_db() as db:
            c=db.cursor()
            c.execute("""SELECT COALESCE(background,'Ледяной синий'),
                get_byte(sha256(convert_to('flippy-cosmetics-v1:'||slug||':'||serial::text,'UTF8')),0) %% %s,
                get_byte(sha256(convert_to('flippy-cosmetics-v1:'||slug||':'||serial::text,'UTF8')),1) %% %s,
                COUNT(*) FROM fp_chat_items WHERE NOT sold GROUP BY 1,2,3""",(len(EFFECTS),len(PATTERNS)))
            grouped=[(bg,tuple(EFFECTS)[e],tuple(PATTERNS)[p],n) for bg,e,p,n in c.fetchall()]
    except Exception:
        # Compatible with older PostgreSQL installations without the core hash
        # function. This is a separate read transaction; player mutations are unaffected.
        from collections import Counter
        counts=Counter()
        with get_db() as db:
            c=db.cursor()
            c.execute("SELECT slug,serial,background FROM fp_chat_items WHERE NOT sold")
            while True:
                rows=c.fetchmany(2000)
                if not rows:break
                for slug,serial,bg in rows:
                    d=hashlib.sha256(f"flippy-cosmetics-v1:{slug}:{serial}".encode()).digest()
                    counts[(bg,tuple(EFFECTS)[d[0]%len(EFFECTS)],tuple(PATTERNS)[d[1]%len(PATTERNS)])]+=1
        grouped=[(*k,n) for k,n in counts.items()]
    set_rarity_distribution(grouped)

def rarity_text(traits):
    r=traits.get("rarity")
    if not r:return ""
    c=r["components"]
    return (f"\n📊 Индекс редкости: {r['score']}/100"
            f"\nФон {c['background']['percent']}% · эффект {c['effect']['percent']}% · узор {c['pattern']['percent']}%")
