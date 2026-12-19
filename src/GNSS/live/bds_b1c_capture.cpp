// Single B210, RX channel 0. Only a complete, contiguous file receives a manifest.
#include "live_engine.hpp"
#include "uhd_b210.h"
#include <algorithm>
#include <chrono>
#include <csignal>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <thread>

using namespace b1live;
namespace fs=std::filesystem;
static volatile std::sig_atomic_t interrupted=0;
static void interrupt(int){interrupted=1;}

struct Stats {
  uint64_t count=0,clipped=0,zeros=0;
  double power=0,peak=0,sum_i=0,sum_q=0;
  void add(const bds5g_cf32_t& x){
    const double i=x.i,q=x.q;
    if(!std::isfinite(i)||!std::isfinite(q))throw std::runtime_error("Nonfinite RX sample");
    const double a=std::max(std::abs(i),std::abs(q));
    power+=i*i+q*q;sum_i+=i;sum_q+=q;peak=std::max(peak,a);
    clipped+=a>=.999;zeros+=a==0;++count;
  }
  Object values() const {
    return {{"rms",std::sqrt(power/count)},{"peak_component",peak},{"near_full_scale_samples",counter(clipped)},
            {"zero_samples",counter(zeros)},{"mean_i",sum_i/count},{"mean_q",sum_q/count}};
  }
};

