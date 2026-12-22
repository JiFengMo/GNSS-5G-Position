// File-only radio unit for OAI PHY-test. No UHD includes or radio calls.
// The receive callback supplies an empty digital input solely to advance
// the scheduler. No receives from this module are saved as observations.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <cmath>
#include <ctime>
#include <unistd.h>
#include <fcntl.h>
#include <cerrno>
#include <mutex>
#include "common_lib.h"

namespace {
struct Generator {
    std::mutex writer;
    int fd=-1, rate=0, slotSize=0, count=0, limit=0, warmup=80;
    int startSfn=-1;
    uint64_t first=0, readTick=0;
    FILE* table=nullptr;
} state;
[[noreturn]] void fail(const char* text) {
    std::fprintf(stderr,"TOA_FILE_ERROR %s errno=%d\n",text,errno);
    std::fflush(stderr);
    std::_Exit(71);
}
int idle(openair0_device*) { return 0; }
int settings(openair0_device*,openair0_config_t*) { return 0; }
void end(openair0_device*) { fail("premature close"); }
int read_empty(openair0_device*,openair0_timestamp* timestamp,void** buffers,int n,int channels) {
    if(channels!=1 || n<=0 || n>state.rate/50) fail("RX geometry");
    *timestamp=state.readTick;
    state.readTick+=n;
    std::memset(buffers[0],0,4u*n);
    // This is an offline clock. Deliberately give the PHY threads room.
    usleep((unsigned)((uint64_t(n)*1'200'000)/state.rate));
    return n;
}
int write_slot(openair0_device*,openair0_timestamp tick,void** buffers,int n,int channels,int flags) {
    std::lock_guard<std::mutex> lock(state.writer);
    const int sfn=(unsigned(flags)>>17)&1023u;
    const int slot=(unsigned(flags)>>27)&31u;
    if(channels!=1 || n!=state.slotSize || slot>=20) fail("TX geometry");
    if(state.warmup>0) { --state.warmup; return n; }
    if(state.startSfn<0) {
        if(slot || (sfn&1)) return n;
        state.startSfn=sfn;
        state.first=tick;
    }
    if(slot!=state.count%20 || sfn!=(state.startSfn+state.count/20)%1024 ||
            uint64_t(tick)!=state.first+uint64_t(state.count)*n) {
        std::fprintf(stderr,"TOA_GAP index=%d frame=%d slot=%d timestamp=%lu first=%lu\n",
                     state.count,sfn,slot,(unsigned long)tick,(unsigned long)state.first);
        fail("non-contiguous OAI timeline");
    }
    // Match the lab B210 transport exactly, including its 4-bit shift.
    uint16_t out[2*23040];
    const int16_t* data=static_cast<const int16_t*>(buffers[0]);
    int peak=0;
    for(int i=0;i<2*n;++i) {
        const int v=data[i];
        if(v< -2048 || v>2047) fail("IQ overflow before conversion");
        if(std::abs(v)>peak) peak=std::abs(v);
        out[i]=uint16_t(uint16_t(v)<<4);
    }
    const char* ptr=reinterpret_cast<const char*>(out);
    for(int remaining=n*4;remaining>0;) {
        const auto result=::write(state.fd,ptr,remaining);
        if(result<0 && errno==EINTR) continue;
        if(result<=0) fail("waveform write");
        remaining-=int(result); ptr+=result;
    }
    if(std::fprintf(state.table,"%d,%d,%d,%lu,%d,%d\n",state.count,sfn,slot,
            (unsigned long)tick,n,peak*16)<0) fail("index write");
    if(++state.count==state.limit) {
        if(std::fclose(state.table) || fsync(state.fd) || close(state.fd)) fail("close");
        std::fprintf(stderr,"TOA_FILE_OK first=%d slots=%d rate=%d\n",
            state.startSfn,state.limit,state.rate);
        std::fflush(nullptr);
        std::_Exit(0); // finite synthetic source, no device, no pending samples
    }
    return n;
}
} // namespace

extern "C" int device_init(openair0_device* dev, openair0_config_t* cfg) {
    const char *samples=getenv("TOALAB_WAVE"), *table=getenv("TOALAB_INDEX");
    const char *cycles=getenv("TOALAB_PERIODS"), *mhz=getenv("TOALAB_MHZ");
    if(!samples || !table || !cycles || !mhz || !cfg->sdr_addrs ||
        std::strcmp(cfg->sdr_addrs,"type=toalab-file") || dev->priv) fail("file mode required");
    const int width=std::atoi(mhz), periods=std::atoi(cycles);
    if((width!=20 && width!=40) || periods<1 || periods>512) fail("profile");
    state.rate=width==20?30720000:46080000;
    if(cfg->rx_num_channels!=1 || cfg->tx_num_channels!=1 ||
       std::abs(cfg->sample_rate-state.rate)>.5 ||
       std::abs(cfg->tx_freq[0]-(width==20?3604860000.:3604800000.))>=1.) {
        std::fprintf(stderr,"TOA_FILE_GEOMETRY rx=%d tx=%d fs=%f freq=%f\n",
            cfg->rx_num_channels,cfg->tx_num_channels,cfg->sample_rate,cfg->tx_freq[0]);
        fail("profile or channel count");
    }
    state.slotSize=state.rate/2000;
    state.readTick=uint64_t(state.rate)*10;
    state.limit=periods*40;
    state.fd=::open(samples,O_WRONLY|O_CREAT|O_EXCL|O_CLOEXEC,0600);
    state.table=std::fopen(table,"wx");
    if(!state.table || state.fd<0) fail("new output required");
    std::fprintf(state.table,"index,sfn,slot,virtual_tick,samples,peak\n");
    dev->type=USRP_B200_DEV;
    dev->priv=&state;
    dev->openair0_cfg=cfg;
    dev->trx_start_func=idle;
    dev->trx_get_stats_func=idle;
    dev->trx_reset_stats_func=idle;
    dev->trx_end_func=end;
    dev->trx_stop_func=idle;
    dev->trx_set_freq_func=settings;
    dev->trx_set_gains_func=settings;
    dev->trx_write_init=idle;
    dev->trx_write_func=write_slot;
    dev->trx_read_func=read_empty;
    std::fprintf(stderr,"TOA_FILE_INIT sc16 digital output, no radio\n");
    return 0;
}
