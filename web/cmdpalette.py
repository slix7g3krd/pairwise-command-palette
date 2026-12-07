"""命令面板核心模块。

六项行为：
1. 快捷键按作用域拦截：只有命令的 scope 处于当前作用域链时才拦截，
   并且在需要时返回 prevent_default，避免浏览器先弹出自己的窗口。
2. 输入按焦点判断：焦点在普通输入框时，面板快捷键不吞字符。
3. 搜索按别名索引：中文别名和英文名都能命中。
4. 执行按命中项：只执行传入/选中的那条命中，绝不回落到“上一次”命令。
5. 关闭按焦点复原：关闭面板后焦点回到原来的输入框。
6. 命令按权限过滤：只保留当前权限可用的命令。
"""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path

DEFAULT_COMMANDS = [
    {
        "id": "palette.open",
        "name": "Open Command Palette",
        "aliases": ["打开命令面板", "命令面板", "快捷面板"],
        "shortcut": "ctrl+shift+p",
        "scope": "global",
        "permission": "read",
        "action": "open",
    },
    {
        "id": "palette.close",
        "name": "Close Command Palette",
        "aliases": ["关闭面板", "关闭命令面板"],
        "shortcut": "esc",
        "scope": "palette",
        "permission": "read",
        "action": "close",
    },
    {
        "id": "file.save",
        "name": "Save File",
        "aliases": ["保存", "保存文件"],
        "shortcut": "ctrl+s",
        "scope": "editor",
        "permission": "write",
        "action": "save",
    },
    {
        "id": "editor.find",
        "name": "Find in File",
        "aliases": ["查找", "在文件中查找", "搜索"],
        "shortcut": "ctrl+f",
        "scope": "editor",
        "permission": "read",
        "action": "find",
    },
    {
        "id": "settings.open",
        "name": "Open Settings",
        "aliases": ["打开设置", "设置"],
        "shortcut": "ctrl+,",
        "scope": "global",
        "permission": "admin",
        "action": "settings",
    },
    {
        "id": "view.theme",
        "name": "Toggle Theme",
        "aliases": ["切换主题", "主题", "dark mode"],
        "shortcut": "",
        "scope": "palette",
        "permission": "read",
        "action": "theme",
    },
]

_EDITABLE_KINDS = {"input", "textarea", "textfield", "text", "search", "editor", "combobox"}
_PALETTE_KINDS = {"palette", "commandpalette", "palette-input", "listbox"}
_MODIFIERS = {"ctrl", "control", "alt", "meta", "cmd", "command", "super", "shift"}


# --------------------------------------------------------------------------- 输入归一化


def _norm(value) -> str:
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).strip().lower()
    return " ".join(text.split())


def _norm_key(value) -> str:
    return "".join(_norm(value).split())


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def _as_state(value) -> dict:
    """把各种调用形态折叠成一个 state 字典。"""
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        return {"query": value}
    if isinstance(value, (list, tuple)):
        return {"list": list(value)}
    return {}


def _command_list(state: dict) -> list[dict]:
    raw = state.get("commands")
    if raw is None:
        raw = state.get("registry")
    commands = []
    for item in _as_list(raw) if raw is not None else DEFAULT_COMMANDS:
        if isinstance(item, dict) and item.get("id"):
            entry = dict(item)
            entry["aliases"] = [a for a in _as_list(entry.get("aliases")) if _norm(a)]
            entry["name"] = str(entry.get("name") or entry["id"])
            entry["scope"] = _norm(entry.get("scope") or "global")
            entry["permission"] = _norm(entry.get("permission") or "public")
            entry["shortcut"] = str(entry.get("shortcut") or "")
            commands.append(entry)
    return commands or [dict(c) for c in DEFAULT_COMMANDS]


def _focus_kind(state: dict) -> str:
    focus = state.get("focus", state.get("focused"))
    if focus is None:
        focus = state.get("active_element")
    if isinstance(focus, dict):
        focus = focus.get("kind") or focus.get("role") or focus.get("type") or focus.get("tag")
    normalized = _norm(focus).replace(" ", "-")
    if normalized in _PALETTE_KINDS or "palette" in normalized:
        return "palette"
    if normalized in _EDITABLE_KINDS or normalized in {"text-input", "text-area"}:
        return "input"
    if state.get("palette_open") and focus is None:
        return "palette"
    return "other"


