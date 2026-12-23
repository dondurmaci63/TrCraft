"""Geçici ölçüm: indirme bağlantı sayısı ve çeviri çalıştırma seçenekleri."""

import hashlib, json, os, re, sys, threading, time, urllib.request  # noqa: E401
from concurrent.futures import ThreadPoolExecutor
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


def indir():
    pack = local.GEMMA[2]
    name, (size, _) = next(iter(pack.files.items()))
    url = f"{pack.url}/{name}"
    r = get(url, {"Range": "bytes=0-99"})
    say("son adres", re.sub(r"\?.*", "", r.url), r.status, {k: v for k, v in r.headers.items() if "igest" not in k and len(v) < 200})
    target = Path("deneme.bin")
    span = 1_200_000_000
    for turn in range(2):
        for n in (1, 2, 4, 8, 16):
            offset, lock, piece = [0], threading.Lock(), 32 << 20
            first = [None]
            with target.open("wb") as f:
                f.truncate(span)
            start = time.monotonic()

            def work():
                with target.open("r+b") as f:
                    while True:
                        with lock:
                            a = offset[0]
                            if a >= span:
                                return
                            offset[0] = b = min(a + (piece if n > 1 else span), span)
                        f.seek(a)
                        with get(url, {"Range": f"bytes={a}-{b - 1}"}) as r:
                            first[0] = first[0] or time.monotonic() - start
                            while block := r.read1(1 << 18):
                                f.write(block)

            threads = [threading.Thread(target=work) for _ in range(n)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            took = time.monotonic() - start
            say(f"tur {turn} bağlantı {n}: {took:.1f} sn {span / took / 1e6:.0f} MB/sn, ilk yanıt {first[0]:.2f}")
    start = time.monotonic()
    with target.open("rb") as f:
        hashlib.file_digest(f, "sha256")
    say(f"özet: {span / (time.monotonic() - start) / 1e6:.0f} MB/sn")


def ceviri(boy):
    from trcraft import gemma

    pack = local.GEMMA[boy]
    info = json.load(get(f"{local.HOST}/api/models/{pack.repo}/revision/main?blobs=true"))
    say("depo", pack.repo, info["sha"])
    drafts = []
    for s in info["siblings"]:
        if re.search("mtp|assistant|draft", s["rfilename"], re.I):
            say("  ek", s["rfilename"], s.get("size"), (s.get("lfs") or {}).get("sha256"))
            if s["rfilename"].endswith(".gguf"):
                drafts.append(s)
    folder = Path("m").absolute()
    folder.mkdir()
    local.GEMMA = (pack,)
    local.download(folder, lambda f: None, threading.Event())
    draft = None
    best = [d for d in drafts if "Q8_0" in d["rfilename"]] or [d for d in drafts if "Q4_K_M" in d["rfilename"]] or drafts
    if best:
        draft = folder / "taslak.gguf"
        say("taslak", best[0]["rfilename"])
        draft.write_bytes(get(f"{local.HOST}/{pack.repo}/resolve/{info['sha']}/{best[0]['rfilename']}").read())
    texts = [t for t in TEXTS if not local._ready_made(t)] * 1
    batches = [texts[i : i + 8] for i in range(0, len(texts), 8)]
    big = [texts[i : i + 16] for i in range(0, len(texts), 16)]
    mtp = ["--spec-type", "draft-mtp", "-md", str(draft)]
    plans = [("np1", 1, [], big), ("np1-t4", 1, ["-t", "4"], big), ("np4x8", 4, ["-kvu"], batches), ("np4x8-t4", 4, ["-kvu", "-t", "4"], batches)]
    if draft:
        plans += [("mtp", 1, mtp, big), ("mtp-n2", 1, [*mtp, "--spec-draft-n-max", "2"], big), ("mtp-np4", 4, ["-kvu", *mtp], batches), ("mtp-t4", 1, [*mtp, "-t", "4"], big)]
    real = gemma.subprocess.Popen
    base = None
    for label, np, extra, work in plans:
        def launch(command, **k):
            command = list(command)
            command[command.index("-np") + 1] = str(np)
            return real(command + extra, **k)

        gemma.subprocess.Popen = launch
        engine = gemma.Gemma(folder, pack)
        try:
            start = time.monotonic()
            engine._start()
            opened = time.monotonic() - start
            start = time.monotonic()
            with ThreadPoolExecutor(np) as pool:
                out = [t for b in pool.map(engine._ask, work) for t in b]
            took = time.monotonic() - start
            rss = next(l for l in Path(f"/proc/{engine._process.pid}/status").read_text().splitlines() if "VmHWM" in l)
            say(f"{label}: açılış {opened:.1f}, {took:.1f} sn, {rss}, cpu-only {engine._no_card}")
            base = base or out
            for a, b, c in zip(texts, base, out):
                if label == "np1":
                    say("   ", a, "=>", c)
                elif b != c:
                    say("    fark:", b, "|", c)
        except Exception as e:
            say(label, "HATA", repr(e), (folder / local.LOG).read_text(errors="replace")[-1500:].replace("\n", " / "))
        finally:
            engine.close()
        for line in (folder / local.LOG).read_text(errors="replace").splitlines():
            if re.search("accept|draft", line):
                last = line
        if "mtp" in label:
            say("    ", last[:300])


indir() if sys.argv[1] == "indir" else ceviri(int(sys.argv[1]))
