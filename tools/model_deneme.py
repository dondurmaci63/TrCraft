"""Yerel çeviri modelini Windows'ta ölçer: dosyalar, boyut, hız, örnek çeviriler."""

import hashlib
import json
import os
import time
import urllib.request
from pathlib import Path

REPO = "quickmt/quickmt-en-tr"
info = json.load(urllib.request.urlopen(f"https://huggingface.co/api/models/{REPO}?blobs=true"))
print("sürüm", info["sha"], "lisans", info.get("cardData", {}).get("license"))
out = Path("model")
out.mkdir()
for f in info["siblings"]:
    print(f["rfilename"], f.get("size"), (f.get("lfs") or {}).get("sha256"))
    if "/" in f["rfilename"] or f["rfilename"].startswith(".git"):
        continue
    t = time.time()
    urllib.request.urlretrieve(f"https://huggingface.co/{REPO}/resolve/{info['sha']}/{f['rfilename']}", out / f["rfilename"])
    data = (out / f["rfilename"]).read_bytes()
    print("   indi", len(data), hashlib.sha256(data).hexdigest(), f"{time.time() - t:.1f} sn")
print((out / "config.json").read_text("utf-8")[:1500])

import ctranslate2  # noqa: E402
import sentencepiece as spm  # noqa: E402

print("çekirdek", os.cpu_count(), "destek", ctranslate2.get_supported_compute_types("cpu"))
src = spm.SentencePieceProcessor(model_file=str(out / "src.spm.model"))
tgt = spm.SentencePieceProcessor(model_file=str(out / "tgt.spm.model"))
S = """Play
Start Game
Options
Back
Deck
Engine Room
ENGINE ROOM
engine room
NEW GAME
New Game
Quit
Are you sure you want to quit?
You have {0} lives left.
Press {0} to jump, {1} to attack.
Collect {0} coins to unlock the next level!
90% of my hard drive is memes.
Welcome, ninja! The evil captain has stolen your forest friends.
I can't believe you made it this far. Impressive.
Watch out! The floor is electrified.
Your best time: {0} seconds
Loading...
Sword of the Fallen King
Restores 50 health and removes poison.
What are you waiting for? Get out of here before the ship explodes!
Fire
Save
Resume
Level complete
He looked at the old lighthouse, wondering whether anyone still lived there. The wind was cold.
Shut up, you stupid robot.""".splitlines()
for eos in ([], ["</s>"]):
    t = time.time()
    tr = ctranslate2.Translator(str(out), device="cpu", compute_type="int8", inter_threads=1, intra_threads=0)
    print(f"\n=== eos {eos}: yükleme {time.time() - t:.1f} sn, tür {tr.compute_type}")
    for beam in (1, 2, 5):
        t = time.time()
        r = tr.translate_batch([src.encode(s, out_type=str) + eos for s in S], beam_size=beam, max_batch_size=32, max_decoding_length=256)
        dt = time.time() - t
        print(f"--- beam {beam}: {dt:.2f} sn")
        for a, b in zip(S, r):
            print(f"{a}  =>  {tgt.decode(b.hypotheses[0])}")
many = [src.encode(f"{s} {i}", out_type=str) for i in range(20) for s in S]
for kind in ("int8", "default"):
    tr = ctranslate2.Translator(str(out), device="cpu", compute_type=kind)
    t = time.time()
    tr.translate_batch(many, beam_size=2, max_batch_size=2048, batch_type="tokens", max_decoding_length=256)
    print(f"toplu {len(many)} metin, {kind}, beam 2: {time.time() - t:.1f} sn")
