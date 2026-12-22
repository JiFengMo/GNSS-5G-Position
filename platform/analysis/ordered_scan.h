/* Included by the private replay translation unit. Blind scans have no
 * dependence on track state. Keep every search and join on the original
 * timeline before estimating any delay. The serial path remains available. */
#pragma once
#include <pthread.h>
#include "scan_trace.h"

enum { toa_scan_max_workers=16 };

typedef struct {
    replay_input_t input;
    uint64_t begin;
    c16_t *samples,*padded;
    nr_sync_state_t candidates[replay_search_hits];
    int valid[replay_search_hits],done,failed;
    toa_scan_trace_t traces[replay_search_hits];
} toa_scan_item;

typedef struct {
    pthread_mutex_t lock;
    pthread_cond_t ready,completed;
    toa_scan_item *items;
    unsigned depth;
    uint64_t taken,submitted;
    int stopping;
} toa_scan_queue;

/* File seeks and input boundary checks stay on the owner thread. These
 * samples have exactly the same padding as read_ssb in replay_toa_iq.c. */
static int toa_preload(const replay_input_t *source,toa_scan_item *work,uint64_t begin,
                       uint32_t step,uint32_t overlap) {
    uint32_t prefix=begin>=overlap?overlap:0U;
    uint64_t offset=begin-prefix;
    uint32_t count=available(source,offset,prefix+step+overlap);
    uint32_t radius=NR_SSB_LPF_RADIUS;
    uint32_t left=offset<radius?(uint32_t)offset:radius;
    uint32_t right=available(source,offset+count,radius);
    replay_input_t raw=*source;
    memset(work->padded,0,(radius-left)*sizeof(c16_t));
    memset(work->padded+radius+count+right,0,(radius-right)*sizeof(c16_t));
    if(replay_read(&raw,offset-left,count+left+right,work->padded+radius-left))return -1;
    work->begin=begin;
    work->input=*source;
    work->input.file=NULL; /* Workers never access the shared file. */
    work->input.block.abs_samp0=raw.block.abs_samp0+left;
    work->input.block.ts_first=raw.block.ts_first+left;
    work->input.block.nsamps=count;
    work->input.block.rx[0]=work->samples;
    work->failed=work->done=0;
    for(unsigned i=0;i<replay_search_hits;i++) {
        work->valid[i]=0;
        work->traces[i].failed=0;
        work->traces[i].count=0;
    }
    return 0;
}

static void toa_blind_scan(toa_scan_item *work) {
    nr_iq_block_t *block=&work->input.block;
    if(nr_ssb_lpf(work->padded,block->nsamps,work->samples)) {
        work->failed=1;
        return;
    }
    nr_pss_hit_t hits[replay_search_hits]={0};
    if(nr_ssb_pss_search(block,hits,replay_search_hits)!=0) return;
    for(unsigned i=0;i<replay_search_hits;i++) {
        nr_sync_state_t *c=&work->candidates[i];
        if(hits[i].metric<=0.f || nr_ssb_refine_sync(block,&hits[i],c)) continue;
        toa_trace_to(&work->traces[i]);
        const int rc=nr_ssb_pbch_decode(block,c);
        toa_trace_to(NULL);
        work->valid[i]=rc==0 && c->pbch_ok && c->mib_ok &&
                       (int64_t)c->coarse_offset_samp+c->cum_tracking_shift_samp>=0;
    }
}

static void *toa_scan_worker(void *opaque) {
    toa_scan_queue *q=opaque;
    for(;;) {
        pthread_mutex_lock(&q->lock);
        while(!q->stopping && q->submitted==q->taken)
            pthread_cond_wait(&q->ready,&q->lock);
        if(q->stopping) {
            pthread_mutex_unlock(&q->lock);
            return NULL;
        }
        toa_scan_item *item=q->items+(q->taken++%q->depth);
        pthread_mutex_unlock(&q->lock);
        toa_blind_scan(item);
        pthread_mutex_lock(&q->lock);
        item->done=1;
        pthread_cond_signal(&q->completed);
        pthread_mutex_unlock(&q->lock);
    }
}

/* Preserve predicted-first ownership, missed-period handling and hit order.
 * Never advance the tracking state based on the worker completion order. */
static int toa_commit_scan(toa_scan_item *work,replay_track_t *track,const char *epoch,
                           uint32_t step,uint32_t burst,unsigned *observations) {
    replay_input_t *input=&work->input;
    uint64_t begin=work->begin;
    if(work->failed) {
        fprintf(stderr,"replay_toa: ssb_lpf overflow near file_sample=%" PRIu64 "\n",
                input->block.abs_samp0-input->origin);
        return -1;
    }
    replay_ssb_id_t event[replay_max_events];
    size_t emitted=0;
    for(unsigned n=0;n<2U && track->next_cp && track->next_rx<begin+step &&
        track->next_cp+burst<=input->samples;++n) {
        nr_sync_state_t candidate;
        ++track->attempts;
        if(!decode_prediction(input,track,&candidate) &&
           report_toa_rx(input,&candidate,epoch,begin,step,event,&emitted,track,1)) {
            ++*observations;
            ++track->accepted;
        } else if(++track->misses>=4U) {
            track->next_cp=0;
            ++track->lost;
        } else {
            track->next_cp+=track->period;
            track->next_rx+=track->period;
        }
    }
    for(unsigned i=0;i<replay_search_hits;i++) {
        if(toa_flush_trace(&work->traces[i])) {
            fprintf(stderr,"replay_toa: diagnostic output error\n");
            return -1;
        }
        if(work->valid[i])
            *observations+=report_toa_rx(input,&work->candidates[i],epoch,begin,step,event,&emitted,track,0);
    }
    return 0;
}