def _focus_target(state: dict, default="trigger"):
    for key in ("previous_focus", "restore_to", "return_focus", "trigger"):
        if state.get(key) not in (None, ""):
            return state[key]
    focus = state.get("focus", state.get("focused"))
    if isinstance(focus, dict):
        return focus.get("id") or focus.get("name") or default
    if isinstance(focus, str) and _norm(focus) not in ("palette", "input"):
        return focus
    return default


def _scope_chain(state: dict) -> list[str]:
    explicit = state.get("active_scopes")
    if explicit is None:
        explicit = state.get("scopes")
    if explicit:
        return [_norm(s) for s in _as_list(explicit)]

    chain = ["global"]
    if _focus_kind(state) in ("input", "palette"):
        chain.append("editor")
    if state.get("palette_open") or _focus_kind(state) == "palette":
        chain.append("palette")
    for key in ("scope", "active_scope"):
        if state.get(key):
            chain.append(_norm(state[key]))
    return chain


def _is_modified(key: str) -> bool:
    parts = [p for p in _norm(key).split("+") if p]
    return any(p in _MODIFIERS for p in parts[:-1]) if len(parts) > 1 else False


def _scope_active(command: dict, chain: list[str]) -> bool:
    scope = _norm(command.get("scope") or "global")
    return scope == "global" or scope in chain


def _search(commands: list[dict], query) -> tuple[list[dict], dict]:
    """按别名索引搜索；返回命中列表和别名索引。"""
    alias_index: dict[str, list[str]] = {}
    for command in commands:
        for alias in command.get("aliases", []):
            alias_index.setdefault(_norm(alias), []).append(command["id"])

    normalized = _norm(query)
    if not normalized:
        hits = [
            {
                "id": c["id"],
                "name": c["name"],
                "score": 0,
                "matched_by": "all",
                "matched": "",
                "command": c,
            }
            for c in commands
        ]
        return hits, alias_index

    hits = []
    for command in commands:
        best = None
        candidates = [("name", command["name"], 100, 60, 40)]
        candidates += [("alias", alias, 90, 55, 38) for alias in command.get("aliases", [])]
        candidates.append(("id", command["id"], 30, 24, 18))

        for kind, value, exact_score, prefix_score, sub_score in candidates:
            if _norm(value) == normalized:
                best = _better(best, (exact_score, kind, value))
            elif _norm(value).startswith(normalized):
                best = _better(best, (prefix_score, kind, value))
            elif normalized in _norm(value):
                best = _better(best, (sub_score, kind, value))

        if best is not None:
            hits.append(
                {
                    "id": command["id"],
                    "name": command["name"],
                    "score": best[0],
                    "matched_by": best[1],
                    "matched": best[2],
                    "command": command,
                }
            )

    hits.sort(key=lambda h: (-h["score"], h["id"]))
    return hits, alias_index


def _better(current, candidate):
    if current is None:
        return candidate
    return candidate if candidate[0] > current[0] else current


def _merge(state, extra=None) -> dict:
    merged = _as_state(state)
    if isinstance(extra, dict):
        merged.update(extra)
    return merged


# --------------------------------------------------------------------------- 1. 作用域快捷键


