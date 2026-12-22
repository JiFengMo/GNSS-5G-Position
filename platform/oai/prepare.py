"""Build a file-only OAI downlink generator from an installed, pinned donor.

No checkout, reset, submodule operation or build in the supplied repository.
Only the private clone is modified. No USRP is opened.
"""
from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

KIT = Path(__file__).resolve().parent
HEAD = "3440c9a1c19ddf50df57e1eb3e6d418a20f1bef8"
RU = "executables/nr-ru.c"
PHY = "openair1/SCHED_NR/phy_procedures_nr_gNB.c"
DRIVER = "radio/USRP/usrp_lib.cpp"
CONF = "targets/PROJECTS/GENERIC-NR-5GC/CONF/gnb.sa.band78.fr1.24PRB.usrpb210.conf"
FILES = {
    RU: "67c5b0a7be5ce6c36a4585518ae0bb01ed21e530a0eb417920619abb3c11a729",
    PHY: "9bb5ec0bed9e295caa55bf899bac73cf1d4ada158207fd214478a5bf5c606523",
    DRIVER: "c654673ea30c5938e4f95ab54f47ca8c89505bff18c04b45163081bf8dd7e73c",
    CONF: "926199ce5ad1e4aa8750139a4ab766ee17407fe5e934afb99f557927407e8491",
}
MODULES = ["nr-softmodem", "oai_usrpdevif", "params_libconfig", "coding", "dfts", "ldpc", "ldpc_orig"]


def check(ok, text):
    if not ok:
        raise ValueError(text)


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def once(src, before, after):
    check(src.count(before) == 1, f"ambiguous splice {before[:64]}")
    return src.replace(before, after)


def transform(ru, phy):
    ru = once(ru, "const int flags = flags_burst | (flags_gpio << 4);",
        """AssertFatal(ru->idx == 0 && ru->nb_tx == 1 && sf_extension == 0 &&
              fp->numerology_index == 1 && slot >= 0 && slot < 20,
              "TOA_FILE_ERROR RU shape\\n");
  const int flags = (int)(((unsigned)(frame & 1023) << 17) | ((unsigned)slot << 27));""")
    anchor = '#include "PHY/log_tools.h"'
    phy = once(phy, anchor, anchor + """
#include "common/utils/toalab_grid.h"
#include <stdlib.h>

static int lab_width(void)
{
  return atoi(getenv("TOALAB_MHZ") ? getenv("TOALAB_MHZ") : "0");
}
static int lab_pilot(int frame, int slot)
{
  const char *enable = getenv("TOALAB_PRS");
  return enable && !strcmp(enable, "1") && !(frame & 1) && slot == 3;
}
""")
    anchor = "  // Check for PRS slot"
    phy = once(phy, anchor, """  if (lab_pilot(frame, slot)) {
    AssertFatal(gNB->prs_vars.NumPRSResources == 0 && msgTx->num_pdsch_slot == 0,
                "TOA_FILE_ERROR unexpected PRS or PDSCH in pilot slot\\n");
    for (int j = 0; j < NR_SYMBOLS_PER_SLOT; ++j)
      AssertFatal(!msgTx->csirs_pdu[j].active, "TOA_FILE_ERROR CSI-RS collision\\n");
  }

""" + anchor)
    anchor = "  //apply the OFDM symbol rotation here"
    phy = once(phy, anchor, """  if (lab_pilot(frame, slot)) {
    const int mhz = lab_width();
    const toa_wide_profile *p = toa_wide_get(mhz);
    AssertFatal(p && fp->ofdm_symbol_size == p->nfft &&
        fp->N_RB_DL == (mhz==40 ? 106 : 51) && fp->symbols_per_slot == 14 &&
        fp->nb_prefix_samples == p->nfft*9/128 && fp->nb_prefix_samples0 == p->nfft*11/128 &&
        fp->first_carrier_offset == p->nfft + p->point_a_bin &&
        fp->slots_per_frame == 20 && fp->samples_per_slot_wCP == 14*p->nfft &&
        cfg->cell_config.phy_cell_id.value == 0 && cfg->carrier_config.num_tx_ant.value == 1 &&
        nr_slot_select(cfg, frame, slot) == NR_DOWNLINK_SLOT && gNB->common_vars.num_beams_period == 1,
        "TOA_FILE_ERROR unexpected frequency grid\\n");
    const int mapped = toa_wide_prs_grid(&gNB->common_vars.txdataF[0][0][txdataF_offset],
        14*p->nfft,p->nfft,mhz,frame&1023,slot);
    AssertFatal(mapped == 12*p->rb, "TOA_FILE_ERROR comb allocation mismatch %d\\n", mapped);
    LOG_I(PHY,"TOA_FILE_PRS sfn=%d rb=%d q=%d re=%d amp=%d\\n",frame&1023,p->rb,p->q,mapped,gNB->TX_AMP);
  }

""" + anchor)
    anchor = "  // clearing beam information"
    # Verify the SSB location in the PHY, separately from the RU slot index.
    anchor = "// clearing beam information"
    location = phy.index(anchor)
    end = phy.rindex("}", 0, location)
    phy = phy[:end] + """  AssertFatal(ssb_index == 0 && ssb_start_symbol == 2 && slot == 0 && !(frame&1) && n_hf == 0 &&
              fp->ssb_start_subcarrier == (lab_width()==40 ? 516 : 184),
              "TOA_FILE_ERROR unexpected SSB allocation\\n");
  LOG_I(PHY,"TOA_FILE_SSB sfn=%d amp=%d\\n",frame&1023,gNB->TX_AMP);
""" + phy[end:]
    return ru, phy


