"""Sentetik Unity Font / TextMeshPro nesneleri üzerinden yazı tipi testleri."""

import io

import pytest
import UnityPy
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from PIL import Image
from test_unity import bundle, serialized
from UnityPy.helpers.Tpk import get_typetree_node

from trcraft.formats import renpyfont, unityfont
from trcraft.model import FormatError

PAD, STEP = 4, 25.0
FLIP = Image.Transpose.FLIP_TOP_BOTTOM


def ttf_bytes(chars):
    names = {ord(c): f"g{ord(c)}" for c in chars}
    order = [".notdef", *names.values()]
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((0, 500))
    pen.lineTo((400, 0))
    pen.closePath()
    glyph = pen.glyph()
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap(names)
    fb.setupGlyf({n: glyph for n in order})
    fb.setupHorizontalMetrics({n: (500, 0) for n in order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "T", "styleName": "R"})
    fb.setupOS2()
    fb.setupPost()
    out = io.BytesIO()
    fb.save(out)
    return out.getvalue()


PLAIN = "AEacegiosuCGIOSUçÇöÖüÜ."
FULL = PLAIN + "ğĞıİşŞ"


@pytest.fixture
def fake_extend(monkeypatch):
    full = ttf_bytes(FULL)
    monkeypatch.setattr(unityfont, "extend", lambda data: full)
    return full


def blank(node):
    kind = node.m_Type
    if kind == "string":
        return ""
    if kind in ("vector", "map"):
        return []
    if kind == "TypelessData":
        return b""
    if node.m_Children:
        return {c.m_Name: blank(c) for c in node.m_Children}
    return 0.0 if kind == "float" else 0


FONT = get_typetree_node(128, (2019, 4, 0, 1))
TEXTURE = get_typetree_node(28, (2019, 4, 0, 1))


def font_object(path_id, data, rects=()):
    value = blank(FONT)
    value.update(m_Name="F", m_FontData=list(data), m_CharacterRects=list(rects))
    return (path_id, 128, FONT, value)


# --- SDF atlas ---


def lines(*polylines, thick=3.0):
    return unityfont._compose([unityfont._draw(p, thick, PAD, STEP) for p in polylines], PAD)


def shapes():
    """harf -> parça; küçük harf yüksekliği 14, büyük 20."""
    ring = lambda h: lines([(1, 0), (1, h), (11, h), (11, 0), (1, 0)])
    hook = lambda h: lines([(11, h), (1, h), (1, 0), (11, 0)])
    bar = lambda h: lines([(2, 0), (2, h)])
    dot = lambda y: lines([(2, y), (2.1, y)], thick=3.5)
    out = {"A": lines([(1, 0), (6, 20), (11, 0)]), "E": hook(20), "a": ring(14), "e": ring(14), "I": bar(20), ".": dot(1)}
    out["i"] = unityfont._compose([bar(12), dot(19)], PAD)
    for char in "cgosu":
        out[char] = hook(14) if char in "cs" else ring(14)
    for char in "CGOSU":
        out[char] = hook(20) if char in "CS" else ring(20)
    for with_tail, plain in (("ç", "c"), ("Ç", "C")):
        out[with_tail] = unityfont._compose([out[plain], lines([(6, 0), (6, -3), (8, -5), (4, -6)], thick=2)], PAD)
    for with_dots, plain in (("ö", "o"), ("Ö", "O"), ("ü", "u"), ("Ü", "U")):
        h = out[plain].top
        out[with_dots] = unityfont._compose([out[plain], dot(h + 4), dot(h + 4).moved(9, h + 3)], PAD)
    return out


def atlas(chars, size=256):
    """(üstten aşağı görüntü, glyph tablosu, karakter tablosu)"""
    image, glyphs, table = Image.new("L", (size, size)), [], []
    x = y = row = 0
    every = shapes()
    for index, char in enumerate(chars, 1):
        part = every[char]
        w, h = part.image.size
        if x + w > size:
            x, y, row = 0, y + row, 0
        image.paste(part.image, (x, y))
        rect = {"m_X": x + PAD, "m_Y": size - (y + PAD) - part.h, "m_Width": part.w, "m_Height": part.h}
        metrics = {"m_Width": float(part.w), "m_Height": float(part.h), "m_HorizontalBearingX": float(part.x),
                   "m_HorizontalBearingY": float(part.top), "m_HorizontalAdvance": float(part.w + 2)}  # fmt: skip
        glyphs.append({"m_Index": index, "m_Metrics": metrics, "m_GlyphRect": rect, "m_AtlasIndex": 0})
        table.append({"m_ElementType": 1, "m_Unicode": ord(char), "m_GlyphIndex": index, "m_Scale": 1.0})
        x, row = x + w, max(row, h)
    return image, glyphs, table


