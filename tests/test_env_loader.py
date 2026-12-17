"""The .env reader accepts the layouts people actually write (fake values only)."""
import os

from tdsagent.config import load_dotenv


def _load(tmp_path, monkeypatch, data: bytes, names):
    for n in names:
        monkeypatch.delenv(n, raising=False)
    p = tmp_path / ".env"
    p.write_bytes(data)
    load_dotenv(str(p))
    return {n: os.environ.get(n) for n in names}


def test_equals_colon_quotes_comments(tmp_path, monkeypatch):
    data = (b"T_A=123\nT_B: abcdef\nT_C = \"quoted value\"\nexport T_D=x # note\nT_E=23:00\n# T_F=no\nT_G:\n"
            b"T_H: sk-abc=def\n")
    got = _load(tmp_path, monkeypatch, data, ["T_A", "T_B", "T_C", "T_D", "T_E", "T_F", "T_G", "T_H"])
    assert got == {"T_A": "123", "T_B": "abcdef", "T_C": "quoted value", "T_D": "x", "T_E": "23:00",
                   "T_F": None, "T_G": None, "T_H": "sk-abc=def"}


def test_utf16_and_bom(tmp_path, monkeypatch):
    assert _load(tmp_path, monkeypatch, "U_A=1\r\nU_B: two\r\n".encode("utf-16"), ["U_A", "U_B"]) == {"U_A": "1", "U_B": "two"}
    assert _load(tmp_path, monkeypatch, b"\xef\xbb\xbfU_C=3\n", ["U_C"]) == {"U_C": "3"}


def test_real_environment_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("W_A", "from-env")
    p = tmp_path / ".env"; p.write_text("W_A=from-file\n")
    load_dotenv(str(p))
    assert os.environ["W_A"] == "from-env"


def test_duplicate_name_last_value_wins(tmp_path, monkeypatch):
    got = _load(tmp_path, monkeypatch, b"D_A=old-value\nD_B=1\nD_A=new-value\nD_C=keep\nD_C=\n", ["D_A", "D_B", "D_C"])
    assert got == {"D_A": "new-value", "D_B": "1", "D_C": "keep"}      # an empty later line does not erase a value
