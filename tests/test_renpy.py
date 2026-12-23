import os
import pickle
import struct
import sys
import textwrap
import types
import zlib

import pytest

from trcraft.formats import renpy
from trcraft.model import FormatError


class Node:
    def __init__(self, **kw):
        self.__dict__.update(kw)

    def __getstate__(self):
        return (None, self.__dict__)  # Ren'Py düğümleri __slots__ durumuyla yazılır

    def __setstate__(self, state):
        self.__dict__.update(state[1])


class PyExpr(str):
    def __new__(cls, s, filename="x", line=1):
        self = super().__new__(cls, s)
        self.filename, self.linenumber = filename, line
        return self

    def __getnewargs__(self):
        return str(self), self.filename, self.linenumber


class RevertableList(list):
    pass


@pytest.fixture
def ast_mod(monkeypatch):
    mod = types.ModuleType("renpy.ast")
    names = ["Say", "Menu", "Init", "Python", "Translate", "Label"]
    for cls in [PyExpr, RevertableList] + [type(n, (Node,), {}) for n in names]:
        monkeypatch.setattr(cls, "__module__", "renpy.ast")
        setattr(mod, cls.__name__, cls)
    monkeypatch.setitem(sys.modules, "renpy", types.ModuleType("renpy"))
    monkeypatch.setitem(sys.modules, "renpy.ast", mod)
    return mod


def script(m, say="Hello [name]!"):
    return (
        {"version": 1},
        [
            m.Label(
                block=RevertableList(
                    [
                        m.Say(who="e", what=say),
                        m.Menu(items=[("Where to?", "True", None), ("Go home", PyExpr("True"), [m.Say(who=None, what="Bye.")])]),
                        m.Python(code=(1, PyExpr("e = Character(_('Eileen'))"), ("x", 1), "exec")),
                        m.Translate(language="french", block=[m.Say(who="e", what="Bonjour")]),
                        m.Translate(language=None, block=[m.Say(who="e", what="Original line")]),
                    ]
                )
            )
        ],
    )


EXPECTED = ["Hello [name]!", "Where to?", "Go home", "Bye.", "Eileen", "Original line"]


def rpyc(obj, rpc2=True):
    body = zlib.compress(pickle.dumps(obj, 2))
    if not rpc2:
        return body
    start = 10 + 24
    return b"RENPY RPC2" + struct.pack("<III", 1, start, len(body)) + bytes(12) + body


def rpa(files, version=3):
    key = 0x42424242 if version == 3 else 0
    header = 34 if version == 3 else 25
    data, index = bytearray(), {}
    for name, content in files.items():
        prefix = content[:2]
        index[name] = [((header + len(data)) ^ key, len(content) ^ key, prefix)]
        data += content[2:]
    offset = header + len(data)
    head = b"RPA-3.0 %016x %08x\n" % (offset, key) if version == 3 else b"RPA-2.0 %016x\n" % offset
    assert len(head) == header
    return head + bytes(data) + zlib.compress(pickle.dumps(index, 2))


def game(tmp_path, name, data):
    path = tmp_path / "game" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def texts(path):
    return [u.text for u in renpy.extract_path(path)]


@pytest.mark.parametrize("rpc2", [True, False])
def test_rpyc(tmp_path, ast_mod, rpc2):
    assert texts(game(tmp_path, "script.rpyc", rpyc(script(ast_mod), rpc2))) == EXPECTED


@pytest.mark.parametrize("version", [2, 3])
def test_rpa_counts_once_and_skips(tmp_path, ast_mod, version):
    files = {
        "script.rpyc": rpyc(script(ast_mod)),
        "script.rpy": b'label a:\n    "Only in source"\n',
        "extra.rpy": b'label b:\n    e "From  source\\n100\\% \\"ok\\""\n',
        "tl/french/deep/er/script.rpy": b'label c:\n    "Salut"\n',
        "renpy/common/00x.rpy": b'label d:\n    "Engine text"\n',
        "img.png": b"\x89PNG....",
    }
    got = texts(game(tmp_path, "archive.rpa", rpa(files, version)))
    assert sorted(got) == sorted(EXPECTED + ['From source\n100%% "ok"'])


