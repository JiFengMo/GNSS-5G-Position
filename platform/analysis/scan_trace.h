#pragma once
#include <stddef.h>

enum { TOA_SCAN_LINES=24, TOA_SCAN_LINE_BYTES=768 };
typedef struct {
    unsigned count;
    int failed;
    char lines[TOA_SCAN_LINES][TOA_SCAN_LINE_BYTES];
} toa_scan_trace_t;

void toa_scan_log(const char *format, ...);
void toa_trace_to(toa_scan_trace_t *target);
int toa_flush_trace(const toa_scan_trace_t *trace);
