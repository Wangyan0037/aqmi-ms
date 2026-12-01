"""Print Metashape stage parameters with GUI/API default comparison."""


def _fmt(value):
    if value is True:
        return "True"
    if value is False:
        return "False"
    if value is None:
        return "None"
    return str(value)


def print_param(name, value, default, note=""):
    """Print one parameter line: current vs Metashape default."""
    no_default_markers = ("无固定默认", "无对应步骤", "N/A")
    if default in no_default_markers:
        status = "自定义"
    else:
        status = "一致" if value == default else "不一致"
    suffix = f"  # {note}" if note else ""
    print(
        f"  {name}: {_fmt(value)} | 默认={_fmt(default)} | {status}{suffix}"
    )


def print_param_block(title, rows):
    """Print a titled parameter block.

    rows: iterable of (name, value, default) or (name, value, default, note)
    """
    print(f"\n--- {title} ---")
    print("  格式: 参数: 当前值 | 默认=Metashape GUI/API默认 | 对比")
    differs = 0
    custom = 0
    for row in rows:
        if len(row) == 3:
            name, value, default = row
            note = ""
        else:
            name, value, default, note = row
        no_default_markers = ("无固定默认", "无对应步骤", "N/A")
        if default in no_default_markers:
            custom += 1
        elif value != default:
            differs += 1
        print_param(name, value, default, note=note)
    if differs or custom:
        parts = []
        if differs:
            parts.append(f"不一致 {differs} 项")
        if custom:
            parts.append(f"自定义 {custom} 项")
        print(f"  >> 本阶段与默认有差异: {', '.join(parts)}")
    else:
        print("  >> 本阶段参数与 Metashape 默认全部一致")
