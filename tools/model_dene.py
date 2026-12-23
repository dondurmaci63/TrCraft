"""Güçlü yerel çeviriyi uygulamanın kendi koduyla dener: python tools/model_dene.py <0|1|2> (model_dene.yml çalıştırır)."""

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from trcraft import local  # noqa: E402
from trcraft.gemma import Gemma  # noqa: E402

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


def main() -> None:
    local.GEMMA = (pack := local.GEMMA[int(sys.argv[1])],)
    folder = Path("Ömer ğış")
    print("@@BELLEK", round(local.memory(), 1), local.size_text(folder), flush=True)
    local.download(folder, lambda _f: None, threading.Event())
    engine = local.load(folder)
    assert isinstance(engine, Gemma)
    start = time.monotonic()
    engine.translate(["Hello there, ninja."])
    print(f"@@ACILIS {time.monotonic() - start:.1f} sn, işlemci: {engine._no_card}", flush=True)
    start = time.monotonic()
    out = [t for i in range(0, len(TEXTS), 16) for t in engine.translate(TEXTS[i : i + 16])]
    print(f"@@SURE {pack.repo} {time.monotonic() - start:.1f} sn, küçük modele kalan: {engine._quick is not None}")
    for source, done in zip(TEXTS, out, strict=True):
        print(f"@@ {source} => {done}")
    engine.close()


if __name__ == "__main__":
    main()
