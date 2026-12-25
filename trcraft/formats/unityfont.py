"""Unity yazı tiplerine eksik Türkçe harfler.

Font: gömülü TTF/OTF genişletilir (ttf.extend).
TextMeshPro (TMP_FontAsset): statik atlasın boş yerine, atlasın kendi SDF harflerinden türetilen
harfler çizilir; dinamik ve kaynak yazı tipli varlığa TTF'i genişletmek yeter.
Emin olunamayan her durumda FormatError: dosyaya dokunulmaz.
"""

from __future__ import annotations

import copy
import math
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from PIL import Image, ImageChops
from UnityPy.classes import PPtr

from ..model import FontFix, FormatError
from . import UNITY_FILE, unity
from .renpyfont import BASES, extend, lacking, missing

_MAX_FILE = 1_500_000_000
_ALPHA8 = 1
# TMP'nin her projeye eklediği yedek yazı tipi: başka TMP varlığı olan oyunda eksikse oyun sadeleştirilmez.
_DEFAULT_ASSET = "LiberationSans"
_FALLBACKS = ("m_FallbackFontAssetTable", "fallbackFontAssets", "m_fallbackFontAssets")


# --- nesneleri bulma -------------------------------------------------------


def _kind(obj, seen: dict) -> str | None:
    """'font', 'tmp', 'settings' ya da None."""
    name = obj.type.name
    if name == "Font":
        return "font"
    if name != "MonoBehaviour":
        return None
    try:
        if unity._typetreeless(obj):
            if obj.assets_file.environment.typetree_generator is None:
                return None
            return {"TMP_FontAsset": "tmp", "TMP_Settings": "settings"}.get(unity._class_name(obj, seen))
        fields = {n.m_Name for n in obj.serialized_type.node.m_Children}
    except Exception:  # betiği bulunamayan nesne
        return None
    if fields & {"m_CharacterTable", "m_glyphInfoList"} and fields & {"m_AtlasTextures", "atlas", "m_fontInfo"}:
        return "tmp"
    if {"m_defaultFontAsset", "m_fallbackFontAssets"} <= fields:
        return "settings"
    return None


def _deref(obj, pointer):
    """Typetree'deki {m_FileID, m_PathID} -> nesne; boş ya da bulunamıyorsa None."""
    try:
        if not pointer["m_PathID"]:
            return None
        return PPtr(m_FileID=pointer["m_FileID"], m_PathID=pointer["m_PathID"], assetsfile=obj.assets_file).deref()
    except Exception:
        return None


def _bytes(value) -> bytes:
    if isinstance(value, str):
        return value.encode("utf-8", "surrogateescape")
    return bytes(v & 0xFF for v in value) if isinstance(value, list) else bytes(value)


def _source_font(obj, tree) -> bytes:
    """Dinamik varlığın çalışırken harf ürettiği TTF; yoksa boş."""
    if not tree.get("m_AtlasPopulationMode"):
        return b""
    font = _deref(obj, tree.get("m_SourceFontFile") or {"m_PathID": 0, "m_FileID": 0})
    if font is None:
        return b""
    try:
        return _bytes(font.parse_as_dict().get("m_FontData") or b"")
    except Exception:
        return b""


def _codes(tree) -> set[int]:
    return {c["m_Unicode"] for c in tree.get("m_CharacterTable") or []}


def _covered(obj, tree, visited: set) -> set[int]:
    """Varlığın ve yedeklerinin gösterebildiği Türkçe harfler."""
    key = (obj.assets_file.name, obj.path_id)
    if key in visited:
        return set()
    visited.add(key)
    found = _codes(tree) & {ord(c) for c in BASES}
    if _source_font(obj, tree):
        found |= {ord(c) for c in BASES}  # kaynak TTF eksikse Font işi genişletir ya da bildirir
    for name in _FALLBACKS:
        for pointer in tree.get(name) or []:
            other = _deref(obj, pointer)
            if other is None:
                continue
            try:
                found |= _covered(other, other.parse_as_dict(), visited)
            except Exception:
                continue
    return found


