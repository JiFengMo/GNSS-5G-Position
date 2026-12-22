// Offline, local sc16 stream only. No hardware or network I/O.
#include "l1_channels.hpp"
#include "l1_position.hpp"

// The first component of a negative-phase replica must wrap. Guard space
// in the local test makes an accidental signed remainder observable safely.
static void bankCheck() {
    constexpr int pad=16;
    for(const int rate:{4092000,16368000}) for(int step:{1,4}) {
        const int length=step==4?49104:1023;
        const int n=step*(rate/1000);
        std::vector<int8_t> signal(length+2*pad,127);
        for(int k=0;k<length;k++) signal[k+pad]=int8_t(k%83-41);
        std::vector<sdr_cpx16_t> code(n);
        for(int bank=0;bank<SDR_N_CODES;bank++) {
            double phase=-double(bank)/rate/SDR_N_CODES;
            sdr_res_code(signal.data()+pad,nullptr,length,.001*step,phase,rate,n,0,code.data());
            for(int k=0;k<n;k++) {
                const int64_t top=(int64_t(k)*SDR_N_CODES-bank)*length;
                const int64_t bottom=int64_t(n)*SDR_N_CODES;
                const int idx=int(((top+bottom*length)/bottom)%length);
                wide::require(code[k].I==signal[pad+idx] && code[k].Q==signal[pad+idx],
                              "fractional code bank alignment");
            }
        }
    }
}

int main(int argc,char **argv) {
    try {
#ifdef _WIN32
        _setmode(_fileno(stdin),_O_BINARY);
        _setmode(_fileno(stdout),_O_BINARY);
#endif
        if(argc==2 && std::strcmp(argv[1],"--self-test")==0) {
            bankCheck();
            std::puts("GPS and Galileo fractional replicas match integer reference");
            return 0;
        }
        if(argc==2 && std::strcmp(argv[1],"--help")==0) {
            std::puts("toa-l1 track --samples COUNT --rate HZ --satellites G01,E07 < IQ.c16 > events.jsonl\n"
                      "Optional: --period-ms 200 --phase-ms 0 --max-doppler 5000 --threshold 34 --retry-ms 60000 --if-hz 0\n"
                      "toa-l1 solve --systems GE --elevation 5 < events.jsonl > pvt.jsonl\n"
                      "PocketSDR " TOA_POCKET_REVISION);
            return 0;
        }
        wide::require(argc>=2,"see --help");
        wide::Arguments options(argc,argv);
        if(!std::strcmp(argv[1],"track")) wide::channels(options);
        else if(!std::strcmp(argv[1],"solve")) wide::solve(options);
        else throw std::invalid_argument("see --help");
        return 0;
    } catch(const std::exception& e) {
        std::fprintf(stderr,"L1: %s\n",e.what());
        return 2;
    }
}