PPTR = {"m_FileID": int, "m_PathID": int}
RECT = {"m_X": int, "m_Y": int, "m_Width": int, "m_Height": int}
METRICS = {k: float for k in ("m_Width", "m_Height", "m_HorizontalBearingX", "m_HorizontalBearingY", "m_HorizontalAdvance")}
TMP = {
    "m_Name": str,
    "m_AtlasPopulationMode": int,
    "m_SourceFontFile": PPTR,
    "m_GlyphTable": [{"m_Index": int, "m_Metrics": METRICS, "m_GlyphRect": RECT, "m_AtlasIndex": int}],
    "m_CharacterTable": [{"m_ElementType": int, "m_Unicode": int, "m_GlyphIndex": int, "m_Scale": float}],
    "m_AtlasTextures": [PPTR],
    "m_AtlasPadding": int,
    "m_UsedGlyphRects": [RECT],
    "m_FreeGlyphRects": [RECT],
    "m_FallbackFontAssetTable": [PPTR],
}


def pptr(path_id):
    return {"m_FileID": 0, "m_PathID": path_id}


def texture(path_id, image, stream=None):
    data = image.transpose(FLIP).tobytes()
    value = blank(TEXTURE)
    value.update(m_Name="atlas", m_Width=image.width, m_Height=image.height, m_TextureFormat=1, m_MipCount=1,
                 m_ImageCount=1, m_TextureDimension=2, m_CompleteImageSize=len(data))  # fmt: skip
    value["image data"] = b"" if stream else data
    if stream:
        value["m_StreamData"] = {"offset": 0, "size": len(data), "path": stream}
    return (path_id, 28, TEXTURE, value)


def tmp(path_id, chars, texture_id, size=256, name="Game SDF", mode=0, source=0, fallback=()):
    image, glyphs, table = atlas(chars, size)
    value = {
        "m_Name": name, "m_AtlasPopulationMode": mode, "m_SourceFontFile": pptr(source), "m_GlyphTable": glyphs,
        "m_CharacterTable": table, "m_AtlasTextures": [pptr(texture_id)], "m_AtlasPadding": PAD,
        "m_UsedGlyphRects": [], "m_FreeGlyphRects": [{"m_X": 0, "m_Y": 0, "m_Width": size, "m_Height": size}],
        "m_FallbackFontAssetTable": [pptr(i) for i in fallback],
    }  # fmt: skip
    return (path_id, 114, TMP, value), image


def game(tmp_path, data, name="resources.assets"):
    folder = tmp_path / "Game_Data"
    folder.mkdir(exist_ok=True)
    (folder / name).write_bytes(data)

    def read(rel):
        path = tmp_path / rel
        return path.read_bytes() if path.is_file() else None

    return list(unityfont.fixes(tmp_path, read))


def trees(data):
    out = {}
    for obj in list(UnityPy.load(data).objects):
        out[obj.path_id] = obj.parse_as_dict()
    return out


def inside(image, rect):
    top = image.height - rect["m_Y"] - rect["m_Height"]
    return image.crop((rect["m_X"], top, rect["m_X"] + rect["m_Width"], top + rect["m_Height"])).point(
        lambda v: 255 if v >= 128 else 0
    )


def check_atlas(before, out, asset_id=1, texture_id=2):
    tree, tex = trees(out)[asset_id], trees(out)[texture_id]
    after = Image.frombytes("L", before.size, bytes(tex["image data"])).transpose(FLIP)
    chars = {c["m_Unicode"]: c["m_GlyphIndex"] for c in tree["m_CharacterTable"]}
    glyphs = {g["m_Index"]: g for g in tree["m_GlyphTable"]}
    assert {ord(c) for c in FULL} <= set(chars)
    # eski pikseller aynı: yalnız boş (0) yerler doldu
    assert all(a == b for a, b in zip(before.tobytes(), after.tobytes(), strict=True) if a)
    get = lambda c: glyphs[chars[ord(c)]]
    rows = lambda c: [bool(inside(after, get(c)["m_GlyphRect"]).crop((0, r, get(c)["m_GlyphRect"]["m_Width"], r + 1)).getbbox())
                      for r in range(get(c)["m_GlyphRect"]["m_Height"])]  # fmt: skip
    runs = lambda c: sum(v and not (i and rows(c)[i - 1]) for i, v in enumerate(rows(c)))
    assert runs("i") == 2 and runs("ı") == 1 and runs("İ") == 2 and runs("ğ") == 2
    top = lambda c: get(c)["m_Metrics"]["m_HorizontalBearingY"]
    bottom = lambda c: top(c) - get(c)["m_Metrics"]["m_Height"]
    assert top("ı") < top("i") and top("İ") > top("I") and top("ğ") > top("g") and top("Ğ") > top("G")
    assert bottom("ş") < bottom("s") - 2 and bottom("Ş") < bottom("S") - 2
    assert get("ğ")["m_Metrics"]["m_HorizontalAdvance"] == get("g")["m_Metrics"]["m_HorizontalAdvance"]
    rects = [g["m_GlyphRect"] for g in tree["m_GlyphTable"]]
    for i, a in enumerate(rects):
        for b in rects[i + 1 :]:
            assert (a["m_X"] + a["m_Width"] <= b["m_X"] or b["m_X"] + b["m_Width"] <= a["m_X"]
                    or a["m_Y"] + a["m_Height"] <= b["m_Y"] or b["m_Y"] + b["m_Height"] <= a["m_Y"])  # fmt: skip
    return tree, after


