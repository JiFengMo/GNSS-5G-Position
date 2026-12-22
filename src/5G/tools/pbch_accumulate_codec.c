/* Offline adapter for the 30 kHz, PCI 0, SSB index 0 measurement profile.
 * Only fixed-size buffers cross the Python boundary. No RF or timestamp APIs. */
#include "nr_pos_api.h"

int pbch_templates(float pss[127], float sss[127], float re[144], float im[144])
{
    nr_v0_pss_build_fd(0, pss, 127);
    nr_v0_sss_build_fd(0, 0, sss, 127);
    return nr_v0_pbch_dmrs_build(0, 0, 0, re, im, 144);
}

int pbch_mask_bank(uint8_t bits[1024][864])
{
    /* The encoder takes the high six SFN bits in the MIB. The other fields
     * cancel between two codewords if the broadcast configuration is fixed. */
    for (uint32_t frame = 0; frame < 1024; ++frame) {
        const uint32_t mib = (frame >> 4) << 17;
        if (nr_pbch_bch_encode(0, 0, frame, 0, mib, bits[frame], 864) != 864)
            return -1;
    }
    return 0;
}

int pbch_decode_group(const float llr[864], uint32_t output[4])
{
    nr_sync_state_t sync = {0};
    sync.pbch_lmax = 8;
    if (nr_pbch_bch_decode(llr, 864, &sync) != 0 || !sync.mib_ok)
        return -1;
    output[0] = sync.sfn;
    output[1] = sync.mib_payload;
    output[2] = sync.mib.half_frame_bit;
    output[3] = sync.mib.ssb_subcarrier_offset_full;
    return 0;
}
