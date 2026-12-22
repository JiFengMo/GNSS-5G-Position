/* Build this small module against the UHD installation at the site.
 * This is the only translation unit that includes UHD or links to libuhd. */
#include "bridge.h"
#include <uhd.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct toa_board {
    uhd_usrp_handle radio;
    uhd_string_vector_handle found;
    uhd_rx_streamer_handle rx;
    uhd_rx_metadata_handle rxmd;
    uhd_tx_streamer_handle tx;
    uhd_async_metadata_handle event;
    uhd_sensor_value_handle sensor;
    int is_tx, streaming;
    char serial[40];
};

static int diagnostic(int code, const char *call, char *error) {
    char reason[512]={0};
    if(code>0) uhd_get_last_error(reason,sizeof(reason));
    snprintf(error,TOA_DIAG_SIZE,"%s (%d) %s",call,code,reason);
    return code ? code : -1;
}
#define TRY(call) do { const int result_=(int)(call); if(result_) return diagnostic(result_,#call,error); } while(0)
#define CHECK(cond,msg) do { if(!(cond)) return diagnostic(-1,(msg),error); } while(0)

static int version(char *buf) { return (int)uhd_get_version_string(buf,TOA_DIAG_SIZE); }
/* Discovery is an explicit user action, independent of capture. It never
 * makes a multi_usrp, changes a clock or starts a stream. */