def _tmp_lacks(obj, tree) -> str:
    if "m_CharacterTable" not in tree:  # eski TMP biçimi
        codes = {c.get("id") for c in tree.get("m_glyphInfoList") or []}
        return missing(codes)
    if _source_font(obj, tree):
        return ""
    have = _covered(obj, tree, set())
    return "".join(c for c in missing(_codes(tree)) if ord(c) not in have)


# --- SDF harf parçaları ----------------------------------------------------


@dataclass
class _Part:
    """Atlas parçası: görüntü (üstten aşağı, çevresinde `pad` boşluk) ve iç dikdörtgenin harf koordinatı (y yukarı)."""

    image: Image.Image
    x: int
    top: int
    w: int
    h: int

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def bottom(self) -> int:
        return self.top - self.h

    def moved(self, cx: float, bottom: float) -> _Part:
        return _Part(self.image, round(cx - self.w / 2), round(bottom) + self.h, self.w, self.h)


def _inside(image: Image.Image) -> Image.Image:
    return image.point(lambda v: 255 if v >= 128 else 0)


def _trim(image: Image.Image, left: int, top: int, pad: int) -> _Part:
    """(left, top): görüntünün sol üst pikselinin harf koordinatı."""
    box = _inside(image).getbbox()
    if box is None:
        raise FormatError("Atlas harfi boş")
    x0, y0, x1, y1 = box
    return _Part(image.crop((x0 - pad, y0 - pad, x1 + pad, y1 + pad)), left + x0, top - y0, x1 - x0, y1 - y0)


def _compose(parts: list[_Part], pad: int) -> _Part:
    left, top = min(p.x for p in parts), max(p.top for p in parts)
    w, h = max(p.x + p.w for p in parts) - left, top - min(p.bottom for p in parts)
    canvas = Image.new("L", (w + 2 * pad, h + 2 * pad))
    for part in parts:
        layer = Image.new("L", canvas.size)
        layer.paste(part.image, (part.x - left, top - part.top))
        canvas = ImageChops.lighter(canvas, layer)
    return _Part(canvas, left, top, w, h)


def _draw(points: list[tuple[float, float]], thick: float, pad: int, step: float) -> _Part:
    """Kalın kırık çizginin SDF'i (harf koordinatında)."""
    half = max(thick, 1.0) / 2
    left = math.floor(min(x for x, _ in points) - half)
    top = math.ceil(max(y for _, y in points) + half)
    w = math.ceil(max(x for x, _ in points) + half) - left
    h = top - math.floor(min(y for _, y in points) - half)
    segments = list(zip(points, points[1:], strict=False))

    def distance(px: float, py: float) -> float:
        best = math.inf
        for (ax, ay), (bx, by) in segments:
            dx, dy = bx - ax, by - ay
            t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy or 1.0)))
            best = min(best, math.hypot(px - ax - t * dx, py - ay - t * dy))
        return best

    size = (w + 2 * pad, h + 2 * pad)
    pixels = bytes(
        max(0, min(255, round(127.5 + (half - distance(left - pad + c + 0.5, top + pad - r - 0.5)) * step)))
        for r in range(size[1])
        for c in range(size[0])
    )
    return _Part(Image.frombytes("L", size, pixels), left, top, w, h)


