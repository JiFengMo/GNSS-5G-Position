#!/bin/sh
# 单机首测从 sh run_BDS_only.sh --single check 开始。无参数仍会启动原有实时接收。
# 输出：build/gnss-radio/、log/gnss-live/ 和 log/launcher/；默认不保存原始 IQ。
# 下一步：打开终端打印的北斗网页地址；Ctrl+C 停止本次任务。
set -eu
cd -- "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
command -v python3 >/dev/null 2>&1 || { echo '缺少 Python 3.9+。' >&2; exit 1; }
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else "需要 Python 3.9+")'
if [ "${1:-}" = "--single" ]; then
    shift
    exec python3 -u src/GNSS/tools/b1c_single.py "$@"
fi
exec python3 -u ui/launch_bds.py "$@"
