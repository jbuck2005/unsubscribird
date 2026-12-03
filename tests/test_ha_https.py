"""Clips from a Home Assistant that only answers HTTPS, or on another address, possibly with its own CA."""
import http.server
import shutil
import ssl
import subprocess
import threading
from pathlib import Path

import certifi
import pytest
import requests
import yaml

from wbs import collector as col
from wbs import main, start
from wbs.config import Settings, settings

ROOT = Path(__file__).parent.parent


def public_ca(n=1) -> str:
    """The first n certificates of certifi's bundle: real, public, and nothing of ours."""
    text = Path(certifi.where()).read_text()
    blocks = text.split("-----END CERTIFICATE-----")[:n]
    return "".join(b[b.index("-----BEGIN CERTIFICATE-----"):] + "-----END CERTIFICATE-----\n" for b in blocks)


def test_ha_url_option_replaces_the_default():
    assert start.environment({}, {})["UNSUB_HA_URL"] == "http://homeassistant:8123"
    env = start.environment({"ha_url": "https://ha.example.org"}, {})
    assert env["UNSUB_HA_URL"] == "https://ha.example.org"
    assert env["UNSUB_HA_API_URL"] == "http://supervisor/core/api"   # the API keeps going through the Supervisor


def test_settings_read_the_ha_url_and_ca(monkeypatch):
    monkeypatch.setenv("UNSUB_HA_URL", "https://ha.example.org:8443/")
    monkeypatch.setenv("UNSUB_HA_CA_CERT", "/data/ha_ca.pem")
    s = Settings()
    assert (s.ha_url, s.ha_ca_cert) == ("https://ha.example.org:8443", "/data/ha_ca.pem")
    monkeypatch.delenv("UNSUB_HA_CA_CERT")
    assert Settings().ha_ca_cert == ""


def test_a_pasted_ca_is_written_and_used(tmp_path):
    path = tmp_path / "ha_ca.pem"
    env = start.ha_ca_env({"ha_ca_cert": public_ca()}, path)
    assert env == {"UNSUB_HA_CA_CERT": str(path)}
    ssl.create_default_context(cafile=str(path))     # loads: a real certificate
    assert path.read_text() == public_ca()


def test_a_ca_pasted_on_one_line_comes_out_the_same(tmp_path):
    """The add-on's options form has a one-line box: pasting a PEM there turns its line breaks into spaces."""
    path = tmp_path / "ha_ca.pem"
    flat = public_ca(2).replace("\n", " ")
    assert start.ha_ca_env({"ha_ca_cert": flat}, path) == {"UNSUB_HA_CA_CERT": str(path)}
    assert path.read_text() == public_ca(2)
    ssl.create_default_context(cafile=str(path))


def test_text_without_a_certificate_is_ignored_with_a_warning(tmp_path, caplog):
    path = tmp_path / "ha_ca.pem"
    assert start.ha_ca_env({"ha_ca_cert": "-----BEGIN PRIVATE KEY----- abc -----END PRIVATE KEY-----"}, path) == {}
    assert not path.exists()
    assert "ha_ca_cert" in caplog.text and "PRIVATE" not in caplog.text and "abc" not in caplog.text
    assert start.ha_ca_env({"ha_ca_cert": "-----BEGIN CERTIFICATE----- !!not base64!! -----END CERTIFICATE-----"},
                           path) == {}
    assert not path.exists()
    assert start.ha_ca_env({"ha_ca_cert": "-----BEGIN CERTIFICATE----- aGVsbG8gYmlyZHM= -----END CERTIFICATE-----"},
                           path) == {}      # base64, but not a certificate
    assert not path.exists()


def test_clearing_the_option_removes_the_old_ca(tmp_path):
    path = tmp_path / "ha_ca.pem"
    start.ha_ca_env({"ha_ca_cert": public_ca()}, path)
    assert start.ha_ca_env({"ha_ca_cert": ""}, path) == {}
    assert not path.exists()
    assert start.ha_ca_env({}, path) == {}


def test_clip_downloads_trust_the_ca_only_when_set(monkeypatch):
    assert col.Collector(settings, main.db).ha_verify is True
    monkeypatch.setattr(settings, "ha_ca_cert", "/data/ha_ca.pem")
    assert col.Collector(settings, main.db).ha_verify == "/data/ha_ca.pem"


def test_the_add_on_offers_both_options():
    cfg = yaml.safe_load((ROOT / "addon/config.yaml").read_text())
    assert cfg["schema"]["ha_url"] == "url?" and cfg["schema"]["ha_ca_cert"] == "str?"
    assert "ha_url" not in cfg["options"] and "ha_ca_cert" not in cfg["options"]   # empty: today's behaviour
    tr = yaml.safe_load((ROOT / "addon/translations/en.yaml").read_text())["configuration"]
    assert tr["ha_url"]["name"] and tr["ha_ca_cert"]["name"]


# --- a real HTTPS server with its own CA, like a Home Assistant with a certificate from a home CA -----------------

@pytest.fixture
def https_ha(tmp_path):
    if not shutil.which("openssl"):
        pytest.skip("needs openssl")
    run = lambda *a: subprocess.run(["openssl", *a], check=True, capture_output=True, cwd=tmp_path)  # noqa: E731
    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem", "-days", "1",
        "-subj", "/CN=Test home CA", "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    run("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "ha.key", "-out", "ha.csr", "-subj", "/CN=localhost")
    (tmp_path / "ext").write_text("subjectAltName=DNS:localhost\nauthorityKeyIdentifier=keyid\n"
                                  "subjectKeyIdentifier=hash\n")
    run("x509", "-req", "-in", "ha.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-out", "ha.pem",
        "-days", "1", "-extfile", "ext")
    body = b"\x00\x00\x00\x18ftypmp42 a clip"

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/local/vicohome/t1.mp4" else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(tmp_path / "ha.pem", tmp_path / "ha.key")
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"https://localhost:{server.server_address[1]}", (tmp_path / "ca.pem").read_text(), body
    server.shutdown()


def test_clips_come_over_https_with_the_pasted_ca(https_ha, tmp_path, monkeypatch):
    url, ca, body = https_ha
    monkeypatch.setattr(settings, "ha_url", url)
    for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):      # a CA bundle in the environment (a proxy's, say)
        monkeypatch.setenv(name, certifi.where())               # must not replace the pasted CA
    with pytest.raises(requests.exceptions.SSLError):          # without the CA: refused, as it should be
        col.Collector(settings, main.db).clip_get("/local/vicohome/t1.mp4")
    env = start.ha_ca_env({"ha_ca_cert": ca.replace("\n", " ")}, tmp_path / "ha_ca.pem")
    monkeypatch.setattr(settings, "ha_ca_cert", env["UNSUB_HA_CA_CERT"])
    r = col.Collector(settings, main.db).clip_get("/local/vicohome/t1.mp4")
    assert r.status_code == 200 and r.content == body