class _Maker:
    """Varlığın kendi harflerinden yeni harf parçaları."""

    def __init__(self, tree, atlases: list[Image.Image]):
        self.pad = tree.get("m_AtlasPadding") or 0
        if self.pad < 2:
            raise FormatError("Atlas boşluğu SDF için yetersiz")
        self.atlases = atlases
        self.glyphs = {g["m_Index"]: g for g in tree["m_GlyphTable"]}
        self.chars = {c["m_Unicode"]: c for c in tree["m_CharacterTable"]}
        self._parts: dict[str, _Part] = {}
        stem_char = "l" if ord("l") in self.chars else "I"
        stem = self.part(stem_char)
        self.step = self._step(stem)
        self.dot, self.gap, self.dotless = self._split_i()
        row = _inside(self.dotless.image if self.dotless else stem.image)
        band = row.crop((0, row.height // 2, row.width, row.height // 2 + 1)).getbbox()
        self.stem = band[2] - band[0] if band else self.dot.w

    def has(self, char: str) -> bool:
        return ord(char) in self.chars

    def glyph(self, char: str) -> dict:
        try:
            return self.glyphs[self.chars[ord(char)]["m_GlyphIndex"]]
        except KeyError as e:
            raise FormatError(f"Atlasta '{char}' harfi yok") from e

    def part(self, char: str) -> _Part:
        if char not in self._parts:
            glyph = self.glyph(char)
            rect, metrics = glyph["m_GlyphRect"], glyph["m_Metrics"]
            x, y, w, h = rect["m_X"], rect["m_Y"], rect["m_Width"], rect["m_Height"]
            if not w or not h or abs(metrics["m_Width"] - w) > 2 or abs(metrics["m_Height"] - h) > 2:
                raise FormatError("Atlas ölçüleri beklenen gibi değil")
            atlas = self.atlases[glyph.get("m_AtlasIndex", 0)]
            top = atlas.height - (y + h)
            image = atlas.crop((x - self.pad, top - self.pad, x + w + self.pad, top + h + self.pad))
            left, up = round(metrics["m_HorizontalBearingX"]), round(metrics["m_HorizontalBearingY"])
            self._parts[char] = _Part(image, left, up, w, h)
        return self._parts[char]

    def _step(self, part: _Part) -> float:
        """Kenardan uzaklaştıkça piksel başına düşen değer. SDF olmayan atlasta FormatError."""
        values = list(part.image.tobytes())
        inner = sum(v >= 128 for v in values)
        if sum(8 < v < 120 for v in values) < 0.3 * inner:
            raise FormatError("Atlas SDF değil")
        width = part.image.width
        row = values[(part.image.height // 2) * width :][:width]
        edge = next((i for i, v in enumerate(row) if v >= 128), 0)
        drops = sorted(b - a for a, b in zip(row[:edge], row[1:edge], strict=False) if 0 < a < b)
        return drops[len(drops) // 2] if drops else 127 / (self.pad + 1)

    def _split_i(self) -> tuple[_Part, int, _Part | None]:
        """(nokta, nokta-gövde arası, noktasız i)."""
        if self.has("i"):
            i = self.part("i")
            mask = _inside(i.image)
            rows = [mask.crop((0, r, mask.width, r + 1)).getbbox() is not None for r in range(mask.height)]
            starts = [r for r, full in enumerate(rows) if full and (r == 0 or not rows[r - 1])]
            if len(starts) == 2:
                end = next(r for r in range(starts[0], len(rows)) if not rows[r])
                cut = (end + starts[1]) // 2
                left, top = i.x - self.pad, i.top + self.pad
                dot = _trim(self._fade(i.image, cut, below=True), left, top, self.pad)
                stem = _trim(self._fade(i.image, cut, below=False), left, top, self.pad)
                return dot, max(1, dot.bottom - stem.top), stem
        if not self.has("."):
            raise FormatError("Noktanın alınacağı harf yok")
        dot = self.part(".")
        return dot, max(1, round(dot.h * 0.6)), None

    def _fade(self, image: Image.Image, cut: int, below: bool) -> Image.Image:
        """cut satırının altını (below) ya da üstünü atar; kalan kenarın alanı sönerek sürer."""
        width, height = image.size
        data = bytearray(image.tobytes())
        edge = data[cut * width : (cut + 1) * width]
        for r in range(cut + 1, height) if below else range(cut):
            drop = abs(r - cut) * self.step
            data[r * width : (r + 1) * width] = bytes(max(0, round(v - drop)) for v in edge)
        return Image.frombytes("L", image.size, bytes(data))

    def letter(self, char: str) -> tuple[_Part, dict]:
        """(yeni parça, taban harfin glyph kaydı)."""
        base = BASES[char]
        glyph = self.glyph(base)
        if char == "ı":
            if self.dotless is None:
                raise FormatError("i harfinin noktası ayrılamadı")
            return self.dotless, glyph
        part = self.part(base)
        above = part.top + self.gap
        if char == "İ":
            marks = [self.dot.moved(part.cx, above)]
        elif char in "öÖüÜ":
            side = max(self.dot.w * 1.1, part.w * 0.22)
            marks = [self.dot.moved(part.cx + s * side, above) for s in (-1, 1)]
        elif char in "ğĞ":
            marks = [self._breve(part.cx, above)]
        else:
            marks = [self._cedilla(part, char.isupper())]
        return _compose([part, *marks], self.pad), glyph

    def _breve(self, cx: float, bottom: float) -> _Part:
        if self.has("˘"):
            return self.part("˘").moved(cx, bottom)
        thick = max(1.0, min(self.stem, self.dot.h) * 0.75)
        half, rise = max(self.dot.w * 1.4, thick * 1.8), max(self.dot.h * 1.1, thick * 1.5)
        arc = [(cx - half * math.cos(a), bottom + thick / 2 + rise * (1 - math.sin(a)))
               for a in (math.pi * i / 10 for i in range(11))]  # fmt: skip
        return _draw(arc, thick, self.pad, self.step)

    def _cedilla(self, part: _Part, upper: bool) -> _Part:
        pairs = [("Ç", "C"), ("ç", "c")] if upper else [("ç", "c"), ("Ç", "C")]
        with_tail, plain = next((p for p in pairs if self.has(p[0]) and self.has(p[1])), (None, None))
        if with_tail:
            tail, body = self.part(with_tail), self.part(plain)
            row = tail.top + self.pad - body.bottom  # c'nin alt kenarının satırı
            if 0 < row < tail.image.height - self.pad:
                image = tail.image.copy()
                image.paste(0, (0, 0, image.width, row))
                box = _inside(image).getbbox()
                if box:
                    cut = _trim(image, tail.x - self.pad, tail.top + self.pad, self.pad)
                    return cut.moved(part.cx + cut.cx - body.cx, part.bottom + cut.bottom - body.bottom)
        thick = max(1.0, min(self.stem, self.dot.w) * 0.7)
        high, wide, x, y = self.dot.h * 1.8, self.dot.w * 0.6, part.cx, part.bottom + 1
        hook = [(x, y), (x, y - high * 0.35), (x + wide, y - high * 0.55), (x + wide * 0.8, y - high * 0.85),
                (x - wide, y - high)]  # fmt: skip
        return _draw(hook, thick, self.pad, self.step)


# --- atlasa yerleştirme ----------------------------------------------------


def _occupied(atlas: Image.Image, glyphs: list[dict], index: int, pad: int) -> Image.Image:
    mask = atlas.point(lambda v: 255 if v else 0)
    for glyph in glyphs:
        if glyph.get("m_AtlasIndex", 0) != index:
            continue
        rect = glyph["m_GlyphRect"]
        if rect["m_Width"] and rect["m_Height"]:
            top = atlas.height - rect["m_Y"] - rect["m_Height"]
            mask.paste(255, (rect["m_X"] - pad, top - pad,
                             rect["m_X"] + rect["m_Width"] + pad, top + rect["m_Height"] + pad))  # fmt: skip
    return mask


def _free_spot(mask: Image.Image, width: int, height: int) -> tuple[int, int] | None:
    """Çevresinde 1 piksel pay bırakan boş dikdörtgenin sol üst köşesi."""
    w, h = width + 2, height + 2
    for y in range(0, mask.height - h + 1, 2):
        x = 0
        while x <= mask.width - w:
            box = mask.crop((x, y, x + w, y + h)).getbbox()
            if box is None:
                return x + 1, y + 1
            x += box[2]
    return None


def _subtract(free: list[dict], used: dict) -> list[dict]:
    """TMP'nin boş dikdörtgen listesinden kullanılan alanı çıkarır."""
    out = []
    ux, uy, uw, uh = (used[k] for k in ("m_X", "m_Y", "m_Width", "m_Height"))
    for rect in free:
        x, y, w, h = (rect[k] for k in ("m_X", "m_Y", "m_Width", "m_Height"))
        if ux >= x + w or ux + uw <= x or uy >= y + h or uy + uh <= y:
            out.append(rect)
            continue
        for nx, ny, nw, nh in (
            (x, y, ux - x, h), (ux + uw, y, x + w - ux - uw, h),
            (x, y, w, uy - y), (x, uy + uh, w, y + h - uy - uh),
        ):  # fmt: skip
            if nw > 0 and nh > 0:
                out.append({"m_X": nx, "m_Y": ny, "m_Width": nw, "m_Height": nh})
    return out


class _Atlas:
    def __init__(self, obj, files):
        if obj is None or obj.type.name != "Texture2D" or obj.assets_file not in files:
            raise FormatError("Atlas dokusu bulunamadı ya da başka dosyada")
        self.obj, self.tree = obj, obj.parse_as_dict()
        self.key = next((k for k in self.tree if k.replace(" ", "_") == "image_data"), None)
        width, height = self.tree["m_Width"], self.tree["m_Height"]
        if (self.tree["m_TextureFormat"] != _ALPHA8 or self.key is None or self.tree.get("m_MipCount", 1) > 1
                or self.tree.get("m_PlatformBlob")):  # fmt: skip
            raise FormatError("Atlas dokusu desteklenen biçimde değil")
        if obj.save_typetree(self.tree) != _raw(obj):
            raise FormatError("Atlas dokusu aynen geri yazılamıyor")
        data = bytes(self.tree[self.key])
        stream = self.tree.get("m_StreamData")
        if not data and stream and stream.get("path"):
            data = bytes(obj.parse_as_object().get_image_data())
        if len(data) != width * height:
            raise FormatError("Atlas pikselleri okunamadı")
        # Unity satırları alttan üste tutar.
        self.image = Image.frombytes("L", (width, height), data).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        self.changed = False

    def save(self) -> bytes:
        """Pikselleri dosyanın içine gömer."""
        data = self.image.transpose(Image.Transpose.FLIP_TOP_BOTTOM).tobytes()
        self.tree[self.key] = data
        self.tree["m_CompleteImageSize"] = len(data)
        if self.tree.get("m_StreamData"):
            self.tree["m_StreamData"].update(path="", offset=0, size=0)
        self.obj.save_typetree(self.tree)
        return data


def _add_glyphs(obj, tree, files, lacks: str) -> list[_Atlas]:
    """tree'ye ve atlaslara eksik harfleri ekler; tree yerinde değişir."""
    if "m_CharacterTable" not in tree or "m_GlyphTable" not in tree or not tree.get("m_AtlasTextures"):
        raise FormatError("Eski TextMeshPro biçimi desteklenmiyor")
    atlases = [_Atlas(_deref(obj, p), files) for p in tree["m_AtlasTextures"] if p["m_PathID"]]
    if not atlases:
        raise FormatError("Atlas dokusu yok")
    maker = _Maker(tree, [a.image.copy() for a in atlases])
    letters = [(c, *maker.letter(c)) for c in lacks]  # biri türetilemiyorsa hiçbiri eklenmez
    pad = maker.pad
    masks = [_occupied(a.image, tree["m_GlyphTable"], i, pad) for i, a in enumerate(atlases)]
    index = max(g["m_Index"] for g in tree["m_GlyphTable"])
    for char, part, base in letters:
        width, height = part.image.size
        first = base.get("m_AtlasIndex", 0)
        for number in [first, *(n for n in range(len(atlases)) if n != first)]:
            spot = _free_spot(masks[number], width, height)
            if spot:
                break
        else:
            raise FormatError("Atlasta boş yer yok")
        atlas, (x, y) = atlases[number], spot
        atlas.image.paste(part.image, (x, y))
        atlas.changed = True
        masks[number].paste(255, (x, y, x + width, y + height))
        bottom = atlas.image.height - (y + height)
        index += 1
        glyph = copy.deepcopy(base)
        glyph["m_Index"] = index
        glyph["m_GlyphRect"].update(m_X=x + pad, m_Y=bottom + pad, m_Width=part.w, m_Height=part.h)
        metrics = glyph["m_Metrics"]
        metrics.update(m_Width=part.w, m_Height=part.h, m_HorizontalBearingX=part.x, m_HorizontalBearingY=part.top)
        if "m_AtlasIndex" in glyph:
            glyph["m_AtlasIndex"] = number
        tree["m_GlyphTable"].append(glyph)
        entry = copy.deepcopy(maker.chars[ord(BASES[char])])
        entry.update(m_Unicode=ord(char), m_GlyphIndex=index)
        tree["m_CharacterTable"].append(entry)
        if number == 0:  # dinamik varlıkta TMP'nin yerleştiricisi aynı yere yazmasın
            box = {"m_X": x, "m_Y": bottom, "m_Width": width, "m_Height": height}
            if tree.get("m_UsedGlyphRects"):
                tree["m_UsedGlyphRects"].append(box)
            if tree.get("m_FreeGlyphRects"):
                tree["m_FreeGlyphRects"] = _subtract(tree["m_FreeGlyphRects"], box)
    return [a for a in atlases if a.changed]


# --- uygulama ve denetim ---------------------------------------------------


def _raw(obj) -> bytes:
    return bytes(obj.get_raw_data())


def _snapshot(files, skip: set) -> dict:
    return {(a.name, i): _raw(o) for a in files for i, o in a.objects.items() if (a.name, i) not in skip}


def _find(files, key):
    for asset in files:
        if asset.name == key[0] and key[1] in asset.objects:
            return asset.objects[key[1]]
    raise FormatError("Yazı tipi nesnesi bulunamadı")


def _apply(data: bytes, path: str, key: tuple[str, int], kind: str) -> bytes:
    with unity._opened(data, path) as (_env, main, files):
        obj = _find(files, key)
        tree = obj.parse_as_dict()
        raw = _raw(obj)
        if obj.save_typetree(tree) != raw:
            raise FormatError("Yazı tipi nesnesi aynen geri yazılamıyor")
        obj.set_raw_data(raw)
        atlases: list[_Atlas] = []
        if kind == "font":
            font = _bytes(tree["m_FontData"])
            if not lacking(font):
                return data
            if tree.get("m_CharacterRects"):
                raise FormatError("Sabit (dinamik olmayan) yazı tipine harf eklenemiyor")
            new = extend(font)
            old = tree["m_FontData"]
            if isinstance(old, str):
                tree["m_FontData"] = new.decode("utf-8", "surrogateescape")
            elif isinstance(old, list):
                signed = any(v < 0 for v in old)
                tree["m_FontData"] = [v - 256 if signed and v > 127 else v for v in new]
            else:
                tree["m_FontData"] = new
        else:
            lacks = _tmp_lacks(obj, tree)
            if not lacks:
                return data
            before = copy.deepcopy(tree)
            atlases = _add_glyphs(obj, tree, files, lacks)
        changed = {key} | {(a.obj.assets_file.name, a.obj.path_id) for a in atlases}
        others = _snapshot(files, changed)
        obj.save_typetree(tree)
        pixels = {(a.obj.assets_file.name, a.obj.path_id): a.save() for a in atlases}
        out = unity._save(main, files)
    if out is None:
        raise FormatError("Yazı tipi yazılamadı")

    # Yeniden açıp denetle: istenen değişti, gerisi aynı.
    with unity._opened(out, path) as (_env, _main, files):
        if _snapshot(files, changed) != others:
            raise FormatError("Yazı tipi denetimi: başka nesne değişti")
        saved = _find(files, key).parse_as_dict()
        if kind == "font":
            if _bytes(saved["m_FontData"]) != new or {k: v for k, v in saved.items() if k != "m_FontData"} != {
                    k: v for k, v in tree.items() if k != "m_FontData"}:  # fmt: skip
                raise FormatError("Yazı tipi denetimi geçilemedi")
        else:
            _check_tmp(before, saved, lacks)
            for atlas_key, want in pixels.items():
                if _Atlas(_find(files, atlas_key), files).image.transpose(
                        Image.Transpose.FLIP_TOP_BOTTOM).tobytes() != want:  # fmt: skip
                    raise FormatError("Atlas denetimi geçilemedi")
    return out


def _check_tmp(before: dict, saved: dict, lacks: str) -> None:
    grown = ("m_GlyphTable", "m_CharacterTable")
    moved = (*grown, "m_UsedGlyphRects", "m_FreeGlyphRects")
    same = all(saved.get(k) == v for k, v in before.items() if k not in moved)
    kept = all(saved[k][: len(before[k])] == before[k] for k in grown)
    if not (same and kept and {ord(c) for c in lacks} <= _codes(saved)):
        raise FormatError("Yazı tipi denetimi geçilemedi")


# --- ortak arayüz ----------------------------------------------------------


@dataclass
class _Found:
    rel: str
    key: tuple[str, int]
    kind: str
    name: str
    lacks: str


def _scan(rel: str, data: bytes, path: str, settings: set[int]) -> tuple[list[_Found], int]:
    """(eksik harfli yazı tipleri, oyunun kendi TMP varlığı sayısı)."""
    found, own, seen = [], 0, {}
    with unity._opened(data, path) as (_env, _main, files):
        for asset in files:
            for obj in list(asset.objects.values()):
                kind = _kind(obj, seen)
                if kind is None:
                    continue
                try:
                    tree = obj.parse_as_dict()
                    if kind == "settings":
                        for pointer in tree["m_fallbackFontAssets"]:
                            other = _deref(obj, pointer)
                            if other is not None:
                                settings |= _covered(other, other.parse_as_dict(), set())
                        continue
                    name = str(tree.get("m_Name") or "")
                    if kind == "font":
                        font = _bytes(tree.get("m_FontData") or b"")
                        if font:
                            lacks = lacking(font)
                        else:  # sabit bitmap yazı tipi
                            lacks = missing({c.get("index") for c in tree.get("m_CharacterRects") or []})
                    else:
                        lacks = _tmp_lacks(obj, tree)
                        own += not name.startswith(_DEFAULT_ASSET)
                except Exception:  # okunamayan nesne: güvenle bir şey söylenemez
                    continue
                if lacks:
                    found.append(_Found(rel, (asset.name, obj.path_id), kind, name, lacks))
    return found, own


def fixes(game: Path, read: Callable[[str], bytes | None]) -> Iterator[FontFix]:
    game = Path(game)
    found: list[_Found] = []
    settings: set[int] = set()
    own = 0
    for folder, dirs, files in os.walk(game):
        dirs.sort()
        for file in sorted(files):
            if not UNITY_FILE.match(file):
                continue
            path = Path(folder, file)
            rel = str(PurePosixPath(path.relative_to(game).as_posix()))
            try:
                if path.stat().st_size > _MAX_FILE:
                    continue
                data = read(rel)
                if data is None:
                    continue
                here, count = _scan(rel, data, str(path), settings)
            except (OSError, FormatError):
                continue
            found += here
            own += count

    for item in found:
        lacks = item.lacks
        if item.kind == "tmp":
            lacks = "".join(c for c in lacks if ord(c) not in settings)
        if not lacks:
            continue
        path = str(game / item.rel)

        def apply(data: bytes, item=item, path=path) -> bytes:
            try:
                return _apply(data, path, item.key, item.kind)
            except FormatError:
                raise
            except Exception as e:  # güvenilmez veri
                raise FormatError(f"Unity yazı tipine harf eklenemedi: {e}") from e

        if item.kind == "tmp" and own and item.name.startswith(_DEFAULT_ASSET):
            try:
                apply(read(item.rel))
            except FormatError:
                continue
        yield FontFix(item.rel, lacks, apply)
