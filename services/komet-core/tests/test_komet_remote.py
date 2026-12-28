"""The komet command against a KOMET on another computer of the person's: the hub's remote door, over https.

Nothing in the command had to change for it to sign in there. What these cases hold in place is that it never
learns to trust a certificate it cannot verify, that it never sends a password in the clear, and that its sentences
fit what goes wrong on the way to another computer. The certificate here is made by the test for localhost; a real
one, of a real Tailscale network, is not something a test can have."""
import http.server
import importlib.util
import io
import json
import shutil
import socket
import ssl
import subprocess
import threading
import urllib.error
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_hub_gateway import PASSWORD
from test_hub_remote import NAME, REMOTE, Doors

from komet.hub import accounts as accounts_module
from komet.hub.door import RemoteDoor

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("komet_cli_remote", REPO / "cli" / "komet.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)
LOCAL = "http://localhost:3090"


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


class Bench:
    """KOMET behind its two doors, and the command run as a person would run it on this computer or on another."""

    def __init__(self, tmp_path):
        self.doors = Doors(tmp_path)
        self.clients = {REMOTE: TestClient(RemoteDoor(self.doors.app), base_url=REMOTE), LOCAL: TestClient(self.doors.app, base_url=LOCAL)}
        self.env = {"KOMET_CLI_STATE": str(tmp_path / "state" / "cli.json")}
        self.sent = []

    def transport(self, method, url, headers, body, timeout):
        self.sent.append((method, url, dict(headers), body))
        client = next(client for address, client in self.clients.items() if url.startswith(address + "/"))
        answer = client.request(method, url, headers=headers, content=body)
        return answer.status_code, answer.content

    def run(self, *argv, stdin="", transport=None):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(list(argv), stdin=io.StringIO(stdin), stdout=out, stderr=err, transport=transport or self.transport, env=self.env)
        return code, out.getvalue(), err.getvalue()

    def state(self):
        return json.loads(Path(self.env["KOMET_CLI_STATE"]).read_text(encoding="utf-8"))


@pytest.fixture
def bench(tmp_path):
    made = Bench(tmp_path)
    yield made
    made.doors.close()


def test_komet_signs_in_to_a_hub_on_another_computer_over_https_and_its_session_is_a_remote_one(bench):
    code, _, err = bench.run("login", "--hub", REMOTE, "--name", "owner@example.org", stdin=PASSWORD + "\n")
    assert code == 0, err
    assert bench.state()["hub"] == REMOTE and all(url.startswith(REMOTE + "/hub/api/") for _, url, _, _ in bench.sent)
    code, out, err = bench.run("account")
    assert code == 0 and "owner@example.org" in out, err
    [row] = bench.doors.accounts.sessions()
    assert row["remote"] is True  # the owner sees it as such, and `remote off` or "End remote sign-ins" ends it
    token = bench.state()["token"]
    assert bench.clients[LOCAL].get("/hub/api/me", headers={"authorization": "Bearer " + token}).status_code == 401  # good at its own door only
    assert bench.doors.accounts.end_remote() == 1
    code, _, err = bench.run("account")
    assert code == 3 and "komet login" in err  # komet 0.7.0: a session that ended is 3 (it was 1), the status that says "sign in"


@pytest.mark.parametrize("address", ["http://" + NAME, NAME, "http://" + NAME + ":3090", "http://100.64.0.7:3090"])
def test_a_password_is_never_sent_in_the_clear_to_another_computer(bench, address):
    code, _, err = bench.run("login", "--hub", address, "--name", "owner@example.org", stdin=PASSWORD + "\n")
    assert code != 0 and "plain http" in err and bench.sent == []


def test_the_command_has_no_way_to_skip_the_check_of_a_certificate():
    source = (REPO / "cli" / "komet.py").read_text(encoding="utf-8")
    for word in ("_create_unverified_context", "CERT_NONE", "check_hostname", "verify_mode", "PYTHONHTTPSVERIFY", "--insecure", "cafile", "SSLContext"):
        assert word not in source, word
    assert "build_opener(urllib.request.ProxyHandler({}))" in source  # Python's own https handler, which verifies; nothing put in its place


def served(tmp_path, seen):
    """An https server on this computer with a certificate the test made for the name localhost, signed by nobody known."""
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(cert), "-days", "2",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True)

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            body = b'{"error": "Sign in to KOMET."}'
            self.send_response(401)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert), str(key))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, cert


def test_a_certificate_that_cannot_be_verified_stops_the_command_before_it_sends_anything(tmp_path, monkeypatch):
    if not shutil.which("openssl"):
        pytest.skip("openssl is needed to make a certificate")
    seen = []
    server, cert = served(tmp_path, seen)
    port = server.server_address[1]
    try:
        monkeypatch.delenv("SSL_CERT_FILE", raising=False)
        with pytest.raises(cli.Problem) as refused:  # signed by nobody this computer trusts
            cli.Hub(f"https://localhost:{port}").ask("POST", "/login", b'{"name": "owner@example.org", "password": "x"}')
        assert "certificate" in str(refused.value) and "nothing was sent" in str(refused.value) and refused.value.uncertain is False
        assert refused.value.code == cli.AWAY  # 0.7.0: the hub was not reached, which ends with 7
        assert seen == []
        monkeypatch.setenv("SSL_CERT_FILE", str(cert))  # the same certificate, now one this computer trusts
        with pytest.raises(cli.Problem) as other:  # but for another name than the one asked for
            cli.Hub(f"https://127.0.0.1:{port}").ask("POST", "/login", b"{}")
        assert "certificate" in str(other.value) and seen == []
        with pytest.raises(cli.Problem) as answered:  # trusted and for the name asked: the request goes, and the server's refusal is read
            cli.Hub(f"https://localhost:{port}").ask("GET", "/me")
        assert "komet login" in str(answered.value) and seen == ["/hub/api/me"]
    finally:
        server.shutdown()
        server.server_close()


def test_what_goes_wrong_on_the_way_to_another_computer_is_said_plainly(bench):
    def unknown(*_):
        raise urllib.error.URLError(socket.gaierror(-2, "Name or service not known"))

    def stopped(*_):
        return 502, b""

    code, _, err = bench.run("login", "--hub", REMOTE, "--name", "owner@example.org", stdin=PASSWORD + "\n", transport=unknown)
    # komet 0.7.0: a hub that cannot be reached ends with 7 (it was 1), so a script can tell it from a refusal
    assert code == 7 and f"{REMOTE} was not found. Is Tailscale switched on at this computer?" in err
    code, _, err = bench.run("login", "--hub", REMOTE, "--name", "owner@example.org", stdin=PASSWORD + "\n", transport=stopped)
    assert code == 7 and f"KOMET's hub is not answering at {REMOTE}. Is it started?" in err  # 0.7.0: 7, as above
    with pytest.raises(cli.Problem) as local:  # this computer's own hub answering 502 is not that: the hub's own word stands
        cli.Hub(LOCAL, transport=stopped).ask("GET", "/me")
    assert "refused the request (502)" in str(local.value)
