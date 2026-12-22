#include "waveform.hpp"
#include <algorithm>
#include <cmath>
#include <complex>
#include <cstdint>

namespace {
using c16_t=struct { std::int16_t r,i; };
#include "oai/prs_grid.h"
}
namespace toa {
namespace {
using Complex=std::complex<double>;
constexpr double pi=3.14159265358979323846;
// Only generated once, outside streaming. Inverse transform on occupied
// subcarriers by phase recurrence. Explicit useful-symbol amplitude.
void ofdm(Samples& out,int start,const Profile& p,int firstBin,int comb,
          const std::vector<Complex>& tones,double amplitude) {
    const int n=p.fft(), cp=p.cp();
    require(start>=0 && start+cp+n<=int(out.size()),"OFDM placement");
    std::vector<Complex> x(n);
    int bin=firstBin;
    for(Complex v:tones) {
        const Complex step=std::polar(1.,2.*pi*bin/n);
        for(auto& y:x) { y+=v; v*=step; }
        bin+=comb;
    }
    for(int i=0;i<n+cp;i++) {
        const auto y=x[(n+i-cp)%n]*amplitude;
        auto re=std::lround(y.real()), im=std::lround(y.imag());
        require(std::abs(re)<32767 && std::abs(im)<32767,"waveform clipping");
        out[start+i]=IQ{qint16(re),qint16(im)};
    }
}
// Only the two synchronization sequences for PCI 0. This test fixture
// does not include PBCH or broadcast system information.
void syncSequences(Samples& out,const Profile& p,int start) {
    int a[127]={0,1,1,0,1,1,1},b[127]={1},c[127]={1};
    for(int k=0;k<120;++k) {
        a[k+7]=a[k+4]^a[k];
        b[k+7]=b[k+4]^b[k];
        c[k+7]=c[k+1]^c[k];
    }
    std::vector<Complex> pss,sss;
    for(int k=0;k<127;++k) {
        pss.emplace_back(1-2*a[k]);
        sss.emplace_back(1-2*(b[k]^c[k]));
    }
    ofdm(out,start,p,-64,1,pss,280);
    ofdm(out,start+2*(p.fft()+p.cp()),p,-64,1,sss,280);
}
void demoPrs(Samples& out,const Profile& p,int start) {
    std::vector<c16_t> grid(14*p.fft());
    require(toa_wide_prs_grid(grid.data(),grid.size(),p.fft(),p.mhz,0,3)==p.rb*12,"PRS grid");
    const int txBase=toa_wide_get(p.mhz)->point_a_bin+12;
    const int offset=int((p.center-p.rxCenter)/30000);
    const int comb[]={0,2,1,3};
    for(int j=0;j<4;j++) {
        std::vector<Complex> code;
        for(int k=0;k<p.rb*3;k++) {
            auto v=grid[(4+j)*p.fft()+(p.fft()+txBase+comb[j]+4*k)%p.fft()];
            code.emplace_back(v.r,v.i);
        }
        ofdm(out,start+j*(p.fft()+p.cp()),p,txBase+comb[j]+offset,4,code,1.);
    }
}
} // namespace
QString waveHash(const Samples& x) {
    return sha256(QByteArray::fromRawData(reinterpret_cast<const char*>(x.data()),qsizetype(x.size()*4)));
}
Samples srsBurst(const Profile& p) {
    require(p.kind==Kind::Srs && (p.rb==48 || p.rb==104),"invalid SRS template");
    // TS 38.211 V17.10.0 5.2.2.1, 6.4.1.4.2/3. ID 84, port 1000, comb 2,
    // no hopping, no cyclic shift, first RB 1. 3072 counts complex RMS.
    const int prime=p.rb==48?283:619;
    const int root=int(std::floor(prime*25./31.+.5));
    const int first=12-6*(p.mhz==20?51:106);
    std::vector<Complex> code;
    for(int i=0;i<6*p.rb;++i) {
        const int m=i%prime;
        code.push_back(std::polar(1.,-pi*root*m*(m+1)/prime));
    }
    Samples x(p.slot()+4*p.fft());
    ofdm(x,p.slot()-p.fft()-p.cp(),p,first,2,code,3072./std::sqrt(6*p.rb));
    // Independent direct-DFT reference from the prior file-only regression.
    const QString expected=p.rb==48?
        "97fd1e19dffd7237c064702593b30f8b005618bb89d34a3fbb0771ae00c6b144":
        "1bc5d7f5d744b3596c0060303fb7fa56c87978a8747c2035260efe89861bd69a";
    require(waveHash(x)==expected,"digital SRS reference hash mismatch");
    return x;
}
Samples testPeriod(const Profile& p,bool withSignal) {
    Samples x(p.period());
    if(withSignal && p.kind==Kind::Srs) {
        const auto burst=srsBurst(p);
        std::copy(burst.begin(),burst.end(),x.begin()+8*p.slot()+fixture_delay);
    } else if(withSignal && p.downlink()) {
        syncSequences(x,p,fixture_delay+p.fft()*2+p.fft()*20/128);
        if(p.kind==Kind::Prs) demoPrs(x,p,fixture_delay+3*p.slot()+p.fft()*4+p.fft()*38/128);
    }
    // Deterministic low-level background. GNSS fixture exercises the recorder
    // only. No fake satellite observations are created.
    quint32 state=14023;
    auto noise=[&](){
        int sum=0;
        for(int k=0;k<6;k++) {
            state=state*1664525u+1013904223u;
            sum+=int(state>>24)-128;
        }
        return p.gnss()?3*sum:sum/12;
    };
    for(auto& v:x) { v.i+=noise(); v.q+=noise(); }
    return x;
}
} // namespace toa
