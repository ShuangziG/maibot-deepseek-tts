"""离线测试公共设施：按目录名加载带连字符的插件包。"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

PLUGIN_DIR = Path(__file__).resolve().parents[1]
PACKAGE_NAME = "maibot_deepseek_tts_under_test"
# 仅用于测试的明显假凭据，不是真实 API Key。
FAKE_KEY = "sk-test-fixture-not-a-real-credential"


def load_modules() -> SimpleNamespace:
    if PACKAGE_NAME not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PACKAGE_NAME,
            PLUGIN_DIR / "__init__.py",
            submodule_search_locations=[str(PLUGIN_DIR)],
        )
        if spec is None or spec.loader is None:
            raise RuntimeError("无法加载插件包")
        package = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE_NAME] = package
        spec.loader.exec_module(package)
    return SimpleNamespace(
        client=importlib.import_module(PACKAGE_NAME + ".client"),
        config_models=importlib.import_module(PACKAGE_NAME + ".config_models"),
        plugin=importlib.import_module(PACKAGE_NAME + ".plugin"),
    )
