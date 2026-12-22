/* Workers only format messages in their own frame. The reader emits them
 * after the tracked candidate and preserves the original debug cadence. */
#include "scan_trace.h"
#include <stdint.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

static _Thread_local toa_scan_trace_t *sink;

void toa_trace_to(toa_scan_trace_t *target) {
    sink=target;
}

static int emit(const char *line) {
    /* Only the owner thread emits. nr_ssb_pbch_decode counts CRC failures,
       including those in the sequential tracking pass. */
    static _Thread_local uint32_t failures;
    if(strncmp(line,"pbch_grid: ",sizeof("pbch_grid: ")-1)==0 && failures%20U) return 0;
    if(strncmp(line,"pbch_bch: crc-fail ",sizeof("pbch_bch: crc-fail ")-1)==0) ++failures;
    return fputs(line,stdout)==EOF ? -1 : 0;
}

void toa_scan_log(const char *format, ...) {
    va_list args;
    va_start(args,format);
    if(sink) {
        if(sink->count>=TOA_SCAN_LINES) sink->failed=1;
        else {
            int n=vsnprintf(sink->lines[sink->count++],TOA_SCAN_LINE_BYTES,format,args);
            if(n<0 || n>=TOA_SCAN_LINE_BYTES) sink->failed=1;
        }
    } else {
        char line[TOA_SCAN_LINE_BYTES];
        int n=vsnprintf(line,sizeof(line),format,args);
        if(n<0 || n>=TOA_SCAN_LINE_BYTES || emit(line))
            fprintf(stderr,"replay: diagnostic log formatting failed\n");
    }
    va_end(args);
}

int toa_flush_trace(const toa_scan_trace_t *trace) {
    if(trace->failed) return -1;
    for(unsigned i=0;i<trace->count;i++)
        if(emit(trace->lines[i]))return -1;
    return 0;
}
