#pragma once
/* Small, versioned C ABI. One handle owns one channel on one B210.
 * No C++ runtime objects cross the module or UHD boundary. */
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
#define TOA_DRIVER_ABI 4
#define TOA_MAX_BOARDS 32
typedef struct {
    unsigned count;
    char address[TOA_MAX_BOARDS][1024];
} toa_probe;
#define TOA_DIAG_SIZE 1024
struct toa_board;
typedef struct toa_board toa_board;
typedef struct {
    double rate, master, frequency, bandwidth, gain;
    int tx;
    unsigned int recv_frames;
    char antenna[32], serial[40];
} toa_config;
typedef struct {
    toa_config actual;
    int reference, lo;
    char board[128], clock_source[64], time_source[64];
    uint64_t packet_samples;
} toa_readback;
typedef struct {
    int64_t full;
    double fraction;
} toa_time;
typedef struct {
    int count, code, has_time, sequence, eob;
    toa_time time;
} toa_packet;
typedef struct {
    int code, channel, has_time;
    toa_time time;
} toa_event;
typedef struct {
    int abi;
    int (*version)(char*);
    int (*open)(toa_board**, const toa_config*,char*);
    int (*readback)(toa_board*,toa_readback*,char*);
    int (*time)(toa_board*,int,toa_time*,char*);
    int (*epoch)(toa_board*,int64_t,char*);
    int (*begin)(toa_board*,toa_time,uint32_t,char*);
    int (*receive)(toa_board*,void*,int,double,toa_packet*,char*);
    int (*gain)(toa_board*,double,double*,char*);
    int (*send)(toa_board*,const void*,int,toa_time,int*,char*);
    int (*status)(toa_board*,double,toa_event*,char*);
    int (*locks)(toa_board*,int*,int*,char*);
    int (*close)(toa_board**,char*);
    int (*find)(toa_probe*,char*);
} toa_api;
typedef const toa_api* (*toa_loader)(void);
#ifdef __cplusplus
}
#endif
