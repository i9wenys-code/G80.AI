"""管线工作流：`workflows\\manifest.json` 声明的能力 → API 格式工作流 + 参数绑定。

为什么单独一块：ComfyUI 的 `user/default/workflows` 里放的是 **UI 格式**工作流，
定妆图生成一直只认那一处；而管线 05「建立资产」的主力文生图（Qwen-Image 2.1）
是按 **API 格式**放在 `workflows\\t2i-qwen.workflow.json`，参数入口写在同一目录的
`t2i-qwen.bind.json` 里。结果就是：计划里写明的主力模型，界面上根本选不到。

这个模块只做纯数据的事，不联网、不执行，方便单测：
1. 找到管线目录（环境变量 > 数据目录 > 从代码/数据目录向上找带 manifest 的 workflows）；
2. 读 manifest 里声明的能力（image.generate 及其 variants）；
3. 加载 `<name>.workflow.json` + `<name>.bind.json`，按 bind 把参数写进对应节点的 inputs。

「找不到就说找不到」：目录、manifest、工作流、绑定缺哪一样都返回明确原因，
不拿别的模型顶上，也不假装可用。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from app.data_paths import DATA_ROOT

MANIFEST_NAME = "manifest.json"


def _dedup(paths: list[Path]) -> list[Path]:
    out: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        try:
            key = str(path.resolve()).lower()
        except OSError:
            key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(path)
    return out


def candidate_dirs() -> list[Path]:
    """按优先级列出可能的管线目录，去重保序。

    - `80ERA_WORKFLOW_DIR`：显式指定，支持多个路径用分号 / 冒号分隔；
    - `<数据目录>\\workflows`：模型中心导入的工作流也落在这里；
    - 从本文件与数据目录逐级向上找 `workflows`：源码调试时是仓库里的
      `D:\\coder\\dJ\\workflows`，打包后是 exe 同级的 `workflows`。
    """
    paths: list[Path] = []
    env = os.environ.get("80ERA_WORKFLOW_DIR", "").strip()
    if env:
        paths += [Path(p.strip()) for p in env.split(os.pathsep) if p.strip()]
    paths.append(DATA_ROOT / "workflows")
    for seed in (Path(__file__).resolve().parent, DATA_ROOT):
        parents = [seed, *list(seed.parents)[:6]]
        paths += [parent / "workflows" for parent in parents]
    return _dedup(paths)


def find_manifest() -> tuple[Path | None, dict[str, Any]]:
    """返回 (目录, manifest)。只认带 capabilities 的那一份，避免误读别的 manifest。"""
    for folder in candidate_dirs():
        path = folder / MANIFEST_NAME
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict) and isinstance(payload.get("capabilities"), dict):
            return folder, payload
    return None, {}


def _merged(spec: dict[str, Any], variant: dict[str, Any] | None) -> dict[str, Any]:
    """variants 覆盖主声明里同名的键（workflow / models / sizes / steps …）。"""
    if not isinstance(variant, dict):
        return dict(spec)
    out = dict(spec)
    out.pop("variants", None)
    out.update(variant)
    return out


def capability_entries(capability: str = "image.generate") -> list[dict[str, Any]]:
    """列出声明的能力条目（含 variants），每条带上目录与文件是否存在。"""
    folder, manifest = find_manifest()
    if folder is None:
        return []
    capabilities = manifest.get("capabilities") or {}
    specs: list[tuple[str | None, dict[str, Any]]] = []
    for key, spec in capabilities.items():
        if not isinstance(spec, dict) or not str(key).startswith(capability):
            continue
        specs.append((None, dict(spec)))
        for variant_name, variant in (spec.get("variants") or {}).items():
            if isinstance(variant, dict):
                specs.append((str(variant_name), _merged(spec, variant)))

    out: list[dict[str, Any]] = []
    for variant_name, spec in specs:
        name = str(spec.get("workflow") or "").strip()
        if not name:
            continue
        workflow_file = folder / f"{name}.workflow.json"
        bind_file = folder / f"{name}.bind.json"
        entry_id = f"local:pipeline:{capability}" + (f":{variant_name}" if variant_name else "")
        missing: list[str] = []
        if not workflow_file.is_file():
            missing.append(workflow_file.name)
        if not bind_file.is_file():
            # bind 不是必须的：没有它就只能改 manifest 里有名字的模型文件，提示词进不去，
            # 生成前会被「提示词没有写进工作流」拦下，所以这里只记为提醒。
            pass
        out.append({
            "id": entry_id,
            "mode": "local",
            "kind": "pipeline",
            "capability": capability,
            "variant": variant_name or "",
            "workflow": workflow_file.name,
            "folder": str(folder),
            "bind": bind_file.name if bind_file.is_file() else "",
            "spec": spec,
            "available": not missing,
            "reason": ("缺少工作流文件：" + "、".join(missing)) if missing else "",
        })
    return out


def load(entry: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """读一份 API 工作流与它的参数绑定。返回 (workflow, bind, spec)。"""
    folder = Path(entry.get("folder") or "")
    name = str(entry.get("workflow") or "")
    if not name or not folder.is_dir():
        raise ValueError("管线目录不存在：" + (str(folder) or "未找到"))
    path = folder / name
    if not path.is_file():
        raise ValueError("工作流文件不存在：" + str(path))
    try:
        workflow = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"工作流读取失败：{path}（{exc}）") from exc
    if not isinstance(workflow, dict) or not workflow:
        raise ValueError(f"工作流不是 API 格式对象：{path}")
    bind: dict[str, Any] = {}
    bind_name = str(entry.get("bind") or "")
    if bind_name:
        bind_path = folder / bind_name
        if bind_path.is_file():
            try:
                payload = json.loads(bind_path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    bind = payload
            except (OSError, ValueError):
                bind = {}
    spec = entry.get("spec") if isinstance(entry.get("spec"), dict) else {}
    return workflow, bind, spec


def node_classes(workflow: dict[str, Any]) -> set[str]:
    return {str(node.get("class_type")) for node in workflow.values()
            if isinstance(node, dict) and node.get("class_type")}


def missing_nodes(workflow: dict[str, Any], object_info: Any) -> list[str]:
    """工作流用到、但本机 ComfyUI 没有的节点类。object_info 来自 GET /object_info。"""
    if not isinstance(object_info, dict) or not object_info:
        return []
    return sorted(cls for cls in node_classes(workflow) if cls not in object_info)


def _set(workflow: dict[str, Any], params: dict[str, Any], name: str,
         value: Any) -> bool:
    """按 bind 的 node/input 写入一个参数；被连线占用或节点不存在的跳过。"""
    spec = params.get(name)
    if not isinstance(spec, dict) or value is None:
        return False
    node = workflow.get(str(spec.get("node")))
    if not isinstance(node, dict):
        return False
    inputs = node.setdefault("inputs", {})
    key = str(spec.get("input") or name)
    current = inputs.get(key)
    # [节点, 槽位] 是连线，写死值不会生效，当作没写。
    if isinstance(current, list) and len(current) == 2:
        return False
    transform = str(spec.get("transform") or "")
    try:
        if transform == "int":
            value = int(round(float(value)))
        elif transform == "float":
            value = float(value)
    except (TypeError, ValueError):
        return False
    inputs[key] = value
    return True


def apply_params(workflow: dict[str, Any], bind: dict[str, Any], spec: dict[str, Any],
                 prompt: str, negative: str, width: int, height: int,
                 seed: int, run_id: str) -> tuple[dict[str, Any], list[str]]:
    """把提示词 / 尺寸 / 采样参数 / 模型文件名写进工作流。返回 (新工作流, 未写入的参数名)。

    未写入不是错：这份工作流可能把 seed 或步骤写死在别的节点上；调用方会回读
    提示词是否真的落进去了，落不进去才报错。
    """
    import copy

    out = copy.deepcopy(workflow)
    # `.bind.json` 的形状是 {"note":…, "params":{名字: {node,input,transform}}, "outputs":{node}}；
    # 也兼容直接把 params 摊平的老写法。
    params = bind.get("params") if isinstance(bind.get("params"), dict) else bind
    models = spec.get("models") if isinstance(spec.get("models"), dict) else {}
    wanted = {
        "prompt": prompt,
        "negative": negative,
        "width": int(width),
        "height": int(height),
        "steps": spec.get("steps"),
        "cfg": spec.get("cfg"),
        "seed": int(seed),
        **{key: models[key] for key in ("unet", "clip", "vae", "lora", "dit")
           if isinstance(models.get(key), str) and models[key]},
    }
    skipped: list[str] = []
    for name, value in wanted.items():
        if not _set(out, params, name, value):
            skipped.append(name)

    # 产物前缀只影响落盘文件名；bind 里给了 outputs.node 才写。
    outputs = bind.get("outputs") if isinstance(bind.get("outputs"), dict) else {}
    node = out.get(str(outputs.get("node") or ""))
    if isinstance(node, dict):
        inputs = node.setdefault("inputs", {})
        if "filename_prefix" in inputs:
            inputs["filename_prefix"] = f"portrait_{run_id}_"
    return out, skipped
