"""Isolated, optional libusb build for Windows. Never modifies the system UHD installation.

Use a clean libusb 1.0.30 checkout, Windows x64 Python and MinGW-w64.
The complete corresponding modified sources are retained in the build directory.
"""
from pathlib import Path
import argparse
import hashlib
import json
import shutil
import subprocess
import sys

TAG = "87a55632db62c9bdc58cd31d3ccfa673f1bb017f"
BACKEND = "libusb/os/windows_winusb.c"

def change(path, anchor, new):
    data = path.read_text(encoding="utf-8")
    if data.count(anchor) != 1:
        raise RuntimeError(f"unexpected libusb source layout in {path}")
    path.write_text(data.replace(anchor, new), encoding="utf-8", newline="\n")

def adapt(src):
    directory = src / "libusb/os"
    shutil.copyfile(Path(__file__).with_name("b210_read.h"), directory/"b210_read.h")
    structs = directory/"windows_common.h"
    change(structs, "struct winusb_device_handle_priv {", '''/* ToA Lab: application-local B210 receive option. */
#include "b210_read.h"
struct winusb_device_handle_priv {
    int toa_raw;''')
    change(structs, "struct winusb_transfer_priv {", '''struct winusb_transfer_priv {
    struct toa_read_slot toa_slot;''')
    path = src/BACKEND
    # This is an explicit opt-in from the single-device capture worker.
    # The process never infers permission from an environment variable.
    entry = path.read_text(encoding="utf-8")
    begin = entry.index("static int winusbx_configure_endpoints(", entry.index("static int winusbx_configure_endpoints(")+1)
    end = entry.index("\n\t}\n\n\treturn LIBUSB_SUCCESS;", begin)
    controls = r'''
/* ToA Lab LGPL-2.1-or-later addition, 2026-12-20.
 * One worker has one USRP handle. State lives no longer than the process.
 * bits 0..2: requested, GetPipePolicy confirmed, read completed.
 */
static volatile LONG toa_flags;
int toa_b210_raw_v1(int action)
{
    if (action == 1)
        return InterlockedCompareExchange(&toa_flags,1,0) == 0 ? 1 : -1;
    return action == 0 ? (int)InterlockedCompareExchange(&toa_flags,0,0) : -1;
}
'''
    extra = r'''
        /* ToA Lab B210 optional aligned read path, 2026-12-19 */
        {
            const int on = (toa_b210_raw_v1(0) & 1) != 0;
            const struct libusb_device_descriptor* dd = &dev_handle->dev->device_descriptor;
            if (toa_use_pipe(on, dd->idVendor, dd->idProduct, iface, endpoint_address,
                             dev_handle->dev->speed == LIBUSB_SPEED_SUPER, sub_api == SUB_API_WINUSB)) {
                ULONG limit=0, count=sizeof(limit);
                UCHAR request=TRUE, actual=FALSE;
                if (!WinUSBX[sub_api].GetPipePolicy(winusb_handle,endpoint_address,
                        MAXIMUM_TRANSFER_SIZE,&count,&limit) || limit<TOA_B210_USB_LIMIT)
                    return LIBUSB_ERROR_NOT_SUPPORTED;
                if (!WinUSBX[sub_api].SetPipePolicy(winusb_handle,endpoint_address,
                        RAW_IO,sizeof(request),&request))
                    return LIBUSB_ERROR_NOT_SUPPORTED;
                count=sizeof(actual);
                if (!WinUSBX[sub_api].GetPipePolicy(winusb_handle,endpoint_address,
                        RAW_IO,&count,&actual) || !actual)
                    return LIBUSB_ERROR_IO;
                handle_priv->toa_raw=1;
                InterlockedOr(&toa_flags,2);
                fprintf(stderr,"[ToA] B210 RX 0x86 WinUSB RAW_IO=1 read ceiling=%lu\n",(unsigned long)limit);
                fflush(stderr);
            }
        }'''
    path.write_text(entry[:begin]+controls+entry[begin:end]+extra+entry[end:],encoding="utf-8",newline="\n")
    anchor = next(s for s in entry.splitlines() if "].ReadPipe(winusb_handle" in s and "transfer->buffer" in s)
    change(path,anchor,'''        transfer_priv->toa_slot.capacity = 0;
        if (handle_priv->toa_raw && transfer->endpoint == 0x86 && current_interface == 2) {
            unsigned aligned = toa_prepare_read(&transfer_priv->toa_slot,transfer->length);
            if (!aligned) return LIBUSB_ERROR_INVALID_PARAM;
            ret = WinUSBX[sub_api].ReadPipe(winusb_handle,transfer->endpoint,
                transfer_priv->toa_slot.data,aligned,NULL,overlapped);
        } else {
            '''+anchor.strip()+'''
        }''')
    anchor = "static enum libusb_transfer_status winusbx_copy_transfer_data("
    code = path.read_text(encoding="utf-8")
    pos = code.index(anchor,code.index(anchor)+1)
    pos = code.index("\n\tint i;",pos)+len("\n\tint i;")
    code=code[:pos]+'''
    if (transfer_priv->toa_slot.capacity) {
        if (toa_finish_read(&transfer_priv->toa_slot,transfer->buffer,transfer->length,length)!=0)
            return LIBUSB_TRANSFER_OVERFLOW;
        if (length && !(toa_flags & 4))
            InterlockedOr(&toa_flags,4);
    }
''' + code[pos:]
    path.write_text(code,encoding="utf-8",newline="\n")

