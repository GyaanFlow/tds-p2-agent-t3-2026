"""The beginner guides must stay true: the code shown is the real code, and every block can be pasted as it is."""
import ast
import asyncio
import importlib.util
import io
import json
import os
import re
import sys
import types

import pytest

from tdsagent.config import Settings, load_dotenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*p):
    return open(os.path.join(ROOT, *p), encoding="utf-8").read()


def script():
    spec = importlib.util.spec_from_file_location("make_session", os.path.join(ROOT, "scripts", "make_session.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_guide_shows_the_real_script():
    assert read("scripts", "make_session.py").rstrip() in read("DEPLOY.md")


def test_untouched_env_example_sets_nothing_wrong(monkeypatch):
    for k in list(os.environ):
        monkeypatch.delenv(k) if re.fullmatch(r"(TG|OPENAI|ANTHROPIC|AIPIPE|GITHUB|STATUS|APP|SANDBOX)_\w+", k) else None
    before = set(os.environ)
    load_dotenv(os.path.join(ROOT, ".env.example"))
    new = {k: os.environ.pop(k) for k in set(os.environ) - before}
    assert new == {"APP_ROLE": "userbot"}


def test_blank_value_with_a_note_is_empty_not_the_note(tmp_path, monkeypatch):
    names = ["G_A", "G_B", "G_C", "G_D"]
    for n in names:
        monkeypatch.delenv(n, raising=False)
    p = tmp_path / ".env"
    p.write_text("G_A=   # get it here\nG_B=x   # note\nG_C=a#b\nG_D=#fff\n", encoding="utf-8")
    load_dotenv(str(p))
    assert [os.environ.pop(n, None) for n in names] == [None, "x", "a#b", "#fff"]


@pytest.mark.parametrize("path", [("DEPLOY.md",), ("deploy", "railway.md")])
def test_railway_block_is_plain_name_value_lines(path):
    block = re.search(r"```\n( *APP_ROLE=userbot.*?)```", read(*path), re.S)[1]
    lines = [x.strip() for x in block.strip().splitlines()]
    assert all(re.fullmatch(r"[A-Z_]+=\S+", x) for x in lines), lines
    names = {x.split("=")[0] for x in lines}
    assert {"TG_API_ID", "TG_API_HASH", "AIPIPE_TOKEN", "RAILWAY_DEPLOYMENT_OVERLAP_SECONDS"} <= names


def test_links_inside_the_guides_work():
    def slug(h):
        h = re.sub(r"[^\w\- ]", "", h.strip().lower())
        return h.replace(" ", "-")
    for path in (("DEPLOY.md",), ("README.md",), ("RUNBOOK.md",), ("deploy", "railway.md")):
        for target in re.findall(r"\]\(([^)\s]+)\)", read(*path)):
            if target.startswith("http"):
                continue
            f, _, anchor = target.partition("#")
            full = os.path.normpath(os.path.join(ROOT, *path[:-1], f)) if f else os.path.join(ROOT, *path)
            assert os.path.exists(full), (path, target)
            if anchor:
                heads = re.findall(r"^#+ (.+)$", open(full, encoding="utf-8").read(), re.M)
                assert anchor in [slug(h) for h in heads], (path, target)


def test_pasted_session_string_is_forgiven(monkeypatch):
    monkeypatch.setenv("TG_SESSION_STRING", ' "1Abc\nDef=" ')
    assert Settings.from_env().tg_session_string == "1AbcDef="


def _fake(monkeypatch, mod, error=None):
    state = {"copied": [], "disconnected": False}

    class Client:
        def __init__(self, session, api_id, api_hash):
            asyncio.get_running_loop()                       # works on Python 3.14+, which makes no loop by itself
            self.session = type("S", (), {"save": lambda s: "SECRET-STRING"})()

        async def start(self, phone, code_callback, password):
            assert phone == "+910000000000"
            if error:
                raise error
            code_callback()

        async def disconnect(self):
            state["disconnected"] = True
    monkeypatch.setattr(mod, "TelegramClient", Client)
    monkeypatch.setattr(mod, "copy", lambda t: state["copied"].append(t) or True)
    monkeypatch.setattr(sys, "stdin", io.StringIO("abc\n12345\n" + "a" * 32 + "\n0000\n+91 0000000000\n99999\n\n"))
    return state


def test_script_copies_the_string_never_prints_it_then_clears(monkeypatch, capsys):
    mod = script()
    state = _fake(monkeypatch, mod)
    mod.main()
    out = capsys.readouterr().out
    assert state["copied"] == ["SECRET-STRING", " "] and state["disconnected"]
    assert "SECRET-STRING" not in out and "DONE" in out and out.count("does not look right") == 2
    out.encode("ascii")                                      # old Windows consoles cannot print anything else


def test_script_explains_a_wrong_api_id(monkeypatch):
    mod = script()
    state = _fake(monkeypatch, mod, mod.errors.ApiIdInvalidError(request=None))
    with pytest.raises(SystemExit) as e:
        mod.main()
    assert "do not belong together" in str(e.value) and state["disconnected"] and not state["copied"]


def cell():
    nb = json.loads(read("notebooks", "make_session.ipynb"))
    assert nb["metadata"]["colab"]["private_outputs"] is True            # Colab must never save the string
    assert all(not c.get("outputs") for c in nb["cells"])
    return "".join(nb["cells"][1]["source"])


def test_guide_shows_the_real_colab_code_and_link():
    assert cell() in read("DEPLOY.md")
    for p in (("README.md",), ("DEPLOY.md",), ("deploy", "railway.md")):
        assert "/blob/main/notebooks/make_session.ipynb" in read(*p)


@pytest.mark.parametrize("wrong_id", [False, True])
def test_colab_cell_runs(monkeypatch, capsys, wrong_id):
    """Runs the notebook's real code with a fake Telegram and a fake Colab."""
    mod = script()
    state = _fake(monkeypatch, mod, mod.errors.ApiIdInvalidError(request=None) if wrong_id else None)
    shown, done = [], []
    disp = types.ModuleType("IPython.display")
    disp.HTML, disp.display, disp.clear_output = str, shown.append, lambda: done.append("clear")
    colab = types.ModuleType("google.colab")
    colab.runtime = types.SimpleNamespace(unassign=lambda: done.append("unassign"))
    for name, m in {"IPython": types.ModuleType("IPython"), "IPython.display": disp, "google.colab": colab}.items():
        monkeypatch.setitem(sys.modules, name, m)
    monkeypatch.setattr("telethon.TelegramClient", mod.TelegramClient)
    code = compile(cell().replace("%pip", "#"), "cell", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    ns = {}
    asyncio.run(types.FunctionType(code, ns)())
    out = capsys.readouterr().out
    assert state["disconnected"] and "SECRET-STRING" not in out
    if wrong_id:
        assert "do not belong together" in out and not shown and not done
    else:
        assert "SECRET-STRING" in shown[0] and done == ["clear", "clear", "unassign"] and "text" not in ns
