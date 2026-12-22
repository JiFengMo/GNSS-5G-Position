#include "transport/b210_read.h"
#include <stdio.h>
#define CHECK(c) do{if(!(c)) {fprintf(stderr,"line %d %s\n",__LINE__,#c);return 1;}}while(0)
int main(void)
{
    static struct toa_read_slot slot;
    unsigned char dst[TOA_B210_USB_LIMIT+2];
    CHECK(toa_use_pipe(1,0x2500,0x20,2,0x86,1,1));
    for(int ep=0;ep<256;ep++) if(ep!=0x86) CHECK(!toa_use_pipe(1,0x2500,0x20,2,ep,1,1));
    CHECK(!toa_use_pipe(0,0x2500,0x20,2,0x86,1,1));
    CHECK(!toa_use_pipe(1,0x2500,0x20,2,0x86,0,1));
    CHECK(!toa_use_pipe(1,0x2500,0x20,2,0x86,1,0));
    CHECK(!toa_use_pipe(1,0x2500,0x20,1,0x86,1,1));
    CHECK(!toa_use_pipe(1,0x2500,0x21,2,0x86,1,1));
    CHECK(!toa_use_pipe(1,0x1000,0x20,2,0x86,1,1));
    for(unsigned i=0;i<sizeof(slot.data);i++) slot.data[i]=(unsigned char)(131*i+11);
    CHECK(!toa_prepare_read(&slot,-1) && !toa_prepare_read(&slot,0));
    CHECK(!toa_prepare_read(&slot,16385));
    for(int n=1;n<=16384;n++) {
        unsigned size=toa_prepare_read(&slot,n);
        CHECK(size>= (unsigned)n && size<=16384 && size%1024==0 && size-(unsigned)n<1024);
        memset(dst,0xa5,sizeof(dst));
        CHECK(toa_finish_read(&slot,dst+1,n,n)==0);
        CHECK(dst[0]==0xa5 && dst[n+1]==0xa5 && !memcmp(slot.data,dst+1,n));
        CHECK(toa_finish_read(&slot,dst+1,n,n)!=0);
    }
    for(unsigned n=0;n<=16384;n++) {
        CHECK(toa_prepare_read(&slot,16360)==16384);
        memset(dst,0x93,sizeof(dst));
        int status=toa_finish_read(&slot,dst+1,16360,n);
        if(n<=16360) {
            CHECK(status==0 && !memcmp(slot.data,dst+1,n));
            CHECK(dst[n+1]==0x93);
        } else CHECK(status!=0 && dst[1]==0x93);
        CHECK(dst[0]==0x93 && dst[16361]==0x93);
    }
    puts("B210 IN only: length, short read, contents, complete packet and overflow checks passed");
    return 0;
}
