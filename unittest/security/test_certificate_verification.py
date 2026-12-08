#!/usr/bin/env python3
"""Regress the production OpenSSL checker using disposable certificate fixtures.

Run from any directory (Python 3, C++11 compiler, OpenSSL CLI/headers required):
  python3 unittest/security/test_certificate_verification.py
On macOS with Homebrew OpenSSL:
  python3 unittest/security/test_certificate_verification.py \
      --openssl-prefix /opt/homebrew/opt/openssl@3

No mail account, network, installed trust changes, or full MailCore build needed.
Only String/transport adapters are stubbed: the production checkCertificate()
implementation and real OpenSSL perform the verification. This is not an
Android/Windows integration test. Fixtures and the probe are temporary files.
"""

import argparse
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest


def command(*args, **kwargs):
    result = subprocess.run([str(arg) for arg in args], capture_output=True,
                            text=True, **kwargs)
    if result.returncode:
        raise RuntimeError("{}\n{}\n{}".format(" ".join(map(str, args)),
                                             result.stdout, result.stderr))
    return result.stdout.strip()


# name, certificate fixture, requested hostname, expected acceptance
CASES = [
    ("matching_dns", "server", "mail.example.test", True),
    ("wrong_dns", "server", "other.example.test", False),
    ("empty_hostname", "server", "", False),
    ("null_hostname", "server", "<null>", False),
    ("matching_ipv4", "ip", "127.0.0.1", True),
    ("wrong_ipv4", "ip", "127.0.0.2", False),
    ("matching_ipv6", "ip", "::1", True),
    ("wrong_ipv6", "ip", "::2", False),
    ("one_level_wildcard", "wildcard", "mail.example.test", True),
    ("multi_level_wildcard", "wildcard", "deep.mail.example.test", False),
    ("wildcard_bare_domain", "wildcard", "example.test", False),
    ("partial_wildcard", "partial", "mail.example.test", False),
    ("expired", "expired", "mail.example.test", False),
    ("not_yet_valid", "future", "mail.example.test", False),
    ("untrusted_issuer", "untrusted", "mail.example.test", False),
    ("client_auth_only", "client", "mail.example.test", False),
    ("code_signing_only", "signing", "mail.example.test", False),
    ("server_and_client_auth", "dual", "mail.example.test", True),
    # No EKU restriction is valid under the standard OpenSSL server policy.
    ("unrestricted_eku", "noeku", "mail.example.test", True),
    ("client_only_intermediate", "restricted_chain", "mail.example.test", False),
]


class CertificateVerificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mailcore-certificates-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = root = Path(cls.temp.name)
        cls.env = dict(os.environ, SSL_CERT_FILE=str(root / "ca.pem"),
                       SSL_CERT_DIR=str(root / "empty-roots"), OPENSSL_CONF=os.devnull)
        (root / "empty-roots").mkdir()
        for name in ("ca", "untrusted-ca"):
            command(OPENSSL, "genpkey", "-algorithm", "RSA", "-pkeyopt",
                    "rsa_keygen_bits:2048", "-out", root / (name + ".key"))
            command(OPENSSL, "req", "-x509", "-new", "-key", root / (name + ".key"),
                    "-days", "7", "-subj", "/CN=" + name, "-out", root / (name + ".pem"),
                    "-addext", "basicConstraints=critical,CA:TRUE",
                    "-addext", "keyUsage=critical,keyCertSign,cRLSign")
        command(OPENSSL, "req", "-new", "-newkey", "rsa:2048", "-nodes",
                "-subj", "/CN=mail.example.test", "-keyout", root / "leaf.key",
                "-out", root / "leaf.csr")
        (root / "index").write_text("")
        (root / "serial").write_text("01\n")
        now = datetime.now(timezone.utc)

        def issue(name, issuer="ca", san="DNS:mail.example.test", eku="serverAuth",
                  start=None, end=None, ca=False):
            # A separate CA key for intermediates is essential to test a real chain.
            key = root / (name + ".key") if ca else root / "leaf.key"
            csr = root / (name + ".csr") if ca else root / "leaf.csr"
            if ca:
                command(OPENSSL, "req", "-new", "-newkey", "rsa:2048", "-nodes",
                        "-subj", "/CN=" + name, "-keyout", key, "-out", csr)
            (root / "ca.cnf").write_text("""[ca]
default_ca=issuer
[issuer]
database={root}/index
serial={root}/serial
new_certs_dir={root}
certificate={root}/{issuer}.pem
private_key={root}/{issuer}.key
default_md=sha256
policy=subject
unique_subject=no
[subject]
commonName=supplied
""".format(root=root, issuer=issuer))
            extensions = ("basicConstraints=critical,CA:TRUE\n"
                          "keyUsage=critical,keyCertSign,cRLSign\n" if ca else
                          "basicConstraints=critical,CA:FALSE\n"
                          "keyUsage=critical,digitalSignature,keyEncipherment\n")
            if eku:
                extensions += "extendedKeyUsage=" + eku + "\n"
            if san:
                extensions += "subjectAltName=" + san + "\n"
            (root / "extensions").write_text(extensions)
            command(OPENSSL, "ca", "-batch", "-config", root / "ca.cnf", "-notext",
                    "-in", csr, "-out", root / (name + ".pem"),
                    "-extfile", root / "extensions",
                    "-startdate", (start or now - timedelta(days=1)).strftime("%Y%m%d%H%M%SZ"),
                    "-enddate", (end or now + timedelta(days=3)).strftime("%Y%m%d%H%M%SZ"))

        issue("server")
        issue("ip", san="IP:127.0.0.1,IP:::1")
        issue("wildcard", san="DNS:*.example.test")
        issue("partial", san="DNS:m*.example.test")
        issue("expired", start=now - timedelta(days=3), end=now - timedelta(days=1))
        issue("future", start=now + timedelta(days=1))
        issue("untrusted", issuer="untrusted-ca")
        issue("client", eku="clientAuth")
        issue("signing", eku="codeSigning")
        issue("dual", eku="serverAuth,clientAuth")
        issue("noeku", eku=None)
        issue("intermediate", eku="clientAuth", san=None, ca=True)
        issue("restricted_leaf", issuer="intermediate")
        (root / "restricted_chain.pem").write_bytes(
            (root / "restricted_leaf.pem").read_bytes() +
            (root / "intermediate.pem").read_bytes())
        source = Path(__file__).resolve().with_name("certificate-verification.cpp")
        cls.probe = root / "certificate-verification"
        repository = source.parents[2]
        command(CXX, "-std=c++11", "-Werror=return-type", *CFLAGS,
                "-I" + str(repository / "src/core/basetypes"), source,
                *LIBS, "-o", cls.probe)


def test_case(certificate, hostname, accepted):
    def run(self):
        result = subprocess.run([str(self.probe),
                                 str(self.root / (certificate + ".pem")), hostname,
                                 "accept" if accepted else "reject"],
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    return run


for name, certificate, hostname, accepted in CASES:
    setattr(CertificateVerificationTests, "test_" + name,
            test_case(certificate, hostname, accepted))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openssl-prefix", type=Path,
                        help="OpenSSL installation containing bin/, include/ and lib/")
    args, remaining = parser.parse_known_args()
    CXX = os.environ.get("CXX", "c++")
    if args.openssl_prefix:
        prefix = args.openssl_prefix.resolve()
        OPENSSL = str(prefix / "bin/openssl")
        CFLAGS = ["-I" + str(prefix / "include")]
        LIBS = ["-L" + str(prefix / "lib"), "-lcrypto"]
    else:
        OPENSSL = shutil.which("openssl") or "openssl"
        CFLAGS = shlex.split(command("pkg-config", "--cflags", "openssl"))
        LIBS = shlex.split(command("pkg-config", "--libs", "openssl"))
    unittest.main(argv=[__file__] + remaining, verbosity=2)
