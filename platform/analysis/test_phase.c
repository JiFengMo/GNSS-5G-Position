#include "phase_ssb.h"
#include <stdio.h>
#define CHECK(a) do {if(!(a)){fprintf(stderr,"line %d\n",__LINE__);return 1;}} while(0)
int main(void)
{
    enum {n=NR_SSB_RE_ROWS*NR_SSB_RE_COLS};
    cf32_t h[n];
    unsigned char mask[n];
    nr_chest_t c={.h_ls=h,.valid_re=mask,.n_re=n};
    const double fs=15360000.,scs=30000.;
    for(int step=-24;step<=24;step++) {
        const double actual=step*.386239;
        for(int r=0;r<NR_SSB_RE_ROWS;r++) {
            for(int k=0;k<NR_SSB_RE_COLS;k++) {
                const int i=r*NR_SSB_RE_COLS+k;
                mask[i]=r==0?(k>=56 && k<=182):(r==2?(k%4==0 || (k>=56 && k<=182)):1);
                const double phase=1.7*r-2.*acos(-1.)*(k-120)*scs/fs*actual;
                h[i]=(cf32_t){(float)((r+1)*cos(phase)),(float)((r+1)*sin(phase))};
            }
        }
        for(int j=-2;j<=2;j++) {
            double seed=actual+(double)j*.214;
            ssb_slope_t z=ssb_grouped_phase(&c,fs,scs,seed);
            CHECK(!strcmp(z.status,"ok") && z.coherence>.999999 && z.groups>20);
            CHECK(fabs(seed+z.correction-actual)<2.e-5);
        }
        CHECK(strcmp(ssb_grouped_phase(&c,fs,scs,actual+2.4).status,"ok"));
    }
    h[101].r=NAN;
    CHECK(!strcmp(ssb_grouped_phase(&c,fs,scs,0.).status,"invalid"));
    memset(mask,0,n);
    CHECK(!strcmp(ssb_grouped_phase(&c,fs,scs,0.).status,"sparse"));
    CHECK(!strcmp(ssb_grouped_phase(NULL,fs,scs,0.).status,"invalid"));
    puts("SSB phase sign, independent symbol phase, missing RE, invalid and bounded fits passed");
    return 0;
}
