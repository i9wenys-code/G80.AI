"""人脸嵌入：有真模型就比嵌入相似度，没有就明说不可用。

Haar + dHash 只能筛「这是一张脸」，筛不了「这是同一个人」：同一张脸换个角度或光线，
dHash 常常掉到 60 分以下；两个发型相近的人，dHash 反而可能高分。身份保真要的是
人脸嵌入（ArcFace 一类），把脸映射成向量再比余弦相似度。

模型包不做硬依赖——许可、体积、要不要下载都得由用户决定。这里只做「可插拔」，
按顺序试三种后端：

1. `insightface` + onnxruntime + buffalo_l：精度最好，但需要额外装包；
2. **OpenCV 自带 DNN**：YuNet 检测 + SFace 识别，只要两个 ONNX 文件放进
   `data/models/face/`，不用装任何新包（打包版 cv2 已带 contrib 的 DNN 模块）；
3. Haar + dHash 粗筛：只要 cv2 带 haarcascade 文件就能跑，只能筛「有没有脸」。

一个都不可用时返回 unavailable 并写清缺什么、应该放哪，绝不拿 dHash 分数冒充嵌入相似度。
"""
from __future__ import annotations

import math
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

from app.data_paths import DATA_ROOT, DB_PATH

# 视角名 -> 中文标签。前端上传角度图用的就是这些名字，改名要同步 ContinuityStudio.tsx。
VIEW_LABELS = {
    "primary": "主参考图",
    "front": "正面",
    "three_quarter": "45°",
    "side": "侧面",
    "left": "左侧面",
    "right": "右侧面",
    "back": "背面",
    "detail": "细节",
    "full_body": "全身",
    "expression": "表情",
}

DEFAULT_MATCH_THRESHOLD = 0.45
DEFAULT_REVIEW_THRESHOLD = 0.30

# OpenCV Zoo 的两个轻量模型。文件名固定，放进 models/face 就能用。
YUNET_FILE = "face_detection_yunet_2023mar.onnx"
SFACE_FILE = "face_recognition_sface_2021dec.onnx"


def view_label(view: str) -> str:
    return VIEW_LABELS.get(view, view)


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if 0 < value < 1 else default


def thresholds() -> dict[str, float]:
    """余弦相似度的判定线。

    默认值是 ArcFace 类嵌入的常见经验区间，**没有**在本用户素材上校准过。
    所以接口只把它当「建议复核」的分界，不写成身份结论；要改就设环境变量。
    """
    match = _env_float("80ERA_FACE_MATCH_THRESHOLD", DEFAULT_MATCH_THRESHOLD)
    review = _env_float("80ERA_FACE_REVIEW_THRESHOLD", DEFAULT_REVIEW_THRESHOLD)
    if review >= match:
        review = max(0.05, match - 0.1)
    return {"match": match, "review": review}


def cosine(a: list[float], b: list[float]) -> float | None:
    """纯 Python 余弦：不为了一个点积把 numpy 变成硬依赖。"""
    if not a or not b or len(a) != len(b):
        return None
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0 or nb <= 0:
        return None
    return dot / (na * nb)


def _setting(key: str) -> str:
    """读 settings 表里的可选覆盖项；表不存在或出错都当没设。"""
    try:
        with sqlite3.connect(DB_PATH) as con:
            row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return ""
    return str(row[0]).strip() if row else ""


_CACHE: dict[tuple[str, int, int], list[float]] = {}
_CACHE_LIMIT = 128


class _CachedProvider:
    """嵌入结果按「路径 + 大小 + mtime」缓存，同一个角色反复比对不重复推理。"""

    name = ""
    model = ""

    def embed(self, path: Path) -> dict[str, Any]:  # pragma: no cover - 子类实现
        raise NotImplementedError

    def embed_cached(self, path: Path) -> dict[str, Any]:
        try:
            stat = path.stat()
        except OSError:
            return {"ok": False, "reason": "file_missing"}
        key = (str(path), stat.st_size, stat.st_mtime_ns)
        if key in _CACHE:
            return {"ok": True, "face_found": True, "vector": _CACHE[key], "cached": True}
        result = self.embed(path)
        if result.get("ok") and result.get("face_found") and result.get("vector"):
            if len(_CACHE) >= _CACHE_LIMIT:
                _CACHE.pop(next(iter(_CACHE)))
            _CACHE[key] = result["vector"]
        return result


