/* Pure numerical tests for the finite recorder's UHD timestamp conversion. */
#include "b1c_capture_ticks.h"
#include <stdio.h>

#define CHECK(expr) do { if(!(expr)){ \
  fprintf(stderr,"Line %d: %s\n",__LINE__,#expr);return 1; \
} } while(0)

/* Generate split timestamps from an independent integer master-clock counter.
 * One complex sample is eight master-clock ticks in the single B210 profile. */
static int stamp(b1_capture_origin_t* origin,double fs,uint64_t master_tick,uint64_t* out)
{
  const double seconds=master_tick/(8*fs);
  const int64_t full=(int64_t)seconds;
  return b1_capture_tick(origin,fs,full,seconds-full,out);
}

int main(void)
{
  const double rates[]={4092000,4092000.0037,4091999.9963};
  for(unsigned k=0;k<sizeof(rates)/sizeof(rates[0]);++k){
    const double fs=rates[k];
    for(unsigned phase=0;phase<8;++phase){
      b1_capture_origin_t origin={0};
      const uint64_t first=8*(uint64_t)llround(.203*fs)+phase;
      uint64_t base,tick;
      CHECK(!stamp(&origin,fs,first,&base));
      CHECK(base>=first/8 && base<=first/8+1);
      for(uint64_t n=65536;n<300*fs;n+=65536){
        const uint64_t master=first+8*n;
        CHECK(!stamp(&origin,fs,master,&tick));
        CHECK(tick==base+n);
        /* A genuine skipped sample or a repeated sample must remain visible
         * to the capture loop's exact packet.tick == origin + count check. */
        CHECK(!stamp(&origin,fs,master+8,&tick));
        CHECK(tick==base+n+1);
        CHECK(!stamp(&origin,fs,master-8,&tick));
        CHECK(tick==base+n-1);
      }
    }
  }
  b1_capture_origin_t origin={0};
  uint64_t tick,base;
  CHECK(b1_capture_tick(&origin,4092000,0,NAN,&tick)!=0);
  CHECK(b1_capture_tick(&origin,4092000,-1,.1,&tick)!=0);
  CHECK(b1_capture_tick(&origin,4092000,INT64_MAX,0,&tick)!=0);
  CHECK(!origin.initialized);
  CHECK(!b1_capture_tick(&origin,4092000,INT64_C(3000000000),.75,&base));
  CHECK(base>UINT64_C(9007199254740992));
  CHECK(!b1_capture_tick(&origin,4092000,INT64_C(3000000000),.75+1./4092000,&tick));
  CHECK(tick==base+1);
  CHECK(b1_capture_tick(&origin,4092000,INT64_C(3000000000),.75-1./4092000,&tick)!=0);
  CHECK(b1_capture_tick(&origin,4092000,INT64_MAX,0,&tick)!=0);
  puts("PASS: fractional starts, continuous 300 s streams and exact +/-1 sample offsets");
  return 0;
}
