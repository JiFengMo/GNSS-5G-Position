"""Small NR BG2 single-code-block QPSK transport blocks for offline waveforms."""

import numpy as np
from py3gpp import nrCodeBlockSegmentLDPC, nrCRCEncode, nrDLSCHInfo, nrRateMatchLDPC
from py3gpp.nrDLSCHInfo import getZarray
from py3gpp.nrLDPCEncode import _check_cw, _encode_thangaraj, _load_basegraph

QPSK_RATES = (120, 157, 193, 251, 308, 379, 449, 526, 602, 679)


def encode_tb(data, rate, count, rv=0):
    info = nrDLSCHInfo(8 * len(data), rate)
    if info["BGN"] != 2 or info["C"] != 1 or info["CRC"] != "16":
        raise ValueError("only BG2 single-code-block transport blocks with CRC16 are supported")
    bits = np.unpackbits(np.frombuffer(data, dtype=np.uint8))
    block = nrCodeBlockSegmentLDPC(nrCRCEncode(bits, "16"), 2)[:, 0]
    # Select the lifting set from the actual Zc to avoid the BG2 set-selection
    # ambiguity in the py3gpp 0.6.0 public wrapper.
    z = info["Zc"]
    lifting_set = next(i for i, group in enumerate(getZarray()) if z in group)
    graph = _load_basegraph(lifting_set, 2)
    filler = block < 0
    codeword = _encode_thangaraj(graph, z, np.where(filler, 0, block))
    if not _check_cw(graph, z, codeword):
        raise ValueError("encoded BG2 block failed parity")
    codeword[:len(block)][filler] = -1
    return nrRateMatchLDPC(codeword[2 * z:, None], count, rv, "QPSK", 1).astype(np.uint8)