def test_static_tmp_gets_letters(tmp_path):
    asset, image = tmp(1, PLAIN, 2)
    other = (3, 114, {"m_Name": str, "title": str}, {"m_Name": "x", "title": "Do not touch"})
    data = serialized([asset, texture(2, image), other])
    (fix,) = game(tmp_path, data)
    assert fix.rel == "Game_Data/resources.assets" and set(fix.lacks) == set("ğĞıİşŞ")
    out = fix.apply(data)
    tree, _after = check_atlas(image, out)
    assert tree["m_GlyphTable"][: len(PLAIN)] == asset[3]["m_GlyphTable"]
    assert len(tree["m_UsedGlyphRects"]) == 0 and len(tree["m_FreeGlyphRects"]) > 1
    assert fix.apply(out) == out  # ikinci kez iş yok
    assert game(tmp_path, out) == []


def test_tmp_bundle_with_streamed_atlas_is_embedded(tmp_path):
    asset, image = tmp(1, PLAIN, 2)
    raw = image.transpose(FLIP).tobytes()
    data = bundle({"CAB-a": serialized([asset, texture(2, image, "archive:/CAB-a/CAB-a.resS")]), "CAB-a.resS": raw}, 2)
    (fix,) = game(tmp_path, data, "fonts.bundle")
    out = fix.apply(data)
    _tree, _after = check_atlas(image, out)
    assert trees(out)[2]["m_StreamData"] == {"offset": 0, "size": 0, "path": ""}


def test_full_atlas_fails_and_leaves_file(tmp_path):
    asset, image = tmp(1, PLAIN, 2)
    image.paste(1, (0, 0, *image.size), image.point(lambda v: 0 if v else 255))
    data = serialized([asset, texture(2, image)])
    (fix,) = game(tmp_path, data)
    with pytest.raises(FormatError, match="boş yer"):
        fix.apply(data)


def test_fallback_and_dynamic_are_not_missing(tmp_path):
    asset, image = tmp(1, PLAIN, 2, fallback=[3])
    source = font_object(5, ttf_bytes(FULL))
    dynamic, dynamic_image = tmp(3, PLAIN, 4, mode=1, source=5)
    data = serialized([asset, texture(2, image), dynamic, texture(4, dynamic_image), source])
    assert game(tmp_path, data) == []


def test_default_asset_does_not_force_plain(tmp_path):
    liberation, image = tmp(1, PLAIN, 2, name="LiberationSans SDF")
    image.paste(1, (0, 0, *image.size), image.point(lambda v: 0 if v else 255))  # harf eklenemez
    own, own_image = tmp(3, PLAIN, 4)
    data = serialized([liberation, texture(2, image), own, texture(4, own_image)])
    (fix,) = game(tmp_path, data)
    check_atlas(own_image, fix.apply(data), 3, 4)
    # tek yazı tipi oysa eksik bildirilir
    alone = serialized([liberation, texture(2, image)])
    assert len(game(tmp_path, alone)) == 1


def test_font_data_is_extended(tmp_path, fake_extend):
    data = serialized([font_object(1, ttf_bytes(PLAIN)), font_object(2, ttf_bytes(FULL)), font_object(3, ttf_bytes("123"))])
    (fix,) = game(tmp_path, data)
    assert set(fix.lacks) == set("ğĞıİşŞ")
    out = fix.apply(data)
    after = trees(out)
    assert unityfont._bytes(after[1]["m_FontData"]) == fake_extend
    assert {k: v for k, v in after[2].items()} == trees(data)[2]
    assert fix.apply(out) == out


def test_static_bitmap_font_is_left_alone(tmp_path, fake_extend):
    rect = blank(FONT.m_Children[[c.m_Name for c in FONT.m_Children].index("m_CharacterRects")].m_Children[0].m_Children[1])
    data = serialized([font_object(1, ttf_bytes(PLAIN), [rect])])
    (fix,) = game(tmp_path, data)
    with pytest.raises(FormatError):
        fix.apply(data)


def test_broken_input(tmp_path):
    assert game(tmp_path, b"not unity") == []
    assert renpyfont.missing({ord("A")}) == ""  # E yok: simge yazı tipi
    with pytest.raises(FormatError):
        renpyfont.lacking(b"garbage")
