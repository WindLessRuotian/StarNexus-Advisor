"""打包后的后台入口。"""
import sys
import traceback

from tribody.__main__ import main

quiet = sys.argv[1:2] in (["demo-cli"], ["pick-folder"])
try:
    code = main()
except Exception:
    # 小助手进程出错时写进 stderr 交给调用方；打包后的默认做法是弹窗，会打扰用户。
    if not quiet or not sys.stderr:
        raise
    traceback.print_exc()
    code = 1
sys.exit(code)
