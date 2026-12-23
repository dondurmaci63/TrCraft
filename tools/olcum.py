"""Geçici ölçüm: indirme bağlantı sayısı ve çeviri çalıştırma seçenekleri."""

import re, sys, threading, time, urllib.request  # noqa: E401
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from trcraft import local  # noqa: E402

TEXTS = """Press {0} to continue
You need {0} more stars to unlock this door.
Kill all enemies in under ten seconds!
Hold {0} to charge your shot, then release.
Your sword is broken. Find a blacksmith.
Rebind Controls
ENGINE ROOM
CREW QUARTERS
Are you sure you want to delete this save? This cannot be undone.
You can't carry any more arrows.
Well, well, well... look what the cat dragged in.
I told you not to touch that lever, didn't I?
Drop it. Now.
Captain, we've been boarded! They're heading for the bridge!
Don't get cocky, kid. You got lucky.
She's not dead. She just doesn't want to be found.
Oh great, another robot. Just what I needed today.
Cut me some slack, I've been frozen for a hundred years.
That's one small step for a ninja, one giant pain in my neck.
You really think you can take me down with a wooden stick?
Deals {0} damage to all enemies and heals you for {1} HP.
Increases critical hit chance by {0}% for {1} seconds.
Time's up! Better luck next time.
New personal best!
Checkpoint reached
Low ammo
The bridge is out. We'll have to find another way across the river.
The guard fell asleep on his watch again.
Follow the light. It will lead you home.
The king is dead, and no one has claimed the throne.
Unlock the hidden stage by finishing every level without dying.
Controller disconnected. Please reconnect it to keep playing.
You'll pay for this!
Is this some kind of joke to you?
Whoever built this place clearly had a thing for spikes.
Double-tap to dash through enemies.
Take cover! He's reloading!
I owe you one.
Fire in the hole!
Dad, when are you coming back?""".splitlines()


def say(*a):
    print("@@", *a, flush=True)


def get(url, headers=None):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "TrCraft", **(headers or {})}), timeout=60)



def zorla(boy):
    """Gerçek modelle dört istek birden: kısa, uzun ve çok uzun metinler karışık."""
    from trcraft import gemma, translate

    pack = local.GEMMA[boy]
    folder = Path("m").absolute()
    folder.mkdir()
    local.GEMMA = (pack,)
    local.memory = lambda: 64
    start = time.monotonic()
    local.download(folder, lambda f: None, threading.Event())
    say(f"indirme {time.monotonic() - start:.1f} sn")
    real, statuses, quick = gemma.Gemma._request, [], []

    def request(self, method, path, body=None, timeout=5):
        out = real(self, method, path, body, timeout)
        if body:
            statuses.append((out[0], self._free))
            if out[0] != 200:
                say("KOD", out[0], out[1][:300])
        return out

    gemma.Gemma._request = request
    small = local.Model.translate
    local.Model.translate = lambda self, texts: quick.extend(texts) or small(self, texts)
    words = [t for t in TEXTS if "{" not in t and not t.isupper()]
    long = [" ".join(words[k:] + words[:k])[:n] for k, n in ((0, 900), (3, 1500), (6, 2400), (9, 2400), (12, 2400), (15, 3500), (18, 5900))]
    for label, texts in (("kısa", TEXTS), ("karışık", [t + "!" for t in TEXTS[:12]] + long)):
        t = translate.Translator(Path(f"{label}.db").absolute(), "local", model=folder)
        start = time.monotonic()
        out = t.translate(texts)
        say(f"{label}: {time.monotonic() - start:.1f} sn, notlar {t.notes}, istekler {statuses}, küçük modele giden {len(quick)}: {[len(q) for q in quick]}")
        for a, b in zip(texts, out):
            if len(a) > 200:
                say("UZUN", len(a), len(b or ""), "||", a, "=>", b)
            say("   ", len(a), a[:150], "=>", len(b or ""), (b or "YOK")[:150], "...", (b or "")[-60:])
        t.close()
        statuses.clear(), quick.clear()
        log = (folder / local.LOG).read_text(errors="replace")
        say("günlük", [l[:200] for l in log.splitlines() if re.search(r"failed|error|purg|clear|truncat", l, re.I)][:20])


def kiyas(boy):
    """Aynı makinede: tek parça / 200 harf / 400 harf / dilbilgisi kuralı olmadan."""
    from trcraft import gemma, translate

    pack = local.GEMMA[boy]
    folder = Path("m").absolute()
    folder.mkdir()
    local.GEMMA = (pack,)
    local.memory = lambda: 64
    local.download(folder, lambda f: None, threading.Event())
    words = [t for t in TEXTS if "{" not in t and not t.isupper()]
    long = [" ".join(words[k:] + words[:k])[:n] for k, n in ((0, 900), (3, 1500), (6, 1500), (9, 1500), (12, 1500), (15, 1500), (18, 1500))]
    real = gemma.Gemma._request

    def free(self, method, path, body=None, timeout=5):
        if body:
            body.pop("grammar")
        return real(self, method, path, body, timeout)

    for tur in range(1):
        for label, piece, request in (("80", 80, real), ("200", 200, real)):
            gemma._PIECE, gemma.Gemma._request = piece, request
            db = Path(f"{label}{tur}.db").absolute()
            t = translate.Translator(db, "local", model=folder)
            t.translate(["Warm up the engine please."])
            start = time.monotonic()
            out = t.translate(long)
            say(f"{label}: {time.monotonic() - start:.1f} sn", [(len(a), len(b or "")) for a, b in zip(long, out)], t.notes)
            t.close()
            keys = {"undone": "geri al", "arrows": " ok", "cat dragged": "kedi", "lever": "kolu", "Captain": "Kaptan", "slack": "yüz yıl",
                    "neck": "boyn", "wooden": "tahta", "ammo": "ephane", "river": "ehr|ehir", "guard fell": "uhaf|ekçi|öbet", "lead you": "götür|ulaştır",
                    "throne": "taht", "hidden stage": "gizli", "Controller": "kolu", "pay for": "öde", "joke": "şaka", "spikes": "diken", "Double-tap": "çift|iki kez",
                    "owe": "borç", "Dad": "Baba", "blacksmith": "demirci", "robot": "robot", "personal best": "rekor", "ten seconds": "saniye", "cocky": "çocuk"}  # fmt: skip
            for a, b in zip(long, out):
                lost = [k for k, v in keys.items() if k in a and not re.search(v, b, re.I)]
                say("  eksik olabilir", lost, b if lost else "")
            say("  örnek", out[1])


kiyas(int(sys.argv[1]))
