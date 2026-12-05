"""Run a complete collection, ordering the collected items, never a saved list."""
import argparse
import hashlib
import os
from pathlib import Path
import random
import sys

import pytest


class Order:
    def __init__(self, mode, seed):
        self.mode = mode
        self.seed = seed

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items):
        if self.mode == "reverse":
            items.reverse()
        elif self.mode == "random":
            random.Random(self.seed).shuffle(items)
        ids = [item.nodeid for item in items]
        assert ids and len(ids) == len(set(ids)), "empty or duplicate test collection"
        fingerprint = hashlib.sha256("\n".join(ids).encode()).hexdigest()
        print(f"\n{self.mode=} {self.seed=} count={len(ids)} ordered_nodeids_sha256={fingerprint}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("order", choices=("normal", "reverse", "random"))
    parser.add_argument("--seed", type=int, default=13073)
    parser.add_argument("--sandbox-compatible", action="store_true",
                        help="exclude OS primitive tests denied by the managed Windows sandbox")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    os.chdir(root)
    os.environ.setdefault("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    pytest_args = ["-o", "addopts=", "--strict-config", "--strict-markers", "-vv", "-ra",
                   "--tb=short", "-p", "no:cacheprovider"]
    if args.sandbox_compatible:
        pytest_args += ["-k", "not sw074_bash_entrypoints_parse_and_execute and not hardlink "
                        "and not linked_runtime_file_refused_before_open and not symlinked_data_dir_refused"]
    pytest_args += ["tests"]
    sys.exit(pytest.main(pytest_args,
                         plugins=[Order(args.order, args.seed)]))
