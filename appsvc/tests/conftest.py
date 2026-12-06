"""Load appsvc's lib modules, blocks and compat.py for pytest.

lib/*.py and blocks/*.py import each other with pyobjects' `from
salt://appsvc/<path>.py import ...`, which plain Python cannot parse (pyobjects
resolves it over the raw source text). This finder serves them as the packages
`appsvc_lib` (`appsvc_lib.core`, `appsvc_lib.dispatch`, ...) and `appsvc_blocks`
(`appsvc_blocks.cron`, ...), rewriting those lines to `from appsvc_lib.<m>
import ...` / `from appsvc_blocks.<m> import ...` - the only transformation.
Salt itself never sees this file.
"""

import importlib.abc
import importlib.util
import os
import re
import sys

APPSVC = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PACKAGES = {"appsvc_lib": os.path.join(APPSVC, "lib"), "appsvc_blocks": os.path.join(APPSVC, "blocks")}
_REWRITES = [
    (re.compile(r"^(\s*)from\s+salt://appsvc/lib/(\w+)\.py\s+import\s", re.M), r"\1from appsvc_lib.\2 import "),
    (re.compile(r"^(\s*)from\s+salt://appsvc/blocks/(\w+)\.py\s+import\s", re.M), r"\1from appsvc_blocks.\2 import "),
    (re.compile(r"^(\s*)from\s+salt://appsvc/compat\.py\s+import\s", re.M), r"\1from compat import "),
]


class _Loader(importlib.abc.SourceLoader):
    def __init__(self, path):
        self.path = path

    def get_filename(self, fullname):
        return self.path

    def get_data(self, path):
        with open(path) as f:
            source = f.read()
        for pattern, replacement in _REWRITES:
            source = pattern.sub(replacement, source)
        return source.encode()


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname in PACKAGES:
            return importlib.util.spec_from_loader(fullname, None, is_package=True)
        package, _, module = fullname.partition(".")
        if package in PACKAGES and module:
            module_path = os.path.join(PACKAGES[package], module + ".py")
            if os.path.exists(module_path):
                return importlib.util.spec_from_file_location(fullname, module_path,
                                                              loader=_Loader(module_path))
        return None


sys.meta_path.insert(0, _Finder())
sys.path.insert(0, APPSVC)  # compat.py