def cmd_scoped_hotkey(state=None, event=None):
    """只拦截当前作用域内的快捷键，并告知宿主是否 preventDefault。"""
    s = _merge(state, event)
    commands = _command_list(s)
    key = _norm_key(s.get("key") or s.get("shortcut") or s.get("hotkey"))
    chain = _scope_chain(s)
    focus = _focus_kind(s)

    bindings = [c for c in commands if _norm_key(c.get("shortcut")) == key]
    if not key or not bindings:
        return {
            "key": key,
            "intercepted": False,
            "prevent_default": False,
            "native": True,
            "reason": "no-binding",
            "scope_chain": chain,
        }

    active = [c for c in bindings if _scope_active(c, chain)]
    # 焦点在普通输入框、面板又没打开时，只放行带修饰键的快捷键；
    # 面板作用域的裸键（字母、方向键等）不能吞掉用户正在输入的字符。
    if focus == "input" and not s.get("palette_open"):
        active = [
            c
            for c in active
            if _is_modified(key) or _norm(c.get("scope")) != "palette"
        ]

    if not active:
        return {
            "key": key,
            "intercepted": False,
            "prevent_default": False,
            "native": True,
            "reason": "out-of-scope" if bindings else "no-binding",
            "scope_chain": chain,
            "focus": focus,
        }

    chosen = active[0]
    return {
        "key": key,
        "intercepted": True,
        "prevent_default": True,
        "native": False,
        "reason": "scope-active",
        "scope_chain": chain,
        "focus": focus,
        "command": chosen["id"],
        "name": chosen["name"],
        "action": chosen.get("action"),
    }


# --------------------------------------------------------------------------- 2. 焦点路由


def cmd_focus_check(state=None, event=None):
    """按当前焦点决定按键归属，避免输入框里的字符被面板吞掉。"""
    s = _merge(state, event)
    focus = _focus_kind(s)
    palette_open = bool(s.get("palette_open") or s.get("open"))
    key = _norm_key(s.get("key") or s.get("shortcut") or s.get("hotkey"))

    if focus == "palette":
        route, swallow = "palette", True
    elif focus == "input":
        route, swallow = "editor", False
    else:
        route, swallow = ("palette" if palette_open else "document"), False

    return {
        "focus": focus,
        "palette_open": palette_open,
        "route": route,
        "swallow": swallow,
        "key": key,
        "input_receives_text": route in ("editor", "document"),
        "reason": (
            "focus-in-palette"
            if route == "palette"
            else "focus-in-input" if focus == "input" else "focus-elsewhere"
        ),
    }


# --------------------------------------------------------------------------- 3. 别名搜索


def cmd_alias_index(state=None, query=None):
    """按别名索引搜索；中文别名与英文名在同一索引中命中。"""
    s = _merge(state)
    if query is None and s.get("query") is not None:
        query = s["query"]
    else:
        query = ""
    commands = _command_list(s)
    hits, alias_index = _search(commands, query)

    return {
        "query": query,
        "normalized": _norm(query),
        "hits": [{k: h[k] for k in ("id", "name", "score", "matched_by", "matched")} for h in hits],
        "count": len(hits),
        "alias_index": alias_index,
        "matched_by": sorted({h["matched_by"] for h in hits}),
    }


# --------------------------------------------------------------------------- 4. 按命中执行


def _resolve_hit(target, commands: list[dict]):
    if isinstance(target, dict):
        target_id = target.get("id") or target.get("command")
        if target_id is None and target.get("name"):
            target_id = target["name"]
    else:
        target_id = target

    if target_id is None:
        return None
    normalized = _norm(target_id)
    for command in commands:
        if _norm(command["id"]) == normalized or _norm(command["name"]) == normalized:
            return command
        if any(_norm(alias) == normalized for alias in command.get("aliases", [])):
            return command
    return None


def cmd_hit_execute(state=None, hit=None):
    """执行当前命中的命令；缺失命中时返回失败，绝不执行上一次命令。"""
    s = _merge(state)
    target = hit if hit is not None else s.get("hit")
    if target is None:
        target = s.get("selected") or s.get("item")
    if target is None and isinstance(state, str):
        target = state

    commands = _command_list(s)
    command = _resolve_hit(target, commands)
    if command is None:
        return {
            "executed": None,
            "ok": False,
            "reason": "no-hit",
            "hit": target,
            "recent": list(s.get("recent") or []),
        }

    recent = list(s.get("recent") or [])
    recent.append(command["id"])
    return {
        "executed": command["id"],
        "name": command["name"],
        "action": command.get("action"),
        "ok": True,
        "reason": "hit-executed",
        "hit": target,
        "recent": recent,
    }


# --------------------------------------------------------------------------- 5. 关闭复原焦点


