"""No function's local variable shadows a module-level function it may call.

0.11.0 shipped with `mounts = sorted(...)` inside `shipvisual.build`, which made `mounts(comps)` earlier in the
same function an unbound local: the `models` verb failed on the first ship.
"""

import importlib
import inspect
import pkgutil
import types

import heat3d_ext_wows


def _modules():
    for info in pkgutil.walk_packages(heat3d_ext_wows.__path__, "heat3d_ext_wows."):
        if info.name.endswith("__main__") or ".app" in info.name:
            continue  # entry points parse the command line on import
        try:
            yield importlib.import_module(info.name)
        except (Exception, SystemExit):  # optional parts (GUI) need extras
            continue


def _functions(mod):
    for _name, obj in vars(mod).items():
        if isinstance(obj, types.FunctionType) and obj.__module__ == mod.__name__:
            yield obj
        elif inspect.isclass(obj) and obj.__module__ == mod.__name__:
            for v in vars(obj).values():
                if isinstance(v, types.FunctionType):
                    yield v


def test_no_local_shadows_a_called_module_function():
    bad = []
    for mod in _modules():
        module_funcs = {n for n, o in vars(mod).items() if callable(o)}
        for fn in _functions(mod):
            code = fn.__code__
            local = set(code.co_varnames) | set(code.co_cellvars)
            called = set(code.co_names)  # globals the function body refers to
            # A name both assigned locally and meant as a module function: Python treats it as local everywhere.
            for name in local & module_funcs:
                if name in code.co_varnames[: code.co_argcount + code.co_kwonlyargcount]:
                    continue  # a parameter named like a function is deliberate
                if name not in called:
                    src = inspect.getsource(fn)
                    if f"{name}(" in src:
                        bad.append(f"{mod.__name__}.{fn.__qualname__}: {name}")
    assert not bad, "locals shadowing module functions they call: " + ", ".join(bad)


def test_shipvisual_build_calls_mounts():
    from heat3d_ext_wows import shipvisual

    assert "mounts" not in shipvisual.build.__code__.co_varnames
