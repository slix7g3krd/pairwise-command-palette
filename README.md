# pairwise-command-palette

## 领域

应用开发

## 主题

命令面板与快捷键

## 说明

快捷键按作用域、搜索按别名、关闭按焦点复原。

## 目录

- `web/__init__.py`
- `web/cmdpalette.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_cmdpalette.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
