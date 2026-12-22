#pragma once
#include <QByteArray>
#include <csignal>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <conio.h>
#else
#include <poll.h>
#include <unistd.h>
#include <cerrno>
#endif

namespace toa {
inline volatile std::sig_atomic_t interrupted=0;
inline void onInterrupt(int) { interrupted=1; }
inline bool controlBytes(QByteArray& buffer) {
    char data[2048];
#ifdef _WIN32
    auto in=GetStdHandle(STD_INPUT_HANDLE);
    if(!in || in==INVALID_HANDLE_VALUE) return false;
    if(GetFileType(in)==FILE_TYPE_CHAR) {
        while(_kbhit() && buffer.size()<8192) {
            int c=_getch();
            if(c==3) interrupted=1;
            else if(c==8) { if(!buffer.isEmpty()) buffer.chop(1); }
            else buffer+=c==13?'\n':char(c);
        }
        return true;
    }
    DWORD available=0,received=0;
    if(!PeekNamedPipe(in,nullptr,0,nullptr,&available,nullptr)) return false;
    if(!available) return true;
    if(!ReadFile(in,data,sizeof(data),&received,nullptr) || !received) return false;
#else
    pollfd p{STDIN_FILENO,POLLIN,0};
    const auto rc=::poll(&p,1,0);
    if(rc<0) return errno==EINTR;
    if(!rc) return true;
    const auto received=::read(STDIN_FILENO,data,sizeof(data));
    if(received<=0) return received<0 && (errno==EINTR || errno==EAGAIN);
#endif
    buffer.append(data,int(received));
    return true;
}
} // namespace toa