static int toa_scan_ordered(const replay_input_t *source,const char *epoch,int first_path,unsigned jobs) {
    const uint32_t step=(uint32_t)source->origin;
    const uint32_t burst=nr_v0_ssb_burst_len_fs(source->block.fs_hz);
    const uint32_t overlap=burst+16U;
    const size_t capacity=(size_t)step+2U*overlap;
    if(!step || step>1536000U || !jobs || jobs>toa_scan_max_workers || !source->hardware_time_valid ||
       source->legacy_prefix || source->ssb_period_ms!=20U)return 1;
    uint64_t nframes=(source->samples+step-1)/step;
    if(nframes<jobs)jobs=(unsigned)nframes;
    if(!jobs)return 2;
    toa_scan_queue q={.depth=2*jobs};
    pthread_t threads[toa_scan_max_workers];
    pthread_attr_t attr;
    unsigned live=0,observations=0;
    uint64_t consumed=0;
    int rc=1;
    int mutex_ok=0,ready_ok=0,complete_ok=0,attr_ok=0;
    replay_track_t track={.first_path=first_path,
        .period=(uint64_t)llround(source->block.fs_hz*source->ssb_period_ms/1000.0)};
    q.items=calloc(q.depth,sizeof(*q.items));
    if(!q.items)goto finish;
    for(unsigned i=0;i<q.depth;i++) {
        toa_scan_item *p=q.items+i;
        p->samples=malloc(capacity*sizeof(c16_t));
        p->padded=malloc((capacity+2U*NR_SSB_LPF_RADIUS)*sizeof(c16_t));
        if(!p->padded || !p->samples)goto finish;
    }
    if(pthread_mutex_init(&q.lock,NULL))goto finish;
    mutex_ok=1;
    if(pthread_cond_init(&q.ready,NULL))goto finish;
    ready_ok=1;
    if(pthread_cond_init(&q.completed,NULL))goto finish;
    complete_ok=1;
    if(pthread_attr_init(&attr))goto finish;
    attr_ok=1;
    if(pthread_attr_setstacksize(&attr,8U<<20))goto finish;
    for(;live<jobs;live++)
        if(pthread_create(&threads[live],&attr,toa_scan_worker,&q))goto finish;

    while(consumed<nframes) {
        /* Only this thread changes submitted. A slot is reused only after all
           candidate outputs from the previous frame in that slot are committed. */
        while(q.submitted<nframes && q.submitted-consumed<q.depth) {
            toa_scan_item *p=q.items+(q.submitted%q.depth);
            if(toa_preload(source,p,q.submitted*step,step,overlap))goto finish;
            pthread_mutex_lock(&q.lock);
            ++q.submitted;
            pthread_cond_signal(&q.ready);
            pthread_mutex_unlock(&q.lock);
        }
        toa_scan_item *p=q.items+(consumed%q.depth);
        pthread_mutex_lock(&q.lock);
        while(!p->done)pthread_cond_wait(&q.completed,&q.lock);
        pthread_mutex_unlock(&q.lock);
        if(p->begin!=consumed*step || toa_commit_scan(p,&track,epoch,step,burst,&observations))
            goto finish;
        ++consumed;
    }
    printf("replay_tracking: attempts=%u accepted=%u lost=%u\n",track.attempts,track.accepted,track.lost);
    printf("replay_toa: observations=%u\n",observations);
    rc=observations?0:2;
finish:
    if(live) {
        pthread_mutex_lock(&q.lock);
        q.stopping=1;
        pthread_cond_broadcast(&q.ready);
        pthread_mutex_unlock(&q.lock);
        for(unsigned j=0;j<live;j++)if(pthread_join(threads[j],NULL))abort();
    }
    if(attr_ok)pthread_attr_destroy(&attr);
    if(complete_ok)pthread_cond_destroy(&q.completed);
    if(ready_ok)pthread_cond_destroy(&q.ready);
    if(mutex_ok)pthread_mutex_destroy(&q.lock);
    if(q.items)for(unsigned i=0;i<q.depth;i++) {
        free(q.items[i].samples);
        free(q.items[i].padded);
    }
    free(q.items);
    if(rc==1)fprintf(stderr,"replay_toa: ordered scan stopped at frame %" PRIu64 "\n",consumed);
    return rc;
}