def test_rpy_source(tmp_path, ast_mod):
    source = (
        'define e = Character(_("Eileen"))\n'
        "label start:\n"
        '    scene bg "park.png"\n'
        '    e happy "Hi there." with dissolve\n'
        "    menu:\n"
        '        "Pick one"\n'
        '        "Stay" if True:\n'
        '            textbutton _(\'Save game\') action Save()\n'
    )
    path = game(tmp_path, "a.rpy", source.encode())
    assert sorted(texts(path)) == sorted(["Eileen", "Hi there.", "Pick one", "Stay", "Save game"])
    game(tmp_path, "a.rpyc", rpyc(script(ast_mod)))
    assert texts(path) == []  # aynı betik .rpyc üzerinden sayılır


def test_skipped_folders(tmp_path):
    assert texts(game(tmp_path, "tl/de/x.rpy", b'label a:\n    "Hallo"\n')) == []


class Evil:
    def __init__(self, target):
        self.target = target

    def __reduce__(self):
        return os.system, (f"touch {self.target}",)


def test_pickle_runs_nothing(tmp_path):
    mark = tmp_path / "owned"
    renpy.extract_path(game(tmp_path, "evil.rpyc", rpyc(({}, [Evil(mark)]))))
    bad = b"RPA-3.0 %016x %08x\n" % (34, 0) + zlib.compress(pickle.dumps({"a.rpy": Evil(mark)}, 2))
    with pytest.raises(FormatError):
        renpy.extract_path(game(tmp_path, "evil.rpa", bad))
    assert not mark.exists()


@pytest.mark.parametrize(
    "name,data",
    [("a.rpa", b"ALT-1.0 zz\n"), ("a.rpa", b""), ("a.rpyc", b"garbage"), ("a.rpyc", b"RENPY RPC2"), ("a.txt", b"x")],
)
def test_bad_files(tmp_path, name, data):
    with pytest.raises(FormatError):
        renpy.extract_path(game(tmp_path, name, data))


def test_sidecar():
    a, b = renpy.sidecar("game/archive.rpa"), renpy.sidecar("game/script.rpyc")
    assert a != b and a.startswith("game/zz_trcraft_") and a.endswith(".rpy") and len(a) == len("game/zz_trcraft_12345678.rpy")


def run(content, config, filename="unknown"):
    head, code = content.decode("utf-8").split("init 999 python:\n")
    fake = types.SimpleNamespace(get_filename_line=lambda: (filename, 1))
    exec(compile(textwrap.dedent(code), "sidecar", "exec"), {"config": config, "renpy": fake})


def make_sidecar(tmp_path, name, source, translate):
    path = game(tmp_path, name, source)
    return renpy.apply_path(path, {u.id: translate[u.text] for u in renpy.extract_path(path) if u.text in translate})


def test_apply_runs_and_chains(tmp_path):
    tr1 = {"Hello [name]!": "Merhaba [name]! çğıİöşü 😀", 'Say "no"': 'De ki "hayır"\n%%'}
    one = make_sidecar(tmp_path, "a.rpy", b'label a:\n    "Hello [name]!"\n    "Say \\"no\\""\n    "Untouched"\n', tr1)
    two = make_sidecar(tmp_path, "b.rpy", b'label b:\n    "Start"\n', {"Start": "Başla"})
    seen = []
    config = types.SimpleNamespace(
        basedir=str(tmp_path), say_menu_text_filter=lambda t: seen.append(t) or t + "*", replace_text=None
    )
    run(one, config)
    run(two, config)
    for source, want in {**tr1, "Start": "Başla", "Untouched": "Untouched"}.items():
        assert config.say_menu_text_filter(source) == want + "*"
        assert config.replace_text(source) == want
    assert len(seen) == 4  # özgün filtre her metinde bir kez çalışır


def test_orphan_rpyc_does_nothing_after_restore(tmp_path):
    content = make_sidecar(tmp_path, "a.rpy", b'label a:\n    "Start"\n', {"Start": "Başla"})
    name = renpy.sidecar("game/a.rpy")
    game(tmp_path, name.split("/")[1] + "c", b"compiled")
    for restored in (True, False):
        if not restored:
            game(tmp_path, name.split("/")[1], content)
        config = types.SimpleNamespace(basedir=str(tmp_path), say_menu_text_filter=None)
        run(content, config, name)
        assert (config.say_menu_text_filter is None) is restored
