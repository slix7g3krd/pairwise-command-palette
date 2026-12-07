import pytest
import web.cmdpalette as mod

CASES = [
    ("cmd_scoped_hotkey", (1,)),
    ("cmd_focus_check", (1,)),
    ("cmd_alias_index", (1,)),
    ("cmd_hit_execute", (1,)),
    ("cmd_focus_restore", (1,)),
    ("cmd_permission_filter", (1,)),
    ("load_cmdpalette", (1,)),
    ("build_cmdpalette", (1,)),
    ("render_cmdpalette", (1,)),
    ("validate_cmdpalette", (1,)),
    ("metrics_cmdpalette", (1,)),
    ("audit_cmdpalette", (1,)),
    ("fallback_cmdpalette", (1,)),
    ("determinism_cmdpalette", (1,)),
    ("replay_cmdpalette", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
