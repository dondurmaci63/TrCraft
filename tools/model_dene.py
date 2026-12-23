"""Yerel çeviri adaylarını aynı oyun yazılarıyla dener (yalnız Actions'ta, model_dene.yml çalıştırır)."""

import json
import subprocess
import sys
import time
import urllib.request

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

RULES = (
    " Produce only the Turkish translation, without any additional explanations or commentary."
)
OFFICIAL = (
    "You are a professional English (en-US) to Turkish (tr-TR) translator. Your goal is to accurately convey the meaning "
    "and nuances of the original English text while adhering to Turkish grammar, vocabulary, and cultural sensitivities."
    + RULES
)
GAME = (
    OFFICIAL + " The text comes from a video game: use natural, idiomatic Turkish that players would expect, address the "
    "player informally (sen), and copy marks such as {0} unchanged."
)


def ask(prompt: str) -> str:
    body = {"messages": [{"role": "user", "content": prompt}], "temperature": 0, "max_tokens": 200,
            "chat_template_kwargs": {"enable_thinking": False}}  # fmt: skip
    request = urllib.request.Request(
        "http://127.0.0.1:8080/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=600) as r:
        return json.load(r)["choices"][0]["message"]["content"].strip()


def main() -> None:
    server, model = sys.argv[1:]
    process = subprocess.Popen([server, "-m", model, "-c", "2048", "-np", "1", "--port", "8080", "--jinja"],
                               stdout=subprocess.DEVNULL, stderr=open("sunucu.txt", "w"))  # fmt: skip
    try:
        for _ in range(300):
            try:
                urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=5)
                break
            except OSError:
                if process.poll() is not None:
                    raise SystemExit(open("sunucu.txt").read()[-3000:])
                time.sleep(1)
        for name, head in (("RESMI", OFFICIAL), ("OYUN", GAME)):
            start = time.time()
            for n, text in enumerate(TEXTS, 1):
                out = ask(f"{head}\nPlease translate the following English text into Turkish:\n\n\n{text}")
                print(f"@@{name} {n}|{out!r}", flush=True)
            print(f"@@{name} SURE {time.time() - start:.0f} sn", flush=True)
        rss = subprocess.run(["ps", "-o", "rss=", "-p", str(process.pid)], capture_output=True, text=True).stdout
        print(f"@@BELLEK {int(rss) // 1024} MB")
    finally:
        process.kill()


if __name__ == "__main__":
    main()
