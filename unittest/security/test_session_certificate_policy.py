#!/usr/bin/env python3
"""Compile the production session certificate gates with transport verification adapted.

Exercise Windows and non-Windows policy without credentials, network access or a
MailCore build. This checks delegation/opt-out, not Windows TLS integration;
run test_certificate_verification.py for real OpenSSL certificate coverage.
"""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SOURCE_ROOT = Path(__file__).resolve().parents[2]

SESSIONS = {
    "IMAPSession": ("src/core/imap/MCIMAPSession.cpp", "mImap->imap_stream"),
    "SMTPSession": ("src/core/smtp/MCSMTPSession.cpp", "mSmtp->stream"),
}


def method_source(path, session):
    text = path.read_text()
    start = text.index("bool " + session + "::checkCertificate()")
    opening = text.index("{", start)
    depth = 1
    end = opening + 1
    while depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    return text[start:end]


class SessionCertificatePolicyTests(unittest.TestCase):
    def test_certificate_policy(self):
        for session, (path, stream) in SESSIONS.items():
            for windows in (False, True):
                with self.subTest(session=session, windows=windows), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    # Model only the members accessed by the actual production method.
                    member, field = stream.split("->")
                    source = r'''
#include <cstring>
#include <cstdio>
static bool verdict;
static int calls;
namespace mailcore {
static bool checkCertificate(void *, const char *) { ++calls; return verdict; }
}
static bool isOnmail(const char * host) {
    const char * suffix = ".onmail.com";
    size_t size = strlen(host), suffixSize = strlen(suffix);
    return size >= suffixSize && strcmp(host + size - suffixSize, suffix) == 0;
}
struct Transport { void * FIELD; };
class SESSION {
public:
    bool enabled;
    const char * host;
    Transport transport = { nullptr };
    Transport * MEMBER = &transport;
    bool isCheckCertificateEnabled() { return enabled; }
    const char * hostname() { return host; }
    bool checkCertificate();
};
METHOD
int main() {
    SESSION session;
    for (const char * host : {"imap.onmail.com", "smtp.onmail.com", "mail.example.test"}) {
        session.host = host;
        for (bool enabled : {false, true}) {
            session.enabled = enabled;
            for (bool accepted : {false, true}) {
                verdict = accepted;
                calls = 0;
                bool actual = session.checkCertificate();
                if (actual != (!enabled || accepted) || calls != (enabled ? 1 : 0)) {
                    fprintf(stderr, "host=%s enabled=%d accepted=%d actual=%d calls=%d\n",
                            host, enabled, accepted, actual, calls);
                    return 1;
                }
            }
        }
    }
}
'''
                    source = '#include <initializer_list>\n' + source
                    for key, value in (("FIELD", field), ("MEMBER", member), ("SESSION", session),
                                       ("METHOD", ("#define _MSC_VER 1930\n" if windows else "")
                                        + method_source(SOURCE_ROOT / path, session))):
                        source = source.replace(key, value)
                    (root / "probe.cpp").write_text(source)
                    args = [os.environ.get("CXX", "c++"), "-std=c++11", "-Werror=return-type"]
                    result = subprocess.run(args + [str(root / "probe.cpp"), "-o", str(root / "probe")],
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    result = subprocess.run([str(root / "probe")], capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[2])
    args, remaining = parser.parse_known_args()
    SOURCE_ROOT = args.source_root
    unittest.main(argv=[__file__] + remaining, verbosity=2)
