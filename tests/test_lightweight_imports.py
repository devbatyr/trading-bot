"""Services whose images have no pandas must still import (order-executor imports shared.labeling constants)."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BLOCK = (
    "import sys\n"
    "class Block:\n"
    "    def find_spec(self, name, path=None, target=None):\n"
    "        if name.split('.')[0] in ('pandas', 'numpy', 'pandas_ta', 'scipy', 'pyarrow'):\n"
    "            raise ImportError('blocked ' + name)\n"
    "sys.meta_path.insert(0, Block())\n"
)


def run(module_imports: str):
    srcs = [str(ROOT / "shared" / "src")] + [str(p) for p in (ROOT / "services").glob("*/src")]
    code = BLOCK + f"sys.path[:0] = {srcs!r}\n" + module_imports
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)


def test_order_executor_news_filter_selector_import_without_pandas():
    out = run("import shared.labeling, shared.cards.card_v1, shared.timeutil\n"
              "import order_executor.position_manager, order_executor.consumer\n"
              "import news_filter.service, news_filter.consumer, selector.consumer\nprint('ok')")
    assert out.returncode == 0 and "ok" in out.stdout, out.stderr[-800:]
