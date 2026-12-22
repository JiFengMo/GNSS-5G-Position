#include "common/store.hpp"
#include <QCoreApplication>
#include <QTemporaryDir>
#include <iostream>

using namespace toa;
template <class F> static void mustFail(F action) {
    try { action(); } catch(const std::exception&) { return; }
    throw std::runtime_error("unexpected acceptance");
}
static Options trial(const QString& dir) {
    Options o;
    o.root=dir; o.project="静态"; o.point="P01 · 2m"; o.runId=newId(); o.linkId=newId();
    o.volumeBytes=4096; o.seconds=.01;
    return o;
}

int main(int argc,char** argv) {
    QCoreApplication app(argc,argv);
    try {
        QTemporaryDir tmp;
        require(tmp.isValid(),"temporary directory");
        for(auto name:{"NUL","../one",".","bad:name","a/b","bad."," aux","x\\y","COM2.sam",""}) {
            mustFail([&]{safeName(name);});
        }
        for(const auto& p:profiles()) {
            auto o=trial(tmp.path()); o.p=p;
            if(p.kind==Kind::Srs) o.role="base";
            o.validate();
            const QString dir=createRun(o);
            mustFail([&]{createRun(o);});
            Journal j(dir,{});
            Recorder rec(o,dir,j);
            std::vector<IQ> data(2053,IQ{-32768,32767});
            rec.append(data.data(),2053,125,false);
            rec.append(data.data(),121,125+2060*p.tps(),true);
            rec.append(data.data(),3,130,true);
            rec.close();
            mustFail([&]{rec.append(data.data(),1,140,false);});
            auto m=finishRun(o,dir,j,rec.summary(),"stopped");
            auto v=verifyRecording(dir);
            require(!v["continuous"].toBool() && integer(v,"segments")==3 && integer(v,"parts")==3 &&
                integer(m,"known_lost_samples")==7 && integer(m,"unknown_gap_count")==1 &&
                integer(v,"samples")==2177 && rec.levels.clips==4354 && rec.levels.peak==32768 &&
                rec.levels.rms()>46339 && rec.levels.rms()<46341,"incorrect metadata");
            std::cout<<p.id.toStdString()<<" "<<fileSha(dir+"/iq-000000.c16").toStdString()<<"\n";
            QFile f(dir+"/iq-000001.c16");
            require(f.open(QIODevice::ReadWrite) && f.seek(2) && f.write("!",1)==1 && f.flush(),"damage test");
            f.close();
            mustFail([&]{ verifyRecording(dir); });
        }
        auto o=trial(tmp.path());
        o.source="uhd"; o.arm=false; mustFail([&]{o.validate();});
        o.arm=true; mustFail([&]{o.validate();}); o.seconds=.1;
        o.serial="fixture"; o.p=profile("srs40"); o.gain=50.; o.validate();
        o.gain=50.25; mustFail([&]{o.validate();});
        o.gain=20; o.seconds=30.1; mustFail([&]{o.validate();});
        o.maxTxSeconds=86400;
        if(TOA_TX_HARD_LIMIT<86400) {
            o.seconds=TOA_TX_HARD_LIMIT+.02;
            mustFail([&]{o.validate();});
        }
        o.source="sim"; o.arm=false; o.seconds=30.1;
        o.maxTxSeconds=120; o.validate();
        o.seconds=30.101; mustFail([&]{o.validate();});
        o.seconds=120.02; mustFail([&]{o.validate();});
        o.seconds=120; o.validate();
        require(o.estimatedBytes()>=120*65536,"TX storage not budgeted");
        o.maxTxSeconds=86401; mustFail([&]{o.validate();});
        o.maxTxSeconds=30;
        o.seconds=1; o.mode="track"; mustFail([&]{o.validate();});
        return 0;
    } catch(const std::exception& e) {
        std::cerr<<e.what()<<"\n";
        return 1;
    }
}
