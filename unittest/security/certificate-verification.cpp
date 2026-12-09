// Exercise the production OpenSSL checker without a network or a MailCore build.
// Only MailCore's String and libetpan certificate transport are adapted here.
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>
#include <openssl/bio.h>
#include <openssl/err.h>
#include <openssl/pem.h>
#include <openssl/x509_vfy.h>
#include <openssl/x509v3.h>

struct MMAPString { char * str; size_t len; };
struct carray { std::vector<void *> values; };
struct mailstream { carray chain; };
static carray * mailstream_get_certificate_chain(mailstream * stream) { return &stream->chain; }
static size_t carray_count(carray * array) { return array->values.size(); }
static void * carray_get(carray * array, size_t index) { return array->values.at(index); }
// The test owns the chain buffers; the real libetpan transport owns its buffers.
static void mailstream_certificate_chain_free(carray *) {}

namespace mailcore {
class String {
    std::string value;
public:
    explicit String(const char * text) : value(text) {}
    size_t length() { return value.length(); }
    const char * UTF8Characters() { return value.c_str(); }
};
bool checkCertificate(mailstream *, String *);
}

// Include the actual production implementation, with its MailCore-only headers
// guarded out. Load platform/OpenSSL headers before selecting the non-Apple path,
// so this OpenSSL regression can also run on a Mac used for iOS development.
#define MAILCORE_MCCERTIFICATEUTILS_H
#define MAILCORE_MCLOG_H
#define MCLog(...) ((void)0)
#undef __APPLE__
#include "../../src/core/security/MCCertificateUtils.cpp"

int main(int argc, char ** argv)
{
    if (argc != 4) return 2;
    FILE * file = fopen(argv[1], "r");
    if (file == NULL) return 2;
    std::vector<std::string> der;
    X509 * cert;
    while ((cert = PEM_read_X509(file, NULL, NULL, NULL)) != NULL) {
        unsigned char * bytes = NULL;
        int length = i2d_X509(cert, &bytes);
        X509_free(cert);
        if (length <= 0) {
            fclose(file);
            return 2;
        }
        der.push_back(std::string(reinterpret_cast<char *>(bytes), length));
        OPENSSL_free(bytes);
    }
    fclose(file);
    if (der.empty()) return 2;
    ERR_clear_error();

    mailstream stream;
    std::vector<MMAPString> buffers(der.size());
    for (size_t i = 0; i < der.size(); i++) {
        buffers[i].str = &der[i][0];
        buffers[i].len = der[i].size();
        stream.chain.values.push_back(&buffers[i]);
    }
    mailcore::String hostname(argv[2]);
    mailcore::String * host = std::string(argv[2]) == "<null>" ? NULL : &hostname;
    bool actual = mailcore::checkCertificate(&stream, host);
    bool expected = std::string(argv[3]) == "accept";
    printf("accepted=%d expected=%d\n", actual, expected);
    return actual == expected ? 0 : 1;
}
