#pragma once
/* Grouped phase regression as in tools/toa_estimators.py, using the actual
 * SSB LS masks. Each OFDM symbol gets its own phase intercept. Units are
 * samples in the 15.36 MHz decoder view, never samples of the RF capture. */
#include "nr_pos_types.h"
#include <math.h>
#include <string.h>

typedef struct {
    const char *status;
    double correction,coherence,gate;
    int groups;
} ssb_slope_t;

static ssb_slope_t ssb_grouped_phase(const nr_chest_t *channel,double fs,double spacing,double main)
{
    enum { rows=NR_SSB_RE_ROWS, cols=NR_SSB_RE_COLS, width=20, buckets=(cols+width-1)/width };
    ssb_slope_t out={"invalid",0.,0.,0.,0};
    if(!channel || !channel->h_ls || !channel->valid_re || channel->n_re<rows*cols ||
       !isfinite(main) || !isfinite(fs) || !isfinite(spacing) || spacing<=0. || fs<cols*spacing)
        return out;
    const double pi=acos(-1.);
    const double resolution=fs/(cols*spacing);
    const double step=2.*pi*spacing/fs;
    double sum_xx=0.,sum_xy=0.,power=0.;
    int valid_re=0;
    for(int s=0;s<rows;s++) {
        double x[buckets],y[buckets],w[buckets];
        double wsum=0.,xsum=0.,ysum=0.,previous=0.;
        int kept=0;
        for(int first=0;first<cols;first+=width) {
            double u=0.,v=0.,omega=0.;
            int n=0;
            for(int k=first;k<first+width && k<cols;k++) {
                int j=s*cols+k;
                if(!channel->valid_re[j]) continue;
                const cf32_t h=channel->h_ls[j];
                if(!isfinite(h.r) || !isfinite(h.i)) return out;
                const double a=(k-cols/2)*step;
                const double co=cos(a*main),si=sin(a*main);
                u+=h.r*co-h.i*si;
                v+=h.r*si+h.i*co;
                power+=(double)h.r*h.r+(double)h.i*h.i;
                omega+=a;
                n++;
            }
            valid_re+=n;
            if(!n || (u==0. && v==0.)) continue;
            x[kept]=omega/n;
            double angle=atan2(v,u);
            if(kept) angle=previous+remainder(angle-previous,2.*pi);
            y[kept]=previous=angle;
            w[kept]=(u*u+v*v)/n;
            wsum+=w[kept];
            xsum+=x[kept]*w[kept];
            ysum+=y[kept]*w[kept];
            kept++;
        }
        out.groups+=kept;
        if(kept<3 || !(wsum>0.)) {out.status="sparse";return out;}
        const double center=xsum/wsum,az=ysum/wsum;
        for(int k=0;k<kept;k++) {
            const double dx=x[k]-center;
            sum_xx+=w[k]*dx*dx;
            sum_xy+=w[k]*dx*(y[k]-az);
        }
    }
    if(!(sum_xx>0.) || !(power>0.) || !isfinite(sum_xy/sum_xx)) return out;
    out.correction=-sum_xy/sum_xx;
    double coherent=0.;
    for(int s=0;s<rows;s++) {
        double r=0.,i=0.;
        int n=0;
        for(int k=0;k<cols;k++) {
            int j=s*cols+k;
            if(!channel->valid_re[j]) continue;
            const cf32_t h=channel->h_ls[j];
            const double a=(k-cols/2)*step*(main+out.correction);
            r+=h.r*cos(a)-h.i*sin(a);
            i+=h.i*cos(a)+h.r*sin(a);
            n++;
        }
        coherent+=(r*r+i*i)/n;
    }
    /* This empirical screen is an engineering diagnostic. No probability
     * of correct path selection follows from the screen in multipath. */
    const double t=log(1.e4*3.);
    out.coherence=fmin(1.,coherent/power);
    out.gate=(rows+sqrt(2.*rows*t)+t)/valid_re;
    out.status=fabs(out.correction)>=resolution?"outside_peak":
               out.coherence<out.gate?"low_coherence":"ok";
    return out;
}
