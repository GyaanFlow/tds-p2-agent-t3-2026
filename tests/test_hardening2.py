"""Fetcher/redirect/size tests (security-critical, previously ~30% covered), .env loading, config validation."""
import os

import httpx
import pytest

from tdsagent.config import Settings, check_admin_ids, load_dotenv
from tdsagent.fetcher import download_file, fetch_text
from tdsagent.security import check_url
from tests.test_all import run

PUBLIC = lambda host, port, proto=0: [(2, 1, 6, "", ("93.184.216.34", 0))]
checker = lambda u: check_url(u, resolver=PUBLIC)


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)


def test_redirect_to_private_or_metadata_is_blocked_at_the_hop():
    hits = []

    def h(req):
        hits.append(str(req.url))
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
    out = run(fetch_text("https://public.example/x", client=client(h), checker=checker))
    assert "blocked" in out and hits == ["https://public.example/x"]          # the internal URL was never requested


def test_redirect_loop_and_size_cap_and_errors():
    loop = lambda req: httpx.Response(302, headers={"location": "https://public.example/again"})
    assert "too many redirects" in run(fetch_text("https://public.example/", client=client(loop), checker=checker))
    big = lambda req: httpx.Response(200, content=b"x" * 5_000_000)
    out = run(fetch_text("https://public.example/", client=client(big), checker=checker, max_bytes=1000))
    assert out.startswith("[HTTP 200]") and len(out) < 1100
    def boom(req): raise httpx.ConnectError("no route")
    assert "fetch error" in run(fetch_text("https://public.example/", client=client(boom), checker=checker))
    for bad in ("file:///etc/passwd", "http://127.0.0.1:8080/", "http://[::1]/", "ftp://x.example/a"):
        assert "blocked" in run(fetch_text(bad, client=client(big), checker=checker if "x.example" in bad else check_url))


def test_download_saves_caps_and_blocks(tmp_path):
    ok = lambda req: httpx.Response(200, content=b"a,b\n1,2\n")
    dest = tmp_path / "d.csv"
    run(download_file("https://public.example/d.csv", str(dest), client=client(ok), checker=checker))
    assert dest.read_bytes() == b"a,b\n1,2\n"
    big = lambda req: httpx.Response(200, content=b"x" * 3000)
    out = run(download_file("https://public.example/b", str(tmp_path / "b"), client=client(big), checker=checker, max_bytes=1000))
    assert "aborted" in out and not (tmp_path / "b").exists()
    assert "blocked" in run(download_file("http://10.0.0.1/x", str(tmp_path / "c"), client=client(ok), checker=check_url))


def test_dotenv_loading(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("# comment\nexport A_ONE=1\nB_TWO=\"two words\"   # trailing\nC_THREE=3 # inline\nEMPTY=\nKEEP=fromfile\nBAD LINE\n", encoding="utf-8")
    for k in ("A_ONE", "B_TWO", "C_THREE", "EMPTY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("KEEP", "fromenv")
    assert load_dotenv(str(f)) == 3
    assert (os.environ["A_ONE"], os.environ["B_TWO"], os.environ["C_THREE"]) == ("1", "two words", "3")
    assert os.environ["KEEP"] == "fromenv" and "EMPTY" not in os.environ        # real env wins; empty values are ignored
    for k in ("A_ONE", "B_TWO", "C_THREE"):
        monkeypatch.delenv(k)
    assert load_dotenv(str(tmp_path / "missing.env")) == 0


def test_admin_ids_validation(monkeypatch):
    check_admin_ids("123, 456;789")
    with pytest.raises(ValueError, match="numeric"):
        check_admin_ids("abc")
    monkeypatch.setenv("ADMIN_IDS", "12ab")
    monkeypatch.setenv("ENV_FILE", "nonexistent.env")
    with pytest.raises(ValueError):
        Settings.from_env()
