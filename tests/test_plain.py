from trcraft.formats import plain


def test_font_alphabet_is_never_translated():
    assert not plain.looks_translatable(" AaBbCcDdEeFfGgHhIiJjKkLlMmNnOoPpQqRrSs+#*:0123456789ÀÂÄ")
    assert not plain.looks_translatable("▲▶◀▼_◧◨◩◪_◐◑◒◓_◰◱◲◳_☃_◆◉◇_ΦδΨ")
    assert plain.looks_translatable("The quick brown fox jumps over the lazy dog")