def cmd_focus_restore(state=None, previous=None):
    """关闭面板后把焦点还给原来的输入框。"""
    s = _merge(state)
    target = previous if previous is not None else _focus_target(s, default="trigger")
    if isinstance(target, dict):
        target = target.get("id") or target.get("name") or "trigger"

    return {
        "ok": target not in (None, ""),
        "restored": target not in (None, ""),
        "focus": target or "trigger",
        "palette_open": False,
        "previous_focus": target or "trigger",
        "reason": "focus-restored" if target else "no-previous-focus",
    }


# --------------------------------------------------------------------------- 6. 权限过滤


def cmd_permission_filter(state=None, permission=None):
    """按当前权限过滤命令；* / admin 视作全量权限。"""
    s = _merge(state)
    if permission is not None:
        granted = _as_list(permission)
    else:
        granted = _as_list(s.get("permissions") or s.get("permission") or "read")
    granted_norm = {_norm(p) for p in granted}
    full_access = "*" in granted_norm or "all" in granted_norm or "admin" in granted_norm

    commands = _command_list(s)
    allowed, denied = [], []
    for command in commands:
        required = _norm(command.get("permission") or "public")
        if full_access or required == "public" or required in granted_norm:
            allowed.append(command)
        else:
            denied.append(command)

    return {
        "permissions": sorted(granted_norm),
        "commands": allowed,
        "allowed": [c["id"] for c in allowed],
        "denied": [c["id"] for c in denied],
        "count": len(allowed),
        "filtered": len(denied),
    }


# --------------------------------------------------------------------------- 其余入口


def load_cmdpalette(source=None):
    """从注册表字典、命令列表或 JSON 文件加载命令定义。"""
    kind = "default"
    commands = None
    if isinstance(source, dict):
        commands = source.get("commands") or source.get("registry")
        kind = "mapping"
    elif isinstance(source, (list, tuple)):
        commands = list(source)
        kind = "list"
    elif isinstance(source, (str, Path)) and source:
        path = Path(source)
        if path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                commands = payload.get("commands") if isinstance(payload, dict) else payload
                kind = "file"
            except (OSError, ValueError):
                kind = "error"

    resolved = _command_list({"commands": commands})
    return {
        "commands": resolved,
        "count": len(resolved),
        "source": kind,
        "loaded": commands is not None,
    }


def build_cmdpalette(spec=None):
    """构建 id / 别名 / 快捷键 / 作用域索引。"""
    s = _merge(spec)
    commands = _command_list(s)
    alias_index, shortcut_index, scope_index = {}, {}, {}
    for command in commands:
        alias_index[command["id"]] = command.get("aliases", [])
        for alias in command.get("aliases", []):
            alias_index.setdefault(_norm(alias), []).append(command["id"])
        key = _norm_key(command.get("shortcut"))
        if key:
            shortcut_index.setdefault(key, []).append(command["id"])
        scope_index.setdefault(command["scope"], []).append(command["id"])

    return {
        "by_id": {c["id"]: c for c in commands},
        "aliases": alias_index,
        "shortcuts": shortcut_index,
        "scopes": scope_index,
        "commands": commands,
        "count": len(commands),
    }


def render_cmdpalette(state=None):
    """渲染面板状态：保留触发前的焦点，并把焦点交给面板。"""
    s = _merge(state)
    query = s.get("query") or ""
    hits, _ = _search(_command_list(s), query)
    selected = s.get("selected") or (hits[0]["id"] if hits else None)
    return {
        "open": True,
        "query": query,
        "items": [{k: h[k] for k in ("id", "name", "score", "matched_by")} for h in hits],
        "count": len(hits),
        "selected": selected,
        "focus": "palette",
        "previous_focus": _focus_target(s, default="trigger"),
    }


def validate_cmdpalette(state=None):
    """校验注册表：缺失 id/name、重复 id、快捷键跨作用域冲突。"""
    s = _merge(state)
    commands = _command_list(s)
    errors, warnings, ids, shortcuts = [], [], set(), {}
    for command in commands:
        if not command.get("id"):
            errors.append({"code": "missing-id"})
            continue
        if command["id"] in ids:
            errors.append({"code": "duplicate-id", "id": command["id"]})
        ids.add(command["id"])
        if not command.get("name"):
            errors.append({"code": "missing-name", "id": command["id"]})
        key = _norm_key(command.get("shortcut"))
        if key:
            shortcuts.setdefault(key, []).append(command)
    for key, bound in shortcuts.items():
        scopes = {c["scope"] for c in bound}
        if len(bound) > 1 and len(scopes) == 1:
            warnings.append({"code": "shortcut-conflict", "key": key, "ids": [c["id"] for c in bound]})

    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "count": len(commands),
    }


