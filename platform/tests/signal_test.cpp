#include "drivers/waveform.hpp"
#include "acquisition/gain.hpp"
#include "common/clock.hpp"
#include <iostream>
#include <cmath>
using namespace toa;
int main() {
    try {
        constexpr qint64 sat=32736000,radio=46080000;
        require(bracketSeconds(sat*23-128,radio*17,sat*23+64,sat,radio)==6,
                "time labels through PPS rollover");
        require(bracketSeconds(sat*12,radio*191+120,12*sat+3000,sat,radio)==-179,
                "time labels independent launch");
        require(!bracketSeconds(20*sat,radio*13+10000,20*sat+750,sat,radio),"shifted edge");
        require(!bracketSeconds(16*sat,radio*4,17*sat,sat,radio),"delayed reply");
        require(!bracketSeconds(16*sat,radio*4,16*sat,sat,radio),"repeated tick");
        require(!bracketSeconds(-1,radio*4,16*sat,sat,radio),"bad clock");
        require(bracketSeconds(99000000000LL*sat+200,300000LL*radio+450,
                99000000000LL*sat+900,sat,radio)==98999700000LL,"integer time precision");
        for(const auto& p:profiles()) {
            const auto x=testPeriod(p);
            if(p.kind==Kind::Srs)
                std::cout<<"SRS"<<p.rb<<" "<<waveHash(srsBurst(p)).toStdString()<<"\n";
            require(int(x.size())==p.period(),"period");
            Levels l;
            l.add(x.data(),int(x.size()));
            require(l.samples==p.period() && l.clips==0 && l.peak>100 && l.peak<32000,"bad signal");
            std::cout<<p.id.toStdString()<<" "<<compact(l.describe()).constData()<<"\n";
            Options o;
            o.p=p; o.mode="track"; o.role=p.kind==Kind::Srs?"base":"terminal";
            GainControl c(o);
            const int n=c.windowSamples();
            Levels w; w.samples=n; w.peak=0;
            for(int i=0;i<3;i++) require(!c.evaluate(w,20),"silent gain change");
            w.peak=32; w.energy=128.L*n;
            require(!c.evaluate(w,20),"premature increase");
            auto up=c.evaluate(w,20);
            require(up && up->db==(p.gnss()?22.:24.),"gain increase");
            w.clips=2;
            auto down=c.evaluate(w,20);
            require(down && down->db==(p.gnss()?16.:12.),"gain decrease");
            require(!c.evaluate(w,0),"gain lower bound");
            c.setMode("tune"); w.clips=0; w.peak=11000; w.energy=4100.L*4100*n;
            for(int i=0;i<3;i++) require(!c.evaluate(w,19),"unexpected tuning");
            require(c.mode()=="manual","failed to lock");
            w.clips=n;
            require(!c.evaluate(w,19),"manual override");
        }
        return 0;
    } catch(const std::exception& e) {
        std::cerr<<e.what()<<"\n"; return 1;
    }
}
