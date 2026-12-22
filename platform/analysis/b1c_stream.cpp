// Private replay adapter. One contiguous segment per process, no UHD.
#include "live_engine.hpp"
#include <algorithm>
#include <array>
#include <charconv>
#include <cstdio>
#include <iostream>
#include <stdexcept>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

using namespace b1live;
namespace {
void require(bool ok, const std::string& message) {
    if (!ok) throw std::invalid_argument(message);
}
uint64_t index(const std::string& text) {
    uint64_t n{};
    const char *stop=text.data()+text.size();
    const auto result=std::from_chars(text.data(),stop,n);
    require(result.ptr==stop && result.ec==std::errc{},"invalid integer");
    return n;
}
double number(const std::string& text,double low,double high) {
    size_t used=0;
    const double n=std::stod(text,&used);
    require(used==text.size() && low<=n && n<=high,"invalid number");
    return n;
}
int component(const unsigned char *x) {
    const int u=int(x[0])+256*int(x[1]);
    return u>=32768?u-65536:u;
}
void send(const char *kind,const Object& data) {
    std::cout << Json(Object{{"kind",kind},{"data",data}}).dump() << '\n';
    if(!std::cout) throw std::runtime_error("cannot write events");
}
}

int main(int argc,char **argv) {
    try {
#ifdef _WIN32
        require(_setmode(_fileno(stdin),_O_BINARY)!=-1,"stdin must be binary");
        require(_setmode(_fileno(stdout),_O_BINARY)!=-1,"stdout must be binary");
#endif
        if(argc==2 && std::string(argv[1])=="--help") {
            std::cout << "toa-b1c-stream --samples N --rate HZ --prns 1,2,... --threads N "
                "--step HZ --threshold VALUE --if HZ --period MS --elevation DEG < IQ.c16 > events.jsonl\n";
            return 0;
        }
        std::map<std::string,std::string> args;
        for(int i=1;i<argc;i+=2) {
            require(i+1<argc && args.emplace(argv[i],argv[i+1]).second,"missing or repeated option");
        }
        auto get=[&](const std::string& key) {
            const auto entry=args.extract(key);
            require(!entry.empty() && !entry.mapped().empty(),"missing option "+key);
            return entry.mapped();
        };
        const auto total=index(get("--samples"));
        require(total>0 && total<(uint64_t(1)<<53),"invalid segment length");
        Options options;
        options.fs=number(get("--rate"),4091999.,16368001.);
        require(std::min(std::abs(options.fs-4092000.),std::abs(options.fs-16368000.))<.5,"unknown L1 rate");
        auto threads=index(get("--threads"));
        require(threads>=1 && threads<=63,"invalid thread count");
        options.acquisition_threads=options.tracking_threads=static_cast<unsigned>(threads);
        options.if_hz=number(get("--if"),-100000.,100000.);
        options.period_ms=number(get("--period"),10,10000);
        options.elevation=number(get("--elevation"),-90,89);
        options.acquisition.doppler_min_hz=-8000;
        options.acquisition.doppler_max_hz=8000;
        options.acquisition.doppler_step_hz=number(get("--step"),25,500);
        options.acquisition.fine_step_hz=25;
        options.acquisition.threshold=number(get("--threshold"),.01,1e6);
        const auto grid=options.acquisition.doppler_step_hz;
        require(std::fmod(grid,25)==0 && std::fmod(16000,grid)==0,"invalid Doppler bins");
        std::string prns=get("--prns");
        require(args.empty() && prns.back()!=',',"unexpected arguments");
        std::istringstream input(prns);
        for(std::string v;std::getline(input,v,',');) {
            const auto n=index(v);
            require(n>=1 && n<=63,"PRN outside 1-63");
            options.prns.push_back(static_cast<int>(n));
        }
        constexpr size_t chunk=65536;
        std::vector<unsigned char> raw(4*chunk);
        Engine engine(options,send);
        Block block;
        uint64_t offset=0;
        while(offset<total) {
            const size_t n=static_cast<size_t>(std::min<uint64_t>(total-offset,chunk));
            const size_t got=std::fread(raw.data(),1,4*n,stdin);
            require(got==n*4,"short IQ stream or partial sample");
            block.first=offset;
            block.iq.resize(n);
            for(size_t i=0;i<n;++i) {
                block.iq[i].i=static_cast<float>(component(raw.data()+4*i));
                block.iq[i].q=static_cast<float>(component(raw.data()+4*i+2));
            }
            engine.push(block);
            offset+=n;
        }
        require(std::fgetc(stdin)==EOF && !std::ferror(stdin),"unexpected trailing IQ");
        engine.finish_epochs();
        require(engine.processed_sample.load()==total,"engine stopped early");
        send("complete",{{"samples",counter(total)},{"rate_hz",options.fs},
                         {"frames",counter(engine.frames.load())},{"fixes",counter(engine.fixes.load())}});
        std::cout.flush();
        require(bool(std::cout),"cannot finalize output");
        return 0;
    } catch(const std::exception& e) {
        std::cerr << "B1C: " << e.what() << '\n';
        return 2;
    }
}