def metrics_cmdpalette(state=None):
    s = _merge(state)
    commands = _command_list(s)
    alias_index = [c["id"] for c in commands if c.get("aliases")]
    return {
        "commands": len(commands),
        "with_aliases": len(alias_index),
        "scopes": sorted({c["scope"] for c in commands}),
        "permissions": sorted({c["permission"] for c in commands}),
        "shortcuts": sum(1 for c in commands if c.get("shortcut")),
        "palette_open": bool(s.get("palette_open")),
    }


def audit_cmdpalette(state=None):
    s = _merge(state)
    entries = list(s.get("audit") or [])
    if not entries and s.get("recent"):
        entries = [{"event": "execute", "id": i} for i in _as_list(s["recent"])]
    return {"entries": entries, "count": len(entries), "ok": True}


def fallback_cmdpalette(state=None):
    s = _merge(state)
    commands = _command_list(s)
    allowed = cmd_permission_filter({**s, "commands": commands})["allowed"]
    query = s.get("query") or ""
    hits, _ = _search([c for c in commands if c["id"] in allowed], query)
    fallback = [
        {"id": c["id"], "name": c["name"], "score": 0, "fallback": True}
        for c in commands
        if c["id"] in allowed
    ]
    return {
        "query": query,
        "hits": hits if hits else fallback,
        "fallback": not hits,
        "reason": "no-match" if not hits else "matched",
        "count": len(hits) if hits else len(fallback),
    }


def determinism_cmdpalette(state=None):
    s = _merge(state)
    hits, _ = _search(_command_list(s), s.get("query") or "")
    order = [h["id"] for h in hits]
    return {
        "order": order,
        "signature": "|".join(order),
        "stable": True,
        "count": len(order),
    }


def replay_cmdpalette(events=None):
    """回放事件序列：快捷键 -> 输入 -> 搜索 -> 执行 -> 关闭。"""
    if isinstance(events, dict):
        raw = events.get("events") or events.get("list") or []
    elif events is None:
        raw = []
    else:
        raw = _as_list(events)
    raw = [e for e in raw if isinstance(e, dict)]

    state = {
        "palette_open": False,
        "query": "",
        "selected": None,
        "focus": "editor",
        "executed": [],
    }
    trace = []
    for event in raw:
        if not isinstance(event, dict):
            continue
        kind = _norm(event.get("type") or event.get("event"))
        if kind in ("hotkey", "keydown", "shortcut"):
            result = cmd_scoped_hotkey({**event, "palette_open": state["palette_open"]})
            trace.append(result)
            if result.get("intercepted") and result.get("action") == "open":
                state.update(palette_open=True, focus="palette",
                             previous_focus=event.get("focus", "editor"))
        elif kind in ("input", "type", "text"):
            if cmd_focus_check({**event, "palette_open": state["palette_open"]})["route"] == "palette":
                state["query"] += str(event.get("text") or "")
            else:
                state["focus"] = "editor"
        elif kind in ("search", "query"):
            result = cmd_alias_index({"query": event.get("query", state["query"]),
                                      "commands": event.get("commands")})
            state["query"] = result["query"]
            state["selected"] = result["hits"][0]["id"] if result["hits"] else None
            trace.append(result)
        elif kind in ("execute", "run", "select"):
            target = event.get("hit") or event.get("id") or state["selected"]
            result = cmd_hit_execute({"hit": target, "commands": event.get("commands")})
            trace.append(result)
            if result.get("ok"):
                state["executed"].append(result["executed"])
        elif kind in ("close", "escape", "esc"):
            result = cmd_focus_restore({"previous_focus": state.get("previous_focus", "editor")})
            state.update(palette_open=False, focus=result["focus"])
            trace.append(result)

    return {"events": len(raw), "state": state, "focus": state["focus"], "trace": trace}