int main(int argc,char** argv) try {
  static_assert(sizeof(bds5g_cf32_t)==8 && std::numeric_limits<float>::is_iec559);
  const uint16_t endian=1;
  if(*reinterpret_cast<const unsigned char*>(&endian)!=1)throw std::runtime_error("Little-endian host required");
  std::signal(SIGINT,interrupt);std::signal(SIGTERM,interrupt);
  std::map<std::string,std::string> args;
  for(int j=1;j<argc;++j){
    const std::string key=argv[j];
    if(key=="--help"){
      std::cout<<"RX only, B210 internal clock/time, B1C 1575.42 MHz. Use --output-dir NEW --seconds S "
                 "[--serial ID] [--gain DB] [--antenna RX2|TX/RX] [--sample-rate HZ] [--master-clock-rate HZ] [--bandwidth HZ]\n";
      return 0;
    }
    if(key.rfind("--",0)||j+1>=argc||args.count(key))throw std::invalid_argument("Invalid or duplicate option: "+key);
    args.emplace(key,argv[++j]);
  }
  auto text=[&](const char* key,const char* fallback){
    auto entry=args.extract(key);return entry.empty()?std::string(fallback):entry.mapped();
  };
  auto number=[&](const char* key,const char* fallback){
    std::string value=text(key,fallback);size_t used;
    double n=std::stod(value,&used);
    if(used!=value.size()||!std::isfinite(n))throw std::invalid_argument(key);
    return n;
  };
  const fs::path directory=text("--output-dir","");
  const std::string serial=text("--serial",""),antenna=text("--antenna","RX2");
  const double seconds=number("--seconds","0"),rate=number("--sample-rate","4092000");
  const double master=number("--master-clock-rate","32736000"),bw=number("--bandwidth","4000000"),gain=number("--gain","42");
  if(!args.empty())throw std::invalid_argument("Unknown option: "+args.begin()->first);
  if(directory.empty()||seconds<.02||seconds>300||rate<2046000||rate>61.44e6||
     std::abs(rate*.01-std::round(rate*.01))>1e-7||master<5e6||master>61.44e6||master<rate||
     bw<=0||bw>56e6||gain<0||gain>76||(antenna!="RX2"&&antenna!="TX/RX")||
     serial.find_first_not_of("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_-")!=std::string::npos)
    throw std::invalid_argument("Invalid output directory, duration (.02..300 s), serial or RF settings");
  if(!fs::create_directory(directory))throw std::runtime_error("Output directory must be new");
  if(fs::space(directory).available<8*(rate+1)*seconds+64*1024*1024)throw std::runtime_error("Insufficient disk space");
  std::ofstream iq(directory/"iq.cf32",std::ios::binary),blocks(directory/"blocks.csv");
  if(!iq||!blocks)throw std::runtime_error("Cannot create capture files");
  blocks<<"sample_offset,hardware_tick,count\n";
  const std::string device=serial.empty()?"type=b200":"type=b200,serial="+serial;
  constexpr double rf=1575420000;
  const b1_radio_options_t opts={device.c_str(),"internal","internal",antenna.c_str(),rate,rf,bw,gain,master,1};
  b1_radio_t* raw=nullptr;b1_radio_info_t info{};char error[1024]={};
  if(b1_radio_open(&opts,&info,&raw,&interrupted,error,sizeof(error)))throw std::runtime_error(error);
  std::unique_ptr<b1_radio_t,decltype(&b1_radio_close)> radio(raw,b1_radio_close);
  std::cerr<<std::setprecision(17)<<"BDS RX rate: requested="<<rate<<" actual="<<info.sample_rate
           <<" tuned="<<info.frequency<<" gain="<<info.gain<<" BW="<<info.bandwidth<<" antenna="<<info.antenna
           <<" clock="<<info.clock_source<<" time="<<info.time_source<<"\n";
  if(!std::isfinite(info.sample_rate)||std::abs(info.sample_rate-rate)>1||info.sample_rate<2046000||
     !std::isfinite(info.frequency)||std::abs(info.frequency-rf)>bw/2||!std::isfinite(info.gain)||
     !std::isfinite(info.bandwidth)||info.bandwidth<=0||!std::isfinite(info.master_clock)||info.master_clock<=0||
     info.antenna!=antenna||std::string(info.clock_source)!="internal"||std::string(info.time_source)!="internal")
    throw std::runtime_error("Unexpected B210 readback; check RX port, source, tuning and sample rate");
  const uint64_t target=std::llround(seconds*info.sample_rate);
  uint64_t count=0,origin=0;
  Stats stats;
  // Absorb disk jitter without blocking recv. Any queue discard invalidates the entire run.
  Queue queue(8*1024*1024);
  std::atomic<bool> write_failed{false};
  std::exception_ptr write_error,rx_error;
  std::thread writer([&]{
    try{
      Block b;
      while(queue.pop(b)){
        blocks<<stats.count<<','<<counter(b.first)<<','<<b.iq.size()<<'\n';
        iq.write(reinterpret_cast<const char*>(b.iq.data()),std::streamsize(b.iq.size()*8));
        if(!iq||!blocks)throw std::runtime_error("Cannot write IQ or block index");
        for(const auto& sample:b.iq)stats.add(sample);
      }
      iq.close();blocks.close();
      if(!iq||!blocks)throw std::runtime_error("Failed to close capture files");
    }catch(...){write_error=std::current_exception();write_failed=true;queue.close();}
  });
  try{
    if(interrupted)throw std::runtime_error("Interrupted before start");
    if(b1_radio_start(radio.get()))throw std::runtime_error(b1_radio_error(radio.get()));
    while(count<target&&!write_failed){
      if(interrupted)throw std::runtime_error("Capture interrupted");
      Block block;block.iq.resize(65536);
      b1_radio_packet_t packet{};
      if(b1_radio_receive(radio.get(),block.iq.data(),block.iq.size(),&packet))throw std::runtime_error(b1_radio_error(radio.get()));
      if(packet.error==8)throw std::runtime_error("UHD overflow");
      if(packet.error==1||!packet.count)throw std::runtime_error("UHD timeout or empty block");
      if(packet.error||packet.count>block.iq.size())throw std::runtime_error("Unexpected RX metadata "+std::to_string(packet.error));
      if(!count)origin=packet.tick;
      if(origin>UINT64_MAX-count||packet.tick!=origin+count)
        throw std::runtime_error("Noncontinuous RX timestamp: expected "+counter(origin+count)+", got "+counter(packet.tick));
      block.first=packet.tick;block.iq.resize(std::min<uint64_t>(packet.count,target-count));
      count+=block.iq.size();queue.push(std::move(block));
      if(queue.overruns.load())throw std::runtime_error("Disk queue overrun");
    }
  }catch(...){rx_error=std::current_exception();}
  b1_radio_stop(radio.get());radio.reset();queue.close();writer.join();
  std::cerr<<"RX samples="<<count<<"/"<<target<<" written="<<stats.count<<"\n";
  if(write_error)std::rethrow_exception(write_error);
  if(rx_error)std::rethrow_exception(rx_error);
  if(interrupted||stats.count!=target||fs::file_size(directory/"iq.cf32")!=target*8||origin>UINT64_MAX-target)
    throw std::runtime_error("Incomplete recording");
  Object data={{"schema","b1c-capture-v1"},{"complete",true},{"format","cf32_le"},{"channel",0},
    {"requested_seconds",seconds},{"sample_count",counter(target)},{"first_tick",counter(origin)},
    {"end_tick_exclusive",counter(origin+target)},{"queue_peak_samples",counter(queue.peak_samples.load())},
    {"device",info.address},{"board",info.board},{"uhd",info.uhd_version},{"antenna",info.antenna},
    {"master_clock_hz",info.master_clock},{"sample_rate_hz",info.sample_rate},{"requested_rate_hz",rate},
    {"rf_hz",rf},{"tuned_hz",info.frequency},{"if_hz",rf-info.frequency},{"gain_db",info.gain},
    {"bandwidth_hz",info.bandwidth},{"clock_source",info.clock_source},{"time_source",info.time_source},
    {"iq",stats.values()}};
  std::ofstream out(directory/"capture.json.tmp");out<<Json(data).dump()<<'\n';out.close();
  if(!out)throw std::runtime_error("Cannot write capture metadata");
  fs::rename(directory/"capture.json.tmp",directory/"capture.json");
  return 0;
}catch(const std::exception& e){std::cerr<<"BDS capture: "<<e.what()<<"\n";return 2;}