class InsightFaceProvider(_CachedProvider):
    """insightface + onnxruntime + buffalo_l。

    buffalo_l 同时带检测（SCRFD）和识别（ArcFace），所以这里不依赖 OpenCV Haar。
    权重目录按 insightface 自己的布局找：`<root>/models/buffalo_l`。
    """

    name = "insightface"
    model = "buffalo_l"
    providers = ["CPUExecutionProvider"]

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._app: Any = None
        self._loaded_root: Path | None = None

    def roots(self) -> list[Path]:
        """可能放权重的根目录（即 `<root>/models/buffalo_l` 里的 root）。"""
        roots: list[Path] = []
        env = os.environ.get("80ERA_INSIGHTFACE_ROOT", "").strip()
        if env:
            roots.append(Path(env))
        setting = _setting("insightface_root")
        if setting:
            roots.append(Path(setting))
        roots.append(DATA_ROOT / "models" / "face")
        roots.append(Path.home() / ".insightface")
        seen: list[Path] = []
        for root in roots:
            if root not in seen:
                seen.append(root)
        return seen

    def pack_dirs(self) -> list[Path]:
        return [root / "models" / self.model for root in self.roots()]

    def availability(self) -> dict[str, Any]:
        missing = []
        try:
            import insightface  # noqa: F401
        except Exception as exc:  # pragma: no cover - 取决于安装环境
            missing.append(f"insightface（{str(exc)[:100]}）")
        try:
            import onnxruntime  # noqa: F401
        except Exception as exc:  # pragma: no cover - 取决于安装环境
            missing.append(f"onnxruntime（{str(exc)[:100]}）")
        pack = next((p for p in self.pack_dirs() if p.is_dir()), None)
        if pack is None:
            missing.append(f"权重 {self.model}（应位于 {self.pack_dirs()[0]}）")
        return {
            "name": self.name,
            "model": self.model,
            "available": not missing,
            "reason": "" if not missing else "缺少 " + "；".join(missing),
            "pack_dir": str(pack) if pack else "",
            "expected_dirs": [str(p) for p in self.pack_dirs()],
        }

    def _load(self, root: Path) -> Any:
        with self._lock:
            if self._app is not None and self._loaded_root == root:
                return self._app
            from insightface.app import FaceAnalysis

            try:
                app = FaceAnalysis(name=self.model, root=str(root), providers=self.providers,
                                   allowed_modules=["detection", "recognition"])
            except TypeError:  # 老版本没有 allowed_modules
                app = FaceAnalysis(name=self.model, root=str(root), providers=self.providers)
            app.prepare(ctx_id=-1, det_size=(640, 640))
            self._app = app
            self._loaded_root = root
            return app

    def embed(self, path: Path) -> dict[str, Any]:
        info = self.availability()
        if not info["available"]:
            return {"ok": False, "reason": info["reason"]}
        pack = Path(info["pack_dir"])
        root = pack.parent.parent  # <root>/models/<model>
        try:
            import cv2
        except Exception as exc:
            return {"ok": False, "reason": f"opencv_unavailable: {str(exc)[:120]}"}
        image = cv2.imread(str(path))
        if image is None:
            return {"ok": False, "reason": "image_decode_failed"}
        height, width = image.shape[:2]
        try:
            app = self._load(root)
        except Exception as exc:  # 权重损坏、onnxruntime 缺 DLL 等
            return {"ok": False, "reason": f"model_load_failed: {str(exc)[:200]}"}
        try:
            with self._lock:
                faces = app.get(image)
        except Exception as exc:
            return {"ok": False, "reason": f"inference_failed: {str(exc)[:200]}"}
        if not faces:
            return {"ok": True, "face_found": False, "face_count": 0, "width": width, "height": height}
        face = max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))
        vector = [float(x) for x in face.normed_embedding]
        x1, y1, x2, y2 = [int(v) for v in face.bbox]
        return {
            "ok": True,
            "face_found": True,
            "face_count": int(len(faces)),
            "width": width,
            "height": height,
            "det_score": round(float(face.det_score), 4),
            "face_box": {"x": x1, "y": y1, "width": max(0, x2 - x1), "height": max(0, y2 - y1)},
            "vector": vector,
        }


