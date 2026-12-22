#pragma once
#include "profile.hpp"
#include <QCryptographicHash>
#ifdef _WIN32
#include <windows.h>
#include <bcrypt.h>
#elif defined(TOA_OPENSSL)
#include <openssl/evp.h>
#endif

namespace toa {
// Prefer hardware-accelerated system providers. The hash is for file identity.
class StreamDigest {
public:
    StreamDigest() {
#ifdef _WIN32
        require(BCryptOpenAlgorithmProvider(&provider,BCRYPT_SHA256_ALGORITHM,nullptr,0)==0,
                "cannot open SHA-256 provider");
        if(BCryptCreateHash(provider,&ctx,nullptr,0,nullptr,0,0)!=0) {
            BCryptCloseAlgorithmProvider(provider,0);
            throw std::runtime_error("cannot initialize SHA-256");
        }
#elif defined(TOA_OPENSSL)
        ctx=EVP_MD_CTX_new();
        if(!ctx || EVP_DigestInit_ex(ctx,EVP_sha256(),nullptr)!=1) {
            EVP_MD_CTX_free(ctx);
            throw std::runtime_error("cannot initialize SHA-256");
        }
#endif
    }
    StreamDigest(const StreamDigest&)=delete;
    StreamDigest& operator=(const StreamDigest&)=delete;
    ~StreamDigest() {
#ifdef _WIN32
        BCryptDestroyHash(ctx);
        BCryptCloseAlgorithmProvider(provider,0);
#elif defined(TOA_OPENSSL)
        EVP_MD_CTX_free(ctx);
#endif
    }
    void add(const char* data,int bytes) {
#ifdef _WIN32
        require(BCryptHashData(ctx,reinterpret_cast<PUCHAR>(const_cast<char*>(data)),ULONG(bytes),0)==0,
                "SHA-256 update failed");
#elif defined(TOA_OPENSSL)
        require(EVP_DigestUpdate(ctx,data,bytes)==1,"SHA-256 update failed");
#else
        ctx.addData(QByteArrayView(data,bytes));
#endif
    }
    QString finish() {
        QByteArray result(32,Qt::Uninitialized);
#ifdef _WIN32
        require(BCryptFinishHash(ctx,reinterpret_cast<PUCHAR>(result.data()),32,0)==0,
                "SHA-256 finalization failed");
#elif defined(TOA_OPENSSL)
        unsigned length=0;
        require(EVP_DigestFinal_ex(ctx,reinterpret_cast<unsigned char*>(result.data()),&length)==1 && length==32,
                "SHA-256 finalization failed");
#else
        result=ctx.result();
#endif
        return QString::fromLatin1(result.toHex());
    }
private:
#ifdef _WIN32
    BCRYPT_ALG_HANDLE provider=nullptr;
    BCRYPT_HASH_HANDLE ctx=nullptr;
#elif defined(TOA_OPENSSL)
    EVP_MD_CTX* ctx=nullptr;
#else
    QCryptographicHash ctx{QCryptographicHash::Sha256};
#endif
};
} // namespace toa
