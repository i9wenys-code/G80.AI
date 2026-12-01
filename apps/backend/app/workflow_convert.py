"""UI 格式工作流 → ComfyUI API 格式转换器。

背景：本机 ComfyUI `user/default/workflows/*.json` 是 UI 格式（含 nodes/links/groups），
不能直接 POST 给 `/prompt`；`/prompt` 只接受 API 格式 `{node_id: {class_type, inputs}}`。
本模块做纯数据转换，不联网、不执行，便于单测。

映射规则（经本机 z-image / Qwen3-TTS 工作流实测）：
- API 节点 id 用 UI node 的 `id` 字符串化。
- node.inputs[].link 非空 → 查 links 表得 [origin_node_id, origin_slot]。
- node.inputs[].link 为空 → widget 值，按 object_info 的 required+optional 顺序从
  widgets_values 依次取；seed / noise_seed 后随的 control_after_generate 值需跳过。
- 注释类节点（Note/MarkdownNote/…）不在 object_info 中，自动忽略。
- mode==4(bypass) / mode==2(mute) 的节点跳过。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

# 这些名字是 widget 后的"控制值"，不在 API inputs 里
_CONTROL_SUFFIX_VALUES = {"randomize", "fixed", "increment", "decrement"}
_SEED_LIKE = {"seed", "noise_seed", "batch_seed"}
# 注释/纯展示类节点前缀
_NOTE_PREFIXES = ("note", "markdownnote", "notepad", "注释", "note plus")


def _link_map(ui: dict) -> dict:
    out: dict = {}
    for l in ui.get("links", []) or []:
        # [link_id, origin_id, origin_slot, target_id, target_slot, type]
        if isinstance(l, (list, tuple)) and len(l) >= 3:
            out[l[0]] = (l[1], l[2])
    return out


def _is_widget_type(t: Any) -> bool:
    """object_info 中 required 的第一个元素：基础类型/枚举/动态下拉=widget，其余=link。"""
    if isinstance(t, list):  # 枚举值列表 → widget
        return True
    if isinstance(t, str):
        if t in {"INT", "FLOAT", "STRING", "BOOLEAN", "*", "COMBO"}:
            return True
        # 新版 ComfyUI 的 SaveVideo.format 等是 COMFY_DYNAMICCOMBO_V3，虽然全大写但也是下拉控件；
        # 不识别会把它当连线，导致提交时缺 required 字段。
        return t.upper().startswith("COMFY_")
    return False


def convert_ui_to_api(ui: dict, object_info: dict) -> dict:
    """把 UI 工作流转成 API 格式 dict。object_info 来自 GET /object_info。"""
    if not isinstance(ui, dict) or not isinstance(ui.get("nodes"), list):
        raise ValueError("工作流不是 UI 格式（缺少 nodes 数组）")
    if not isinstance(object_info, dict) or not object_info:
        raise ValueError("object_info 为空，无法转换")

    links = _link_map(ui)
    api: dict[str, dict] = {}

    for node in ui["nodes"]:
        try:
            nid = str(node["id"])
        except (KeyError, TypeError):
            continue
        ctype = node.get("type") or ""
        mode = node.get("mode")
        if mode in (2, 4):  # mute / bypass
            continue
        low = ctype.lower()
        if any(low.startswith(p) for p in _NOTE_PREFIXES):
            continue
        spec = object_info.get(ctype)
        if not isinstance(spec, dict):
            # 未知节点（自定义注释等）跳过，不猜测
            continue
        info = spec.get("input") or {}
        required = info.get("required") or {}
        optional = info.get("optional") or {}

        # input name -> [origin_id, slot]（连线输入）
        linked: dict[str, list] = {}
        for inp in node.get("inputs", []) or []:
            lid = inp.get("link")
            if lid is None or lid not in links:
                continue
            oid, oslot = links[lid]
            linked[inp.get("name")] = [str(oid), oslot]

        # widget 名顺序：object_info required+optional 中的非 link 类型
        widget_names: list[str] = []
        for name, rule in list(required.items()) + list(optional.items()):
            first = rule[0] if isinstance(rule, (list, tuple)) and rule else None
            if _is_widget_type(first):
                widget_names.append(name)

        wv = list(node.get("widgets_values") or [])
        inputs: dict[str, Any] = dict(linked)
        wi = 0
        for name in widget_names:
            if name in inputs:  # 被连线覆盖
                continue
            if wi >= len(wv):
                break
            inputs[name] = wv[wi]
            wi += 1
            # seed 类 widget 后面常跟一个 control_after_generate 字符串
            if name in _SEED_LIKE and wi < len(wv) and isinstance(wv[wi], str) \
                    and wv[wi] in _CONTROL_SUFFIX_VALUES:
                wi += 1

        api[nid] = {"class_type": ctype, "inputs": inputs}

    if not api:
        raise ValueError("转换结果为空：工作流中没有可执行的 ComfyUI 节点")
    return api


def api_to_ui(api: dict, object_info: dict) -> dict:
    """API 格式 → UI 格式，产物能在 ComfyUI 里打开继续编辑。

    只生成转换器能回读的最小骨架（nodes / links / widgets_values），布局按网格排。
    与 convert_ui_to_api 互为逆操作，可用往返一致性做断言。
    """
    if not isinstance(api, dict) or not api:
        raise ValueError("API 工作流为空")
    if not isinstance(object_info, dict) or not object_info:
        raise ValueError("object_info 为空，无法转换")

    def _nid(raw: str) -> int | str:
        return int(raw) if str(raw).isdigit() else raw

    nodes: list[dict] = []
    links: list[list] = []
    link_id = 1
    for order, (nid, node) in enumerate(api.items()):
        ctype = str(node.get("class_type") or "")
        spec = object_info.get(ctype)
        if not isinstance(spec, dict):
            raise ValueError(f"节点 {nid} 的类型 {ctype} 不在 object_info 中，无法生成 UI 工作流")
        info = spec.get("input") or {}
        required = info.get("required") or {}
        optional = info.get("optional") or {}
        values = node.get("inputs") or {}
        inputs: list[dict] = []
        widgets: list[Any] = []
        slot = 0
        for name, rule in list(required.items()) + list(optional.items()):
            first = rule[0] if isinstance(rule, (list, tuple)) and rule else None
            if _is_widget_type(first):
                if name in values and not isinstance(values[name], list):
                    widgets.append(values[name])
                elif name not in values:
                    # 缺省不能写 null：新版节点可能新增 required 下拉（如 CLIPLoader.device），
                    # 提交时 null 会被判 value_not_in_list。优先取 object_info 默认值，枚举取首项。
                    meta = rule[1] if len(rule) > 1 and isinstance(rule[1], dict) else {}
                    if "default" in meta:
                        widgets.append(meta["default"])
                    elif isinstance(first, list) and first:
                        widgets.append(first[0])
                    else:
                        widgets.append(None)
                else:  # widget 被连线覆盖
                    widgets.append(None)
                if name in _SEED_LIKE:
                    widgets.append("fixed")
                continue
            type_name = first if isinstance(first, str) else "*"
            val = values.get(name)
            if isinstance(val, list) and len(val) == 2:
                links.append([link_id, _nid(str(val[0])), int(val[1]), _nid(str(nid)), slot, type_name])
                inputs.append({"name": name, "type": type_name, "link": link_id})
                link_id += 1
            else:
                inputs.append({"name": name, "type": type_name, "link": None})
            slot += 1
        nodes.append({
            "id": _nid(str(nid)), "type": ctype,
            "pos": [40 + (order % 4) * 380, 60 + (order // 4) * 320],
            "size": [340, 120], "flags": {}, "order": order, "mode": 0,
            "inputs": inputs, "outputs": [], "properties": {},
            "widgets_values": widgets,
        })

    return {"last_node_id": max([n["id"] for n in nodes if isinstance(n["id"], int)] or [0]),
            "last_link_id": link_id - 1, "nodes": nodes, "links": links,
            "groups": [], "config": {}, "version": 0.4}


def load_ui_workflow(path: str | Path) -> dict:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"工作流文件不存在：{p}")
    d = json.loads(p.read_text(encoding="utf-8"))
    if "nodes" not in d:
        raise ValueError(f"不是 UI 格式工作流：{p}")
    return d


def validate_api_workflow(api: dict) -> list[str]:
    """粗校验：引用不存在的节点 / 空 class_type。返回问题列表。"""
    problems: list[str] = []
    if not isinstance(api, dict):
        return ["API 工作流必须是 dict"]
    for nid, node in api.items():
        if not isinstance(node, dict) or not node.get("class_type"):
            problems.append(f"节点 {nid} 缺少 class_type")
            continue
        for k, v in (node.get("inputs") or {}).items():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str) and isinstance(v[1], int):
                if v[0] not in api:
                    problems.append(f"节点 {nid}.{k} 引用了不存在的节点 {v[0]}")
    return problems


def patch_latent_size(api: dict, width: int, height: int) -> dict:
    """替换 EmptyLatentImage 尺寸（5 秒测试片用小图加速）。返回浅拷贝。"""
    out = copy.deepcopy(api)
    for node in out.values():
        if node.get("class_type") == "EmptyLatentImage":
            node["inputs"]["width"] = int(width)
            node["inputs"]["height"] = int(height)
    return out
