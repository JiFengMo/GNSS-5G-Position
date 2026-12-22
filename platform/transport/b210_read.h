/* Optional application-local libusb build for a single B210 IN data endpoint.
 * This file is compiled into the Windows backend, not into libuhd.
 * SPDX-License-Identifier: LGPL-2.1-or-later
 */
#ifndef TOA_B210_READ_H
#define TOA_B210_READ_H
#include <stdint.h>
#include <string.h>

#define TOA_B210_USB_LIMIT 16384u
#define TOA_B210_USB_PACKET 1024u
struct toa_read_slot {
    unsigned char data[TOA_B210_USB_LIMIT];
    unsigned int capacity;
};
static inline int toa_use_pipe(int enabled, unsigned vendor, unsigned product,
                              unsigned iface, unsigned ep, int superspeed, int winusb)
{
    return enabled && vendor == 0x2500 && product == 0x0020 &&
           iface == 2 && ep == 0x86 && superspeed && winusb;
}
static inline unsigned toa_prepare_read(struct toa_read_slot *slot, int payload)
{
    slot->capacity = 0;
    if (payload <= 0 || (unsigned)payload > TOA_B210_USB_LIMIT) return 0;
    slot->capacity = (unsigned)payload;
    return (slot->capacity + TOA_B210_USB_PACKET - 1u) & ~(TOA_B210_USB_PACKET - 1u);
}
/* WinUSB may complete with a short packet. The alignment padding belongs
 * only to the transport request, and is never included in a UHD frame. */
static inline int toa_finish_read(struct toa_read_slot *slot, unsigned char *dst,
                                  int payload, unsigned long actual)
{
    const unsigned cap = slot->capacity;
    slot->capacity = 0;
    if (!dst || !cap || cap > TOA_B210_USB_LIMIT || payload <= 0 ||
        (unsigned)payload != cap || actual > cap) return -1;
    memcpy(dst,slot->data,(size_t)actual);
    return 0;
}
#endif