def build(args):
    checkout=args.checkout.absolute()
    dest=args.output.absolute()
    run=subprocess.check_output
    if run(["git","-C",str(checkout),"rev-parse","HEAD"],text=True).strip()!=TAG:
        raise ValueError("libusb v1.0.30 required")
    if dest.is_relative_to(checkout):
        raise ValueError("separate output directory required")
    dest.mkdir(parents=True,exist_ok=False)
    archive=dest/"upstream.tar"
    subprocess.run(["git","-C",str(checkout),"archive","--format=tar","-o",str(archive),TAG],check=True)
    src=dest/"src"
    src.mkdir()
    subprocess.run(["tar","-xf",str(archive)],cwd=src,check=True)
    if not args.stock:
        adapt(src)
    (src/"config.h").write_text("""#define DEFAULT_VISIBILITY __attribute__((visibility("default")))
#define ENABLE_LOGGING 1
#define PLATFORM_WINDOWS 1
#define HAVE_SYS_TIME_H 1
#define PRINTF_FORMAT(a,b) __attribute__((__format__(__gnu_printf__,a,b)))
#define _WIN32_WINNT 0x0601
""",encoding="ascii")
    files=["libusb/"+n+".c" for n in ("core","descriptor","hotplug","io","strerror","sync",
        "os/events_windows","os/threads_windows","os/windows_common","os/windows_usbdk","os/windows_winusb")]
    symbols=[line for line in (src/"libusb/libusb-1.0.def").read_text().splitlines() if "@" not in line]
    if not args.stock:
        symbols.append("    toa_b210_raw_v1")
    (src/"win64.def").write_text("\n".join(symbols)+"\n",encoding="ascii")
    cmd=[args.cc,"-no-canonical-prefixes","-std=gnu11","-O2","-shared","-static-libgcc",
        "-I.","-Ilibusb","-Wall","-Wno-unknown-pragmas",*files,"win64.def","-o","../libusb-1.0.dll",
        "-lsetupapi","-ladvapi32","-lole32","-luser32","-Wl,--no-insert-timestamp"]
    with (dest/"compile.log").open("xb") as log:
        subprocess.run(cmd,cwd=src,stdout=log,stderr=subprocess.STDOUT,check=True)
    file=dest/"libusb-1.0.dll"
    info=dict(upstream="libusb/libusb",commit=TAG,modified=not args.stock,build=cmd,
        sha256=hashlib.sha256(file.read_bytes()).hexdigest(),toolchain=run([args.cc,"--version"],text=True).splitlines()[0])
    (dest/"build.json").write_text(json.dumps(info,indent=2),encoding="utf-8")
    print(json.dumps(info))

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("checkout",type=Path)
    p.add_argument("output",type=Path)
    p.add_argument("--stock",action="store_true")
    p.add_argument("--cc",default="gcc")
    build(p.parse_args())
