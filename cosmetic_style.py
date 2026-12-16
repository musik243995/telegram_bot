"""Stable, non-economic collectible cosmetics and profile preferences."""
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
    "classic": ("Классическая", "◈"), "ice": ("Кристальная", "❄️"),
    "gold": ("Золотая", "👑"), "aurora": ("Неоновая", "✨"),
    "ruby": ("Рубиновая", "💎"), "night": ("Звёздная", "🌙"),
}
TITLES = {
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
    return dict(background=background or "Ледяной синий", background_id=bg[0],
                colors=[bg[1],bg[2]],effect_id=effect,effect=EFFECTS[effect],
                pattern_id=pattern,pattern=PATTERNS[pattern],shade=shade,accent=PALETTES[shade],
                code=digest.hex()[:12].upper())


def decorate(item):
    item["traits"] = collectible_traits(item["slug"],item["serial"],item["background"])
    return item


def trait_text(traits):
    return (f"✨ Эффект: {traits['effect']}\n🔷 Узор: {traits['pattern']}\n"
            f"🎨 Оттенок: {traits['shade']}\nID: {traits['code']}")


def style_options(completed):
    return {
        "theme":[dict(id=k,label=v[0],icon=v[1],unlocked=True) for k,v in THEMES.items()],
        "frame":[dict(id=k,label=v[0],icon=v[1],unlocked=True) for k,v in FRAMES.items()],
        "title":[dict(id=k,label=v[0],required=v[1],unlocked=completed>=v[1]) for k,v in TITLES.items()],
    }


def style_state(row, completed, automatic_title):
    theme,frame,title = row or DEFAULT_STYLE
    theme = theme if theme in THEMES else DEFAULT_STYLE[0]
    frame = frame if frame in FRAMES else DEFAULT_STYLE[1]
    title = title if title in TITLES and completed>=TITLES[title][1] else "auto"
    return dict(theme=theme,frame=frame,title=title,theme_name=THEMES[theme][0],
                theme_icon=THEMES[theme][1],frame_name=FRAMES[frame][0],frame_icon=FRAMES[frame][1],
                display_title=automatic_title if title=="auto" else "" if title=="none" else TITLES[title][0],
                options=style_options(completed))


def change_style(c,u,kind,value):
    if kind not in ("theme","frame","title"):
        return "Неизвестная настройка."
    if kind=="title":
        c.execute("SELECT COUNT(*) FROM fp_album_claims WHERE uid=%s",(u,))
        completed=c.fetchone()[0]
    else:
        completed=0
    choices=style_options(completed)[kind]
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
            for y in range(size):
                a=y/(size-1)
                color=tuple(round(c1[i]*(1-a)+c2[i]*a) for i in range(3))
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