static int find_boards(toa_probe *out,char *error) {
    uhd_string_vector_handle results=NULL;
    size_t size=0;
    memset(out,0,sizeof(*out));
    TRY(uhd_string_vector_make(&results));
    int rc=(int)uhd_usrp_find("type=b200",&results);
    if(!rc) rc=(int)uhd_string_vector_size(results,&size);
    if(!rc && size>TOA_MAX_BOARDS) rc=-1;
    for(size_t j=0;!rc && j<size;j++) {
        rc=(int)uhd_string_vector_at(results,j,out->address[j],sizeof(out->address[j])-1);
    }
    if(rc) diagnostic(rc,"B2xx discovery",error);
    int clean=(int)uhd_string_vector_free(&results);
    if(rc) return rc;
    if(clean) return diagnostic(clean,"release discovery results",error);
    out->count=(unsigned)size;
    return 0;
}
static int device_gain(toa_board *b,double target,double *actual,char *error) {
    const double limit=b->is_tx==2?70.:(b->is_tx==1?50.:76.);
    CHECK(isfinite(target) && target>=0 && target<=limit,"gain out of range");
    if(b->is_tx) {
        TRY(uhd_usrp_set_tx_gain(b->radio,target,0,""));
        TRY(uhd_usrp_get_tx_gain(b->radio,0,"",actual));
    } else {
        TRY(uhd_usrp_set_rx_gain(b->radio,target,0,""));
        TRY(uhd_usrp_get_rx_gain(b->radio,0,"",actual));
    }
    return 0;
}
static int locks(toa_board *b,int *reference,int *lo,char *error) {
    bool value=false;
    TRY(uhd_usrp_get_mboard_sensor(b->radio,"ref_locked",0,&b->sensor));
    TRY(uhd_sensor_value_to_bool(b->sensor,&value));
    *reference=value;
    if(b->is_tx) { TRY(uhd_usrp_get_tx_sensor(b->radio,"lo_locked",0,&b->sensor)); }
    else { TRY(uhd_usrp_get_rx_sensor(b->radio,"lo_locked",0,&b->sensor)); }
    TRY(uhd_sensor_value_to_bool(b->sensor,&value));
    *lo=value;
    return 0;
}
static int readback(toa_board *b,toa_readback *r,char *error) {
    toa_config *a=&r->actual;
    uhd_usrp_handle h=b->radio;
    size_t n=0;
    memset(r,0,sizeof(*r));
    a->tx=b->is_tx;
    memcpy(a->serial,b->serial,sizeof(a->serial));
    TRY(uhd_usrp_get_mboard_name(h,0,r->board,sizeof(r->board)));
    TRY(uhd_usrp_get_master_clock_rate(h,0,&a->master));
    TRY(uhd_usrp_get_clock_source(h,0,r->clock_source,sizeof(r->clock_source)));
    TRY(uhd_usrp_get_time_source(h,0,r->time_source,sizeof(r->time_source)));
    if(b->is_tx) {
        TRY(uhd_usrp_get_tx_rate(h,0,&a->rate));
        TRY(uhd_usrp_get_tx_freq(h,0,&a->frequency));
        TRY(uhd_usrp_get_tx_bandwidth(h,0,&a->bandwidth));
        TRY(uhd_usrp_get_tx_antenna(h,0,a->antenna,sizeof(a->antenna)));
        TRY(uhd_usrp_get_tx_gain(h,0,"",&a->gain));
        TRY(uhd_tx_streamer_max_num_samps(b->tx,&n));
    } else {
        TRY(uhd_usrp_get_rx_rate(h,0,&a->rate));
        TRY(uhd_usrp_get_rx_freq(h,0,&a->frequency));
        TRY(uhd_usrp_get_rx_bandwidth(h,0,&a->bandwidth));
        TRY(uhd_usrp_get_rx_antenna(h,0,a->antenna,sizeof(a->antenna)));
        TRY(uhd_usrp_get_rx_gain(h,0,"",&a->gain));
        TRY(uhd_rx_streamer_max_num_samps(b->rx,&n));
    }
    r->packet_samples=n;
    return locks(b,&r->reference,&r->lo,error);
}
static int device_open(toa_board **out,const toa_config *a,char *error) {
    CHECK(!*out && a && a->serial[0],"missing serial or duplicate open");
    CHECK(a->tx>=0 && a->tx<=2,"invalid radio direction");
    CHECK(a->tx ? a->recv_frames==0 : (a->recv_frames==64 || a->recv_frames==128 ||
           a->recv_frames==256 || a->recv_frames==512),"invalid RX transfer depth");
#ifdef _WIN32
    CHECK(a->tx!=2,"OAI TX requires a Linux base station");
#endif
    char args[192]={0},address[1024]={0},name[128]={0},token[64]={0};
    size_t count=0;
    snprintf(args,sizeof(args),"type=b200,serial=%s",a->serial);
    toa_board *b=calloc(1,sizeof(*b));
    CHECK(b,"allocation failed");
    *out=b; /* The caller closes *out on every error. */
    b->is_tx=a->tx;
    TRY(uhd_string_vector_make(&b->found));
    TRY(uhd_usrp_find(args,&b->found));
    TRY(uhd_string_vector_size(b->found,&count));
    CHECK(count==1,"expected one B210 matching requested serial");
    TRY(uhd_string_vector_at(b->found,0,address,sizeof(address)));
    snprintf(token,sizeof(token),"serial=%s",a->serial);
    const char *pos=strstr(address,token);
    CHECK(pos && (pos==address || pos[-1]==',') && (!pos[strlen(token)] || pos[strlen(token)]==','),
          "device address mismatch");
    memcpy(b->serial,a->serial,sizeof(b->serial));
    if(!a->tx) snprintf(args,sizeof(args),
        "type=b200,serial=%s,num_recv_frames=%u,recv_frame_size=16360",a->serial,a->recv_frames);
    TRY(uhd_usrp_make(&b->radio,args));
    uhd_usrp_handle h=b->radio;
    TRY(uhd_usrp_get_mboard_name(h,0,name,sizeof(name)));
    CHECK(strstr(name,"B210"),"expected B210");
    TRY(uhd_usrp_set_clock_source(h,"external",0));
    TRY(uhd_usrp_set_time_source(h,"external",0));
    TRY(uhd_usrp_set_master_clock_rate(h,a->master,0));
    char empty[]="",fmt[]="sc16";
    uhd_tune_request_t req={a->frequency,UHD_TUNE_REQUEST_POLICY_AUTO,0.,
                           UHD_TUNE_REQUEST_POLICY_AUTO,0.,empty};
    uhd_tune_result_t result={0};
    double actual=0.;
    size_t channel=0;
    uhd_stream_args_t stream={fmt,fmt,empty,&channel,1};
    if(a->tx) {
        TRY(uhd_usrp_set_tx_rate(h,a->rate,0));
        TRY(uhd_usrp_set_tx_freq(h,&req,0,&result));
        TRY(uhd_usrp_set_tx_antenna(h,a->antenna,0));
        TRY(uhd_usrp_set_tx_bandwidth(h,a->bandwidth,0));
    } else {
        TRY(uhd_usrp_set_rx_rate(h,a->rate,0));
        TRY(uhd_usrp_set_rx_freq(h,&req,0,&result));
        TRY(uhd_usrp_set_rx_antenna(h,a->antenna,0));
        TRY(uhd_usrp_set_rx_bandwidth(h,a->bandwidth,0));
        TRY(uhd_usrp_set_rx_agc(h,false,0));
    }
    if(device_gain(b,a->gain,&actual,error)) return -1;
    CHECK(fabs(actual-a->gain)<.02,"initial gain mismatch");
    TRY(uhd_sensor_value_make(&b->sensor));
    if(a->tx) {
        TRY(uhd_async_metadata_make(&b->event));
        TRY(uhd_tx_streamer_make(&b->tx));
        TRY(uhd_usrp_get_tx_stream(h,&stream,b->tx));
    } else {
        TRY(uhd_rx_metadata_make(&b->rxmd));
        TRY(uhd_rx_streamer_make(&b->rx));
        TRY(uhd_usrp_get_rx_stream(h,&stream,b->rx));
    }
    return 0;
}
static int device_time(toa_board *b,int pps,toa_time *stamp,char *error) {
    if(pps) { TRY(uhd_usrp_get_time_last_pps(b->radio,0,&stamp->full,&stamp->fraction)); }
    else { TRY(uhd_usrp_get_time_now(b->radio,0,&stamp->full,&stamp->fraction)); }
    return 0;
}
static int epoch(toa_board *b,int64_t seconds,char *error) {
    TRY(uhd_usrp_set_time_next_pps(b->radio,seconds,0.,0));
    return 0;
}
static int begin(toa_board *b,toa_time stamp,uint32_t samples,char *error) {
    CHECK(!b->is_tx && !b->streaming,"invalid RX sequence");
    CHECK(samples<0x10000000u,"finite RX length exceeds B2xx command field");
    const uhd_stream_cmd_t cmd={samples?UHD_STREAM_MODE_NUM_SAMPS_AND_DONE:UHD_STREAM_MODE_START_CONTINUOUS,
        samples,false,stamp.full,stamp.fraction};
    TRY(uhd_rx_streamer_issue_stream_cmd(b->rx,&cmd));
    b->streaming=1;
    return 0;
}
static int receive(toa_board *b,void *iq,int capacity,double timeout,toa_packet *p,char *error) {
    uhd_rx_metadata_error_code_t code;
    size_t n=0; bool timed=false,seq=false,eob=false;
    TRY(uhd_rx_streamer_recv(b->rx,&iq,(size_t)capacity,&b->rxmd,timeout,false,&n));
    TRY(uhd_rx_metadata_error_code(b->rxmd,&code));
    TRY(uhd_rx_metadata_has_time_spec(b->rxmd,&timed));
    TRY(uhd_rx_metadata_out_of_sequence(b->rxmd,&seq));
    TRY(uhd_rx_metadata_end_of_burst(b->rxmd,&eob));
    if(timed) { TRY(uhd_rx_metadata_time_spec(b->rxmd,&p->time.full,&p->time.fraction)); }
    p->count=(int)n; p->code=(int)code; p->has_time=timed; p->sequence=seq;
    p->eob=eob;
    if(eob) b->streaming=0;
    return 0;
}
static int send_timed(toa_board *b,const void *data,int count,toa_time stamp,int *sent,char *error) {
    CHECK(b->is_tx && data && count>0,"invalid TX operation");
    uhd_tx_metadata_handle md=NULL;
    size_t total=0;
    TRY(uhd_tx_metadata_make(&md,true,stamp.full,stamp.fraction,true,true));
    int64_t sec=0;
    double frac=0;
    int rc=(int)uhd_tx_metadata_time_spec(md,&sec,&frac);
    if(!rc && (sec!=stamp.full || fabs(frac-stamp.fraction)>1e-12)) rc=-1;
    if(!rc) rc=(int)uhd_tx_streamer_send(b->tx,&data,(size_t)count,&md,.15,&total);
    if(rc) diagnostic(rc,"send_timed",error);
    int cleanup=(int)uhd_tx_metadata_free(&md);
    *sent=(int)total;
    if(rc) return rc;
    if(cleanup) return diagnostic(cleanup,"uhd_tx_metadata_free",error);
    return 0;
}
static int status(toa_board *b,double timeout,toa_event *e,char *error) {
    bool valid=false,has_time=false;
    uhd_async_metadata_event_code_t code;
    size_t chan=0;
    memset(e,0,sizeof(*e));
    TRY(uhd_tx_streamer_recv_async_msg(b->tx,&b->event,timeout,&valid));
    if(!valid) return 0;
    TRY(uhd_async_metadata_event_code(b->event,&code));
    TRY(uhd_async_metadata_channel(b->event,&chan));
    TRY(uhd_async_metadata_has_time_spec(b->event,&has_time));
    if(has_time) { TRY(uhd_async_metadata_time_spec(b->event,&e->time.full,&e->time.fraction)); }
    e->code=(int)code; e->channel=(int)chan; e->has_time=(int)has_time;
    return 0;
}
static int device_close(toa_board **h,char *error) {
    toa_board *b=*h;
    if(!b) return 0;
    int rc=0;
    /* Keep the last native operation even if a driver fault is fatal.
       Never let a diagnostic error short-circuit remaining releases. */
#define RELEASE(call) do { \
    fprintf(stderr,"[ToA] begin %s\n",#call); fflush(stderr); \
    const int e_=(int)(call); \
    fprintf(stderr,"[ToA] end %s rc=%d\n",#call,e_); fflush(stderr); \
    if(e_ && !rc) rc=diagnostic(e_,#call,error); \
} while(0)
    if(b->streaming && b->rx) {
        const uhd_stream_cmd_t cmd={UHD_STREAM_MODE_STOP_CONTINUOUS,0,true,0,0};
        RELEASE(uhd_rx_streamer_issue_stream_cmd(b->rx,&cmd));
    }
    if(b->rxmd) RELEASE(uhd_rx_metadata_free(&b->rxmd));
    if(b->event) RELEASE(uhd_async_metadata_free(&b->event));
    if(b->rx) RELEASE(uhd_rx_streamer_free(&b->rx));
    if(b->tx) RELEASE(uhd_tx_streamer_free(&b->tx));
    if(b->sensor) RELEASE(uhd_sensor_value_free(&b->sensor));
    if(b->radio) RELEASE(uhd_usrp_free(&b->radio));
    if(b->found) RELEASE(uhd_string_vector_free(&b->found));
    free(b);
    *h=NULL;
    return rc;
}
#ifdef _WIN32
__declspec(dllexport)
#else
__attribute__((visibility("default")))
#endif
const toa_api *toa_radio_api(void) {
    static const toa_api api={TOA_DRIVER_ABI,version,device_open,readback,device_time,epoch,begin,
                              receive,device_gain,send_timed,status,locks,device_close,find_boards};
    return &api;
}