def configuration(original, width):
    check(width in (20, 40), "unsupported width")
    nrb = 106 if width == 40 else 51
    point = 639048 if width == 40 else 639712
    for key, before, after in [
        ("dl_absoluteFrequencyPointA", 640000, point),
        ("dl_carrierBandwidth", 24, nrb), ("ul_carrierBandwidth", 24, nrb),
        ("initialDLBWPlocationAndBandwidth", 6325, 275*(nrb-1)),
        ("initialULBWPlocationAndBandwidth", 6325, 275*(nrb-1)),
        ("att_tx", 0, 55),
    ]:
        pattern = rf"(?m)^([ \t]*{key}[ \t]*=[ \t]*){before}(?=[ \t]*;?[ \t]*$)"
        original, n = re.subn(pattern, rf"\g<1>{after}", original)
        check(n == 1, f"missing {key}")
    return original


def env():
    return {k:v for k,v in os.environ.items() if not k.startswith(("TOALAB_", "OPENAIR", "OAI_TOA_", "LD_"))}


def execute(*argv, cwd, read=False):
    p = subprocess.run(list(map(str, argv)), cwd=cwd, env=env(), check=True,
                       stdout=subprocess.PIPE if read else None)
    return p.stdout.decode("utf-8").strip() if read else None


def patch_private(root):
    for name, digest in FILES.items():
        file = root / name
        check(not file.is_symlink() and file.resolve().is_relative_to(root) and sha(file) == digest,
              "source mismatch " + name)
    ru, phy = transform((root / RU).read_text(), (root / PHY).read_text())
    with (root / "common/utils/toalab_grid.h").open("xb") as out:
        out.write((KIT / "prs_grid.h").read_bytes())
    (root / RU).write_text(ru)
    (root / PHY).write_text(phy)
    shutil.copyfile(KIT / "file_ru.cpp", root / DRIVER)
    cmake = root / "radio/USRP/CMakeLists.txt"
    text = once(cmake.read_text(), "target_link_libraries(oai_usrpdevif PRIVATE " + "$" + "{UHD_LIBRARIES})",
                "# File-only generator. No link to libuhd.")
    cmake.write_text(text)


def build(root, dest, asn1c, jobs):
    check(1 <= jobs <= 32 and asn1c.is_file(), "check jobs and asn1c")
    execute("cmake", "-S", root, "-B", dest, "-G", "Ninja", "-DOAI_USRP=ON",
            "-DCMAKE_BUILD_TYPE=RelWithDebInfo", "-DFETCHCONTENT_FULLY_DISCONNECTED=ON",
            "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", "-DASN1C_EXEC="+str(asn1c), cwd=root)
    targets = execute("ninja", "-C", dest, "-t", "targets", "all", cwd=root, read=True)
    deps = MODULES + (["params_yaml"] if "params_yaml: phony" in targets else [])
    execute("cmake", "--build", dest, "--parallel", jobs, "--target", *deps, cwd=root)
    module = dest / "liboai_usrpdevif.so"
    check((dest / "liboai_device.so").resolve() == module.resolve(), "wrong device symlink")
    check("libuhd" not in execute("ldd", module, cwd=dest, read=True), "generator links to UHD")
    check(b"TOA_FILE_INIT" in module.read_bytes(), "unexpected generator")
    manifest = {"schema":"toa-lab-oai-build/v1", "commit":HEAD,
                "binary":sha(dest / "nr-softmodem"), "device":sha(module),
                "sources":{n:sha(root / n) for n in (*FILES, "common/utils/toalab_grid.h")}}
    with (dest / "toalab-build.json").open("x", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    print("Verified file-only OAI build", dest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--donor", type=Path, required=True)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--asn1c", type=Path, default=Path("/opt/asn1c/bin/asn1c"))
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    check(sys.platform == "linux" and os.geteuid() != 0, "use a normal Linux account")
    donor = args.donor.resolve(strict=True)
    dest = args.dest.resolve()
    check(not dest.is_relative_to(donor) and not dest.exists(), "new directory outside the donor required")
    dest.mkdir(mode=0o700, parents=True)
    root = dest / "source"
    execute("git", "clone", "--local", "--no-hardlinks", "--no-checkout", donor, root, cwd=dest)
    execute("git", "checkout", "--detach", HEAD, cwd=root)
    execute("git", "remote", "remove", "origin", cwd=root)
    patch_private(root)
    build(root, dest / "build", args.asn1c.resolve(), args.jobs)


if __name__ == "__main__":
    main()