class OpenCvSFaceProvider(_CachedProvider):
    """OpenCV 自带 DNN：YuNet 检测 + SFace 128 维识别。

    打包版 cv2 4.13 带 contrib，`FaceDetectorYN_create` / `FaceRecognizerSF_create`
    都在，只差两个 ONNX 文件。放好文件就自动启用，不必装 insightface。
    """

    name = "opencv_sface"
    model = "yunet+sface"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._detector: Any = None
        self._recognizer: Any = None
        self._loaded_dir: Path | None = None

    def models_dir(self) -> Path:
        env = os.environ.get("80ERA_FACE_MODELS", "").strip()
        if env:
            return Path(env)
        setting = _setting("face_models_dir")
        return Path(setting) if setting else DATA_ROOT / "models" / "face"

    def availability(self) -> dict[str, Any]:
        missing = []
        folder = self.models_dir()
        det, rec = folder / YUNET_FILE, folder / SFACE_FILE
        try:
            import cv2
        except Exception as exc:
            return {"name": self.name, "model": self.model, "available": False,
                    "reason": f"opencv_unavailable: {str(exc)[:120]}", "models_dir": str(folder)}
        for api in ("FaceDetectorYN_create", "FaceRecognizerSF_create"):
            if not hasattr(cv2, api):
                missing.append(f"cv2.{api}（当前 cv2 不带 contrib 人脸模块）")
        for file in (det, rec):
            if not file.is_file():
                missing.append(f"{file.name}（应位于 {file}）")
        return {
            "name": self.name,
            "model": self.model,
            "available": not missing,
            "reason": "" if not missing else "缺少 " + "；".join(missing),
            "models_dir": str(folder),
            "detector": str(det),
            "recognizer": str(rec),
        }

    def _load(self, folder: Path) -> tuple[Any, Any]:
        with self._lock:
            if self._detector is not None and self._loaded_dir == folder:
                return self._detector, self._recognizer
            import cv2

            detector = cv2.FaceDetectorYN_create(str(folder / YUNET_FILE), "", (320, 320), 0.6, 0.3, 5000)
            recognizer = cv2.FaceRecognizerSF_create(str(folder / SFACE_FILE), "")
            self._detector, self._recognizer, self._loaded_dir = detector, recognizer, folder
            return detector, recognizer

    def embed(self, path: Path) -> dict[str, Any]:
        info = self.availability()
        if not info["available"]:
            return {"ok": False, "reason": info["reason"]}
        try:
            import cv2
        except Exception as exc:
            return {"ok": False, "reason": f"opencv_unavailable: {str(exc)[:120]}"}
        image = cv2.imread(str(path))
        if image is None:
            return {"ok": False, "reason": "image_decode_failed"}
        height, width = image.shape[:2]
        try:
            detector, recognizer = self._load(Path(info["models_dir"]))
        except Exception as exc:
            return {"ok": False, "reason": f"model_load_failed: {str(exc)[:200]}"}
        try:
            with self._lock:
                detector.setInputSize((width, height))
                _, faces = detector.detect(image)
                if faces is None or len(faces) == 0:
                    return {"ok": True, "face_found": False, "face_count": 0,
                            "width": width, "height": height}
                row = max(faces, key=lambda f: float(f[2]) * float(f[3]))
                aligned = recognizer.alignCrop(image, row)
                feature = recognizer.feature(aligned)
        except Exception as exc:
            return {"ok": False, "reason": f"inference_failed: {str(exc)[:200]}"}
        vector = [float(x) for x in feature.flatten().tolist()]
        x, y, w, h = [int(v) for v in row[:4]]
        return {
            "ok": True,
            "face_found": True,
            "face_count": int(len(faces)),
            "width": width,
            "height": height,
            "det_score": round(float(row[-1]), 4),
            "face_box": {"x": x, "y": y, "width": w, "height": h},
            "vector": vector,
        }


_PROVIDERS: list[Any] = [InsightFaceProvider(), OpenCvSFaceProvider()]


def register_provider(provider: Any, first: bool = True) -> None:
    """给测试或未来的其他嵌入后端用（同一接口：availability / embed_cached）。"""
    if first:
        _PROVIDERS.insert(0, provider)
    else:
        _PROVIDERS.append(provider)


def restore_providers(providers: list[Any]) -> None:
    _PROVIDERS[:] = providers


def providers() -> list[Any]:
    return list(_PROVIDERS)


def choose_provider() -> tuple[Any | None, list[dict[str, Any]]]:
    report = []
    for provider in _PROVIDERS:
        try:
            info = provider.availability()
        except Exception as exc:  # 一个后端报错不该拖垮整个探测
            info = {"name": getattr(provider, "name", "unknown"), "available": False,
                    "reason": f"probe_failed: {str(exc)[:160]}"}
        report.append(info)
        if info.get("available"):
            return provider, report
    return None, report


def coarse_available() -> dict[str, Any]:
    """Haar 粗筛能不能跑：打包版 cv2 的 data/ 目录里必须真有 haarcascade 文件。"""
    try:
        import cv2
    except Exception as exc:
        return {"available": False, "reason": f"opencv_unavailable: {str(exc)[:120]}"}
    if not hasattr(cv2, "CascadeClassifier"):
        return {"available": False, "reason": "cv2 缺少 CascadeClassifier（精简版 opencv）"}
    path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
    if not path.is_file():
        return {"available": False, "reason": f"缺少人脸检测器 {path.name}（应位于 {path}）",
                "expected": str(path)}
    return {"available": True, "path": str(path)}


def capability() -> dict[str, Any]:
    provider, report = choose_provider()
    coarse = coarse_available()
    if provider is not None:
        mode = "face_embedding"
    elif coarse["available"]:
        mode = "coarse_fallback"
    else:
        mode = "unavailable"
    return {
        "mode": mode,
        "embedding": {
            "available": provider is not None,
            "provider": getattr(provider, "name", "") if provider else "",
            "model": getattr(provider, "model", "") if provider else "",
            "reason": "" if provider is not None else "；".join(
                p.get("reason", "") for p in report if not p.get("available")),
            "providers": report,
        },
        "fallback": {"method": "opencv_haar_face_detection_plus_face_crop_dhash", **coarse},
        "thresholds": thresholds(),
        "notes": [
            "人脸嵌入按顺序试 insightface、OpenCV YuNet+SFace；都没有时只做 Haar + dHash 粗筛。",
            "OpenCV 路线只需把 " + YUNET_FILE + " 与 " + SFACE_FILE + " 放进 "
            + str(DATA_ROOT / "models" / "face") + "，不用装新包。",
            "判定线默认值没有在本机素材上校准，只能用来提示人工复核，不能当作身份结论。",
            "嵌入只在本机内存里算，不上传、不落库。",
        ],
    }
